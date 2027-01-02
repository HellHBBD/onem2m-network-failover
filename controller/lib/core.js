'use strict';
// Controller core: lifecycle coordinator (§8), shared telemetry pipeline (§4), command issue,
// ACK reconciliation (§9), Dashboard snapshot (§5) and test hooks (§6).
//
// Ports are injected so the logic can be tested against fakes:
//   cse:    createCin(container, payload, ctx) -> Promise<CINRecord>
//           getLatest(container, ctx) -> Promise<CINRecord|null>
//           listCins(container, limit, ctx) -> Promise<CINRecord[]>   (newest first, bounded)
//   device: healthz(ctx), pause(ctx), prepare(runId, ctx), resume(runId, ctx), scenario(body, ctx)
//           rejections carry .status when the Device answered, null when it did not
//   ctx:    { class, run_id, scope } labels the HTTP attempt records (§7)
//   journal(kind, record): local records kept outside CINs (lib/journal.js)
//   clock:  nowMs(), monoMs();  timers: setTimeout/clearTimeout/setInterval/clearInterval

const errors = require('./errors');
const { AnomalyDetector, otherPath, pathUsable } = require('./detector');
const { CommandReconciler } = require('./reconciler');
const { EventLog, TelemetryHistory } = require('./events');
const { canonical, isState, isScenarioResponse, PATH_OPERATIONS } = require('./validate');
const { isoMs, parseIso, systemClock } = require('./time');

const HINT_LOOKBACK = 10;        // bounded history query when a hint carries no CIN reference
const STATE_RECHECK_MS = 300;    // §9: bounded State re-query before the deadline
const RECONCILE_ROUNDS = 3;      // §9: after timeout, at most 3 rounds, 1 s apart
const RECONCILE_GAP_MS = 1000;
const HINT_ATTEMPTS = 3;         // bounded re-reads when a hinted retrieval fails
const HINT_RETRY_MS = 300;
const MAX_HINTS = 100;           // distinct references waiting for one query
const MAX_PENDING_RECORDS = 200; // audit/alarm CINs waiting for the CSE
const REJECTION_GAP_MS = 10000;  // one audit CIN per kind of rejection in this period

class SerialQueue {
  constructor(onError) {
    this.tail = Promise.resolve();
    this.onError = onError;
  }

  run(fn) {
    const next = this.tail.then(fn).catch(this.onError);
    this.tail = next;
    return next;
  }
}

const defaultTimers = { setTimeout, clearTimeout, setInterval, clearInterval };
const silentLog = { info() {}, warn() {}, error() {} };

class ControllerCore {
  constructor({ settings, cse, device, clock = systemClock, timers = defaultTimers, newId, measurements,
    journal = () => {}, log = silentLog, testMode = false, acquisitionMode = 'notification' }) {
    this.s = settings;
    this.cse = cse;
    this.device = device;
    this.clock = clock;
    this.timers = timers;
    this.newId = newId;
    this.log = log;
    this.journal = journal;
    this.measure = (rec) => {
      try {
        measurements.record(rec);
      } catch (e) {
        this.log.error(`measurement not written: ${e.message}`); // never interrupts control
      }
    };
    this.testMode = testMode;
    this.mode = acquisitionMode;
    this.queue = new SerialQueue((e) => this.log.error(`pipeline error: ${e && e.stack ? e.stack : e}`));

    this.callbackReady = false;
    this.ready = false;            // gate open and run ready
    this.runId = null;
    this.run = null;
    this.generation = 0;
    this.busy = false;             // lifecycle or scenario operation in progress
    this.startedOk = false;        // this process completed an operator start at least once
    this.resetEligible = false;    // revoked on peer failure until A re-verifies and starts
    this.dependencyFailure = null;
    this.pauseCount = 0;           // lets a start notice a pause that arrived meanwhile
    this.handles = [];
    this.creates = {};             // container -> tail of its CREATE chain
    this.pendingRecords = 0;
  }

  // ------------------------------------------------------------------ helpers
  thresholds() {
    const s = this.s;
    return { latencyMs: s.latency_threshold_ms, lossPct: s.packet_loss_threshold_pct,
      freshnessMs: s.freshness_ms, consecutive: s.consecutive_abnormal_samples };
  }

  idle() {
    return this.queue.tail;
  }

  healthz() {
    return { callback_ready: this.callbackReady, run_ready: this.ready, run_id: this.runId };
  }

  _newRun(runId) {
    return {
      runId,
      detector: new AnomalyDetector(runId, this.thresholds()),
      history: new TelemetryHistory(),
      events: new EventLog(),
      deviceState: null,
      blocked: false,              // active path persistently abnormal, alternate not usable
      reconciler: null,            // the latest command; the only one that evidence can settle
      settled: new Map(),          // earlier command_id -> { status, acks }, never re-evaluated
      retryAllowed: true,          // false after issuing until the path conditions change
      processedTelemetry: new Set(),
      processedAcks: new Set(),
      hints: { telemetry: { refs: new Map(), job: null }, acknowledgements: { refs: new Map(), job: null } },
      rejections: new Map(),
      dropAckNotify: false,
      ackNotifyDropFor: null,
      pollInFlight: false,
      skippedPolls: 0,
      updatedMs: this.clock.nowMs(),
    };
  }

  _touch() {
    if (this.run) this.run.updatedMs = Math.max(this.run.updatedMs, this.clock.nowMs());
  }

  _control() {
    const r = this.run;
    const rc = r.reconciler;
    if (rc && !rc.resolved) return rc.status;  // never hide an unresolved or revoked command
    return r.blocked ? 'BLOCKED' : rc ? rc.status : 'IDLE';
  }

  _alive(gen) {
    return this.ready && gen === this.generation;
  }

  _closeGate() {
    this.ready = false;
    this.generation += 1;
    for (const h of this.handles) {
      this.timers.clearTimeout(h);
      this.timers.clearInterval(h);
    }
    this.handles = [];
  }

  _later(ms, fn) {
    const h = this.timers.setTimeout(fn, ms);
    this.handles.push(h);
    return h;
  }

  _ctx(cls, scope = 'trial', runId = this.runId) {
    return { class: cls, run_id: runId, scope };
  }

  /** No answer means the peer may have failed: only an operator start may continue (§8). */
  _notePeerError(e) {
    if (e.status == null) this.resetEligible = false;
  }

  async _safePause(scope) {
    try {
      await this.device.pause(this._ctx('peer_readiness', scope));
    } catch (e) {
      this._notePeerError(e);
      this.log.warn(`device pause failed: ${e.message}`);
    }
  }

  // --------------------------------------------------------- records (§3, §5)
  /** One CREATE at a time per container: overlapping creates corrupt OM2M's cni (§2). */
  _create(container, payload, cls) {
    const ctx = this._ctx(cls, 'trial', payload.run_id);
    const done = (this.creates[container] || Promise.resolve())
      .then(() => this.cse.createCin(container, payload, ctx));
    this.creates[container] = done.catch(() => {});
    return done;
  }

  /** Store an audit/alarm CIN. The local journal says whether the CSE really holds it. */
  _store(container, record) {
    const outcome = (error) => {
      this.journal('audit', { container, stored: !error, error: error || null, record });
      if (error) this.log.warn(`${container} record not stored in the CSE: ${error}`);
    };
    if (this.pendingRecords >= MAX_PENDING_RECORDS) {
      outcome('too many records waiting');
      return;
    }
    this.pendingRecords += 1;
    this._create(container, record, 'audit_alarm')
      .then(() => outcome(null), (e) => outcome(e.message))
      .finally(() => { this.pendingRecords -= 1; });
  }

  _alarm(severity, reason) {
    const r = this.run;
    if (!r) return;
    const rec = { run_id: r.runId, alarm_id: this.newId('alm'), severity, reason, timestamp: isoMs(this.clock.nowMs()) };
    r.events.addAlarm(rec);
    this._touch();
    this._store('alarms', rec);
  }

  _audit(action, result, commandId = null, actor = 'controller') {
    const r = this.run;
    if (!r) return;
    const rec = { run_id: r.runId, event_id: this.newId('aud'), actor, action, result,
      timestamp: isoMs(this.clock.nowMs()), command_id: commandId };
    r.events.addAudit(rec);
    this._touch();
    this._store('audit', rec);
  }

  /**
   * Record a refused callback or token (S07). Every one is journaled locally; the audit CIN is
   * limited per kind so a flood cannot evict real audit evidence. detail must hold no secrets.
   */
  recordRejection(action, detail) {
    const run = this.run;
    this.journal('audit', { container: null, stored: false, error: null, record: { run_id: this.runId,
      actor: 'unauthenticated', action, result: `rejected: ${detail}`, timestamp: isoMs(this.clock.nowMs()) } });
    if (!run) return;
    const key = `${action} ${detail}`;
    const now = this.clock.monoMs();
    if (run.rejections.has(key) && now - run.rejections.get(key) < REJECTION_GAP_MS) return;
    run.rejections.set(key, now);
    this._audit(action, `rejected: ${detail}`, null, 'unauthenticated');
  }

  // ---------------------------------------------------------- lifecycle (§8)
  async start() {
    if (this.busy) throw errors.conflict('a lifecycle or scenario operation is in progress');
    if (this.ready) throw errors.conflict('run is already ready');
    return this._coordinate('startup');
  }

  async testReset() {
    if (this.busy) throw errors.conflict('a lifecycle or scenario operation is in progress');
    if (!this.startedOk || !this.resetEligible) {
      throw errors.notReady('operator start is required (cold start or peer failure)');
    }
    return this._coordinate('reset');
  }

  async pause() {
    this.pauseCount += 1;
    this._closeGate();
    try {
      const r = await this.device.pause(this._ctx('peer_readiness', 'reset'));
      if (!r || r.paused !== true) throw new Error('unexpected pause response');
    } catch (e) {
      this._notePeerError(e);
      throw errors.dependencyUnavailable(`device pause failed: ${e.message}`);
    }
    return { paused: true };
  }

  async _coordinate(scope) {
    this.busy = true;
    const pauses = this.pauseCount;
    const checkPause = () => {
      if (this.pauseCount !== pauses) throw errors.notReady('paused while the run was being coordinated');
    };
    try {
      this._closeGate();
      const step = async (label, fn, check, peer = true) => {
        let r;
        try {
          r = await fn();
        } catch (e) {
          if (peer) this._notePeerError(e);
          checkPause();
          throw errors.dependencyUnavailable(`${label} failed: ${e.message}`);
        }
        checkPause();
        if (!check(r)) {
          if (peer) this.resetEligible = false;
          throw errors.dependencyUnavailable(`${label} returned an unexpected response`);
        }
        return r;
      };
      const ctx = (runId) => this._ctx('peer_readiness', scope, runId);
      if (scope === 'reset') {
        // A restarted Device has no Run ID; its callback must be re-verified by A first.
        await step('device identity check', () => this.device.healthz(ctx()), (h) => h && h.run_id != null);
      }
      await step('device pause', () => this.device.pause(ctx()), (r) => r && r.paused === true);
      const runId = this.newId('run');
      await step('device prepare', () => this.device.prepare(runId, ctx(runId)),
        (r) => r && r.run_id === runId && r.prepared === true);
      this.run = this._newRun(runId);
      this.runId = runId;
      const rec = await step('initial state check', () => this.cse.getLatest('state', this._ctx('command_ack_state', scope)),
        (x) => x && isState(x.payload) && x.payload.run_id === runId && x.payload.active_path === 'A', false);
      this.run.deviceState = rec.payload;
      await step('device resume', () => this.device.resume(runId, ctx()), (r) => r && r.run_id === runId && r.ready === true);
      await step('device health', () => this.device.healthz(ctx()), (h) => h && h.run_id === runId && h.run_ready === true);
      this.ready = true;
      this.startedOk = true;
      this.resetEligible = true;
      this.dependencyFailure = null;
      this._startTimers();
      // Experiment conditions stay outside CINs (§7), keyed by Run ID.
      this.journal('run', { run_id: runId, started_at_ms: this.clock.nowMs(), acquisition_mode: this.mode,
        test_mode: this.testMode });
      this._audit('RUN_STARTED', 'run ready');
      this.log.info(`run ${runId} ready (${this.mode})`);
      return { run_id: runId, ready: true };
    } catch (e) {
      this._closeGate();
      this.dependencyFailure = e.code === 'NOT_READY' ? null : e.message;
      await this._safePause(scope);
      throw e instanceof errors.ApiError ? e : errors.dependencyUnavailable(e.message);
    } finally {
      this.busy = false;
    }
  }

  _startTimers() {
    const gen = this.generation;
    this.handles.push(this.timers.setInterval(() => this.periodic(gen), 1000));
  }

  /** Every second: peer probe, freshness expiry and (Polling mode) one telemetry query. */
  periodic(gen = this.generation) {
    if (!this._alive(gen)) return;
    this.probePeer(gen);
    // Not queued, like the deadline: a slow CSE query must not delay the freshness rule (§4).
    if (this.run.detector.expire(this.clock.nowMs())) this._afterCountChange();
    if (this.mode === 'polling') this.pollTelemetry(gen);
  }

  async probePeer(gen = this.generation) {
    if (!this._alive(gen)) return;
    let h;
    try {
      h = await this.device.healthz(this._ctx('peer_readiness'));
    } catch (e) {
      h = null;
    }
    if (!this._alive(gen)) return;
    if (!h || h.run_id !== this.runId || h.run_ready !== true) {
      await this._peerFailure('device not ready on this run');
    }
  }

  async _peerFailure(reason) {
    if (!this.ready) return;
    this._closeGate();
    this.resetEligible = false;
    this.dependencyFailure = reason;
    this._alarm('ERROR', `control gate closed: ${reason}`);
    this.log.warn(`peer failure: ${reason}`);
    await this._safePause();
  }

  // ----------------------------------------------------- telemetry (§4, acquisition)
  onTelemetryNotification(ref, receivedAtMs) {
    if (this.mode === 'polling') return Promise.resolve(); // residual callbacks are ignored
    return this._hint('telemetry', ref, receivedAtMs);
  }

  onAckNotification(ref) {
    return this._hint('acknowledgements', ref, null);
  }

  /** Merge hints (callback trust): repeated references share one query or need none. */
  _hint(container, ref, receivedAtMs) {
    if (!this.ready) return Promise.resolve();
    const run = this.run;
    const h = run.hints[container];
    if (ref && this._processed(container).has(ref)) return this.queue.tail;
    const key = h.refs.size < MAX_HINTS ? ref || null : null; // null: look at the newest CINs
    if (!h.refs.has(key)) h.refs.set(key, { at: receivedAtMs, tries: 0 });
    return this._runHints(container);
  }

  _runHints(container) {
    const h = this.run.hints[container];
    const gen = this.generation;
    if (!h.job) {
      h.job = this.queue.run(() => {
        h.job = null;
        return this._drainHints(container, gen);
      });
    }
    return h.job;
  }

  _processed(container) {
    return container === 'telemetry' ? this.run.processedTelemetry : this.run.processedAcks;
  }

  async _drainHints(container, gen) {
    if (!this._alive(gen)) return;
    const run = this.run;
    const h = run.hints[container];
    const processed = this._processed(container);
    const wanted = new Map([...h.refs].filter(([ref]) => !ref || !processed.has(ref)));
    h.refs.clear();
    if (!wanted.size) return;
    if (container === 'acknowledgements') {
      if (!run.reconciler) return;
      if (run.ackNotifyDropFor === run.reconciler.command.command_id) {
        this.log.info('ACK_NOTIFY_DROP: ignoring ACK notification (test hook)');
        return;
      }
    }
    let records;
    try {
      records = await this.cse.listCins(container, this.s.mni[container], this._ctx('authoritative_retrieval'));
    } catch (e) {
      this.log.warn(`${container} retrieval failed: ${e.message}`);
      if (!this._alive(gen)) return;
      for (const [ref, x] of wanted) {
        if (x.tries + 1 < HINT_ATTEMPTS && !h.refs.has(ref)) h.refs.set(ref, { at: x.at, tries: x.tries + 1 });
      }
      if (h.refs.size) this._later(HINT_RETRY_MS, () => this._alive(gen) && this._runHints(container));
      return;
    }
    if (!this._alive(gen)) return;
    const found = new Set(records.map((r) => r.resource_id));
    if ([...wanted.keys()].some((ref) => ref && !found.has(ref))) {
      this.recordRejection('SECURITY_CALLBACK_UNVERIFIED', `${container} notification does not match a readable CIN`);
    }
    const newest = wanted.has(null) ? new Set(records.slice(0, HINT_LOOKBACK)) : new Set();
    const selected = records.filter((r) => wanted.has(r.resource_id) || newest.has(r));
    if (container === 'telemetry') {
      await this._admitTelemetry(selected, (rid) => (wanted.get(rid) || wanted.get(null)).at, gen);
    } else {
      this._feedAcks(selected);
      await this._refreshStates(gen, 'command_ack_state');
      if (this._alive(gen)) this._scheduleStateRecheck(gen);
    }
  }

  pollTelemetry(gen = this.generation) {
    const run = this.run;
    if (!this._alive(gen)) return Promise.resolve();
    if (run.pollInFlight) {
      run.skippedPolls += 1;
      this.log.warn(`poll tick skipped (in flight); skipped=${run.skippedPolls}`);
      return Promise.resolve();
    }
    run.pollInFlight = true;
    return this.queue.run(async () => {
      try {
        if (!this._alive(gen)) return;
        let records;
        try {
          records = await this.cse.listCins('telemetry', this.s.mni.telemetry, this._ctx('polling_retrieval'));
        } catch (e) {
          this.log.warn(`poll query failed (incomplete batch): ${e.message}`);
          return;
        }
        if (!this._alive(gen)) return;
        await this._admitTelemetry(records, null, gen);
      } finally {
        run.pollInFlight = false;
      }
    });
  }

  /** receivedAt(resourceId) gives t1 in Notification mode; null in Polling mode. */
  async _admitTelemetry(records, receivedAt, gen) {
    const run = this.run;
    const seqOf = (r) => (r.payload && Number.isInteger(r.payload.sequence) ? r.payload.sequence : Infinity);
    const fresh = records
      .filter((r) => r && r.payload && r.payload.run_id === run.runId && !run.processedTelemetry.has(r.resource_id))
      .sort((a, b) => (seqOf(a) - seqOf(b)) || (a.resource_id < b.resource_id ? -1 : a.resource_id > b.resource_id ? 1 : 0));
    for (const rec of fresh) {
      if (!this._alive(gen)) return;
      run.processedTelemetry.add(rec.resource_id);
      const now = this.clock.nowMs();
      const obs = run.detector.observe(rec.payload, now);
      if (obs.kind === 'conflict') {
        this._audit('SECURITY_TELEMETRY_CONFLICT', `rejected: ${obs.reason}`);
        continue;
      }
      if (obs.kind === 'invalid') {
        this.log.warn('invalid current-run telemetry breaks the consecutive count');
        this._afterCountChange();
        continue;
      }
      if (obs.kind !== 'observed') continue;
      this._recordObservation(obs, now, receivedAt && receivedAt(rec.resource_id));
      await this._decide(obs, gen);
    }
  }

  _recordObservation(obs, now, receivedAtMs) {
    const run = this.run;
    const p = obs.sample;
    const ts = parseIso(p.timestamp);
    const consistent = ts <= now && ['A', 'B'].every((k) => parseIso(p.paths[k].measured_at) <= ts);
    if (consistent) {
      run.history.add(p);
      this._touch();
    }
    const base = { run_id: run.runId, event_id: p.event_id };
    if (receivedAtMs != null) {
      this.measure({ ...base, stage: 'TELEMETRY_RECEIVED', timestamp_ms: receivedAtMs });
    }
    if (obs.activeValid) this.measure({ ...base, stage: 'TELEMETRY_ACQUIRED', timestamp_ms: now });
    if (obs.detected) this.measure({ ...base, stage: 'FAULT_DETECTED', timestamp_ms: now });
  }

  _afterCountChange() {
    const run = this.run;
    if (run.blocked && !run.detector.confirmed) {
      run.blocked = false;               // the latest command's outcome, if any, shows again
      this._touch();
      this._audit('CONTROL_STATE', `${this._control()}: path ${run.detector.path} anomaly condition cleared`);
    }
  }

  async _decide(obs, gen) {
    const run = this.run;
    if (this._contradictsState(obs)) {
      // §9 / F15: State has no subscription, so read it again when telemetry disagrees.
      await this._refreshStates(gen, 'reconciliation');
      if (!this._alive(gen)) return;
    }
    // A FAILED command is not repeated under the conditions it failed in (§4.3).
    if (!obs.alternateHealthy || (obs.activeValid && !obs.activeAbnormal)) run.retryAllowed = true;
    const rc = run.reconciler;
    if (rc && !rc.resolved) return;       // PENDING or UNKNOWN: at most one unresolved command
    if (!run.detector.confirmed) {
      this._afterCountChange();
      return;
    }
    // Telemetry and Device State must agree on the active path before anything is decided.
    if (!run.deviceState || run.deviceState.active_path !== obs.path) return;
    if (obs.alternateHealthy) {
      if (rc && rc.status === 'FAILED' && !run.retryAllowed) return;
      await this._issueCommand(obs.sample, gen);
      return;
    }
    if (!run.blocked) {
      run.blocked = true;
      this._touch();
      this._alarm('WARNING',
        `path ${obs.path} persistently abnormal but alternate path ${otherPath(obs.path)} is unavailable`);
    }
  }

  // ------------------------------------------------------- command + §9
  /** Newer telemetry reports another path than the latest State, with no command in progress. */
  _contradictsState(obs) {
    const { reconciler: rc, deviceState: ds } = this.run;
    if (!ds || (rc && !rc.resolved)) return false;
    const ts = parseIso(obs.sample.timestamp);
    return obs.sample.active_path !== ds.active_path && ts > parseIso(ds.timestamp) && ts <= this.clock.nowMs();
  }

  async _issueCommand(sample, gen) {
    const run = this.run;
    await this.creates.commands; // an earlier command's CREATE must not delay this one after t2
    if (!this._alive(gen)) return;
    let h = null;
    try {
      h = await this.device.healthz(this._ctx('peer_readiness'));
    } catch (e) {
      h = null;
    }
    if (!this._alive(gen)) return;
    if (!h || h.run_id !== run.runId || h.run_ready !== true) {
      await this._peerFailure('device not ready before command');
      return;
    }
    const now = this.clock.nowMs();
    const ts = parseIso(sample.timestamp);
    if (!['A', 'B'].every((k) => pathUsable(sample.paths[k], ts, now, this.s.freshness_ms))) {
      this.log.warn('command not sent: the triggering sample expired during the peer check');
      return; // a later sample may still qualify
    }
    const from = sample.active_path;
    const cmd = { run_id: run.runId, command_id: this.newId('cmd'), action: 'SWITCH_PATH', from_path: from,
      target_path: otherPath(from), trigger_event_id: sample.event_id, issued_at: isoMs(now) };
    const t2Mono = this.clock.monoMs();
    const previous = run.reconciler;     // resolved: checked in _decide on this same queue
    if (previous) {
      run.settled.set(previous.command.command_id, { status: previous.status, acks: new Set(previous.acks.keys()) });
    }
    const rc = new CommandReconciler(cmd, { t2Mono, timeoutMs: this.s.ack_timeout_ms,
      priorCommandId: run.deviceState.last_command_id });
    run.reconciler = rc;
    run.blocked = false;
    run.retryAllowed = false;
    if (run.dropAckNotify) {
      run.ackNotifyDropFor = cmd.command_id;
      run.dropAckNotify = false;         // the hook applies to one command
    }
    this._touch();
    this._armDeadline(gen, rc);
    this.measure({ run_id: run.runId, event_id: sample.event_id, command_id: cmd.command_id,
      stage: 'COMMAND_SENT', timestamp_ms: now });
    this._audit('COMMAND_SENT', `SWITCH_PATH ${from}->${cmd.target_path} (trigger ${sample.event_id})`, cmd.command_id);
    // Not awaited: an ACK may be reconciled before the CREATE response arrives (F18).
    this._create('commands', cmd, 'command_ack_state').then(
      () => this.log.info(`command ${cmd.command_id} created`),
      (e) => this.log.warn(`command ${cmd.command_id} CREATE outcome unknown/failed: ${e.message}`),
    );
  }

  _feedAcks(records) {
    const run = this.run;
    for (const rec of records) {
      if (!rec || run.processedAcks.has(rec.resource_id)) continue;
      run.processedAcks.add(rec.resource_id);
      const r = run.reconciler.addAck(rec.payload, this.clock.nowMs(), this.clock.monoMs());
      if (!r.accepted && r.reason !== 'duplicate' && r.reason !== 'not this command') {
        this._audit('SECURITY_ACK_REJECTED', r.reason, run.reconciler.command.command_id);
      }
      if (r.reason === 'not this command') this._checkSettledAck(rec.payload);
      this._handleControlEvents(r.events);
    }
  }

  /** An ACK of an earlier command never affects the current one. New content is only recorded. */
  _checkSettledAck(ack) {
    const settled = ack.run_id === this.run.runId && this.run.settled.get(ack.command_id);
    if (settled && !settled.acks.has(canonical(ack))) {
      this._audit('SECURITY_ACK_REJECTED', `differs from the evidence of the settled ${settled.status} result`,
        ack.command_id);
    }
  }

  async _refreshStates(gen, cls) {
    let records;
    try {
      records = await this.cse.listCins('state', this.s.mni.state, this._ctx(cls));
    } catch (e) {
      this.log.warn(`state query failed: ${e.message}`);
      return;
    }
    if (!this._alive(gen)) return;
    const run = this.run;
    const now = this.clock.nowMs();
    const states = records.map((r) => r.payload).filter((s) => isState(s) && s.run_id === run.runId &&
      parseIso(s.timestamp) <= now);
    for (const s of states) {
      if (!run.deviceState || parseIso(s.timestamp) > parseIso(run.deviceState.timestamp)) {
        run.deviceState = s;
        this._touch();
      }
    }
    if (run.reconciler) this._handleControlEvents(run.reconciler.addStates(states, now, this.clock.monoMs()));
  }

  _scheduleStateRecheck(gen, rc = this.run.reconciler) {
    if (!rc || rc !== this.run.reconciler || rc.resolved || rc.conflicted || rc.acks.size === 0) return;
    if (this.clock.monoMs() - rc.t2Mono > rc.timeoutMs) return;
    this._later(STATE_RECHECK_MS, () => this.queue.run(async () => {
      if (!this._alive(gen)) return;
      await this._refreshStates(gen, 'command_ack_state');
      if (this._alive(gen)) this._scheduleStateRecheck(gen, rc);
    }));
  }

  _armDeadline(gen, rc) {
    const left = rc.t2Mono + rc.timeoutMs - this.clock.monoMs();
    this._later(Math.max(1, left + 1), () => this._onDeadline(gen, rc));
  }

  /** Decides at once (§9). Only the reconciliation queries wait behind other CSE queries. */
  _onDeadline(gen, rc) {
    if (!this._alive(gen) || rc !== this.run.reconciler) return; // a later command has its own timer
    const events = rc.tick(this.clock.monoMs());
    this._handleControlEvents(events);
    if (rc.status === 'PENDING') this._armDeadline(gen, rc); // fired at or before 5 s
    if (events.some((e) => e.type === 'TIMEOUT')) this.queue.run(() => this._reconcileRound(gen, rc, 1));
  }

  async _reconcileRound(gen, rc, round) {
    if (!this._alive(gen) || rc !== this.run.reconciler) return;
    if (rc.resolved || rc.conflicted) return; // settled by a query that was already on its way
    try {
      const acks = await this.cse.listCins('acknowledgements', this.s.mni.acknowledgements,
        this._ctx('reconciliation'));
      if (this._alive(gen)) this._feedAcks(acks);
    } catch (e) {
      this.log.warn(`reconciliation round ${round}: ACK query failed: ${e.message}`);
    }
    if (this._alive(gen)) await this._refreshStates(gen, 'reconciliation');
    if (!this._alive(gen) || rc.resolved || rc.conflicted || round >= RECONCILE_ROUNDS) return;
    this._later(RECONCILE_GAP_MS, () => this.queue.run(() => this._reconcileRound(gen, rc, round + 1)));
  }

  _handleControlEvents(events) {
    const run = this.run;
    const rc = run.reconciler;
    const cid = rc ? rc.command.command_id : null;
    const base = { run_id: run.runId, event_id: rc && rc.command.trigger_event_id, command_id: cid };
    for (const ev of events) {
      const now = this.clock.nowMs();
      if (ev.type === 'TIMEOUT') {
        this.measure({ ...base, stage: 'CONTROL_TIMEOUT', timestamp_ms: now, outcome: 'TIMEOUT' });
        this._audit('CONTROL_RESULT', 'UNKNOWN: no complete ACK + State evidence within 5 s', cid);
        this._alarm('WARNING', `command ${cid} not confirmed within ${this.s.ack_timeout_ms} ms`);
      } else if (ev.type === 'CONFIRMED') {
        this.measure({ ...base, stage: 'CONTROL_CONFIRMED', timestamp_ms: now });
        this._audit('CONTROL_RESULT', ev.late ? 'SUCCESS (late confirmation)' : 'SUCCESS', cid);
      } else if (ev.type === 'FAILED') {
        this.measure({ ...base, stage: 'CONTROL_FAILED', timestamp_ms: now, outcome: 'FAILED' });
        this._audit('CONTROL_RESULT', ev.late ? 'FAILED (late confirmation)' : 'FAILED', cid);
      } else if (ev.type === 'CONFLICT') {
        this._audit('CONTROL_RESULT', `UNKNOWN: ${ev.reason}${ev.revoked ? ' (previous result revoked)' : ''}`, cid);
        this._alarm('ERROR', `conflicting evidence for command ${cid}: ${ev.reason}`);
      }
      this._touch();
    }
  }

  // ------------------------------------------------------------ test hooks (§6)
  async testScenario(body) {
    if (this.busy) throw errors.conflict('a lifecycle or scenario operation is in progress');
    if (!this.ready) throw this.unavailable();
    if (body.run_id !== this.runId) throw errors.conflict('run_id does not match the current run');
    this.busy = true;
    try {
      let resp;
      try {
        resp = await this.device.scenario(body, this._ctx('fault_injection'));
      } catch (e) {
        if (e.status === 409) throw errors.conflict(`device rejected scenario: ${e.message}`);
        throw errors.dependencyUnavailable(`device scenario failed: ${e.message}`);
      }
      if (!isScenarioResponse(resp) || resp.run_id !== this.runId || resp.scenario !== body.scenario) {
        throw errors.dependencyUnavailable('device returned an unexpected scenario response');
      }
      if (!PATH_OPERATIONS.includes(body.scenario)) this.run.dropAckNotify = body.scenario === 'ACK_NOTIFY_DROP';
      // Repeating a path operation changes nothing, so it leaves no record either.
      if (resp.changed !== false) this._audit('SCENARIO_APPLIED', `${body.scenario} applied at ${resp.applied_at}`);
      return resp;
    } finally {
      this.busy = false;
    }
  }

  // --------------------------------------------------------- dashboard (§5)
  unavailable() {
    return this.dependencyFailure ? errors.dependencyUnavailable(this.dependencyFailure) : errors.notReady();
  }

  statusSnapshot() {
    if (!this.ready) throw this.unavailable();
    const run = this.run;
    const ds = run.deviceState;
    const control = this._control();
    return {
      run_id: run.runId,
      active_path: ds ? ds.active_path : null,
      control_status: control,
      last_command_id: ds ? ds.last_command_id : null,
      latest_telemetry: run.history.latest(),
      updated_at: isoMs(run.updatedMs),
      state_timestamp: ds ? ds.timestamp : null,
      pending_command_id: control === 'PENDING' || control === 'UNKNOWN' ? run.reconciler.command.command_id : null,
    };
  }

  telemetryHistory(limit) {
    if (!this.ready) throw this.unavailable();
    return { run_id: this.run.runId, items: this.run.history.list(limit) };
  }

  eventHistory(limit) {
    if (!this.ready) throw this.unavailable();
    return { run_id: this.run.runId, items: this.run.events.list(limit) };
  }
}

module.exports = { ControllerCore, SerialQueue };

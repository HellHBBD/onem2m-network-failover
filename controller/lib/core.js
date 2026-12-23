'use strict';
// Controller core: lifecycle coordinator (§8), shared telemetry pipeline (§4), command issue,
// ACK reconciliation (§9), Dashboard snapshot (§5) and test hooks (§6).
//
// Ports (injected so the logic runs against fakes until A's platform work is verified):
//   cse:    createCin(container, payload) -> Promise<CINRecord>
//           getLatest(container) -> Promise<CINRecord|null>
//           listCins(container, limit) -> Promise<CINRecord[]>   (newest first, bounded)
//           retrieveCin(container, ref) -> Promise<CINRecord>     (optional; verified CIN lookup)
//   device: healthz(), pause(), prepare(runId), resume(runId), scenario(body) -> Promise<object>
//   clock:  nowMs(), monoMs();  timers: setTimeout/clearTimeout/setInterval/clearInterval

const errors = require('./errors');
const { AnomalyDetector } = require('./detector');
const { CommandReconciler } = require('./reconciler');
const { EventLog, TelemetryHistory } = require('./events');
const { isState, isScenarioResponse } = require('./validate');
const { isoMs, parseIso, systemClock } = require('./time');

const HINT_LOOKBACK = 10;        // bounded history query when a hint carries no CIN reference
const STATE_RECHECK_MS = 300;    // §9: bounded State re-query before the deadline
const RECONCILE_ROUNDS = 3;      // §9: after timeout, at most 3 rounds, 1 s apart
const RECONCILE_GAP_MS = 1000;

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
    log = silentLog, testMode = false, acquisitionMode = 'notification' }) {
    this.s = settings;
    this.cse = cse;
    this.device = device;
    this.clock = clock;
    this.timers = timers;
    this.newId = newId;
    this.measure = (rec) => measurements.record(rec);
    this.log = log;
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
    this.handles = [];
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
      preControl: 'IDLE',          // IDLE | BLOCKED until a command exists
      reconciler: null,
      commandIssued: false,
      processedTelemetry: new Set(),
      processedAcks: new Set(),
      received: new Set(),
      bAlarmed: false,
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
    return r.reconciler ? r.reconciler.status : r.preControl;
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

  async _safePause() {
    try {
      await this.device.pause();
    } catch (e) {
      this.log.warn(`device pause failed: ${e.message}`);
    }
  }

  // --------------------------------------------------------- records (§3, §5)
  _alarm(severity, reason) {
    const r = this.run;
    if (!r) return;
    const rec = { run_id: r.runId, alarm_id: this.newId('alm'), severity, reason, timestamp: isoMs(this.clock.nowMs()) };
    r.events.addAlarm(rec);
    this._touch();
    this.cse.createCin('alarms', rec).catch((e) => this.log.warn(`alarm not stored: ${e.message}`));
  }

  _audit(action, result, commandId = null) {
    const r = this.run;
    if (!r) return;
    const rec = { run_id: r.runId, event_id: this.newId('aud'), actor: 'controller', action, result,
      timestamp: isoMs(this.clock.nowMs()), command_id: commandId };
    r.events.addAudit(rec);
    this._touch();
    this.cse.createCin('audit', rec).catch((e) => this.log.warn(`audit not stored: ${e.message}`));
  }

  // ---------------------------------------------------------- lifecycle (§8)
  async start() {
    if (this.busy) throw errors.conflict('a lifecycle or scenario operation is in progress');
    if (this.ready) throw errors.conflict('run is already ready');
    return this._coordinate();
  }

  async testReset() {
    if (this.busy) throw errors.conflict('a lifecycle or scenario operation is in progress');
    if (!this.startedOk || !this.resetEligible) {
      throw errors.notReady('operator start is required (cold start or peer failure)');
    }
    return this._coordinate();
  }

  async pause() {
    this._closeGate();
    try {
      const r = await this.device.pause();
      if (!r || r.paused !== true) throw new Error('unexpected pause response');
    } catch (e) {
      throw errors.dependencyUnavailable(`device pause failed: ${e.message}`);
    }
    return { paused: true };
  }

  async _coordinate() {
    this.busy = true;
    try {
      this._closeGate();
      const step = async (label, fn, check) => {
        let r;
        try {
          r = await fn();
        } catch (e) {
          throw errors.dependencyUnavailable(`${label} failed: ${e.message}`);
        }
        if (!check(r)) throw errors.dependencyUnavailable(`${label} returned an unexpected response`);
        return r;
      };
      await step('device pause', () => this.device.pause(), (r) => r && r.paused === true);
      const runId = this.newId('run');
      await step('device prepare', () => this.device.prepare(runId), (r) => r && r.run_id === runId && r.prepared === true);
      this.run = this._newRun(runId);
      this.runId = runId;
      const rec = await step('initial state check', () => this.cse.getLatest('state'),
        (x) => x && isState(x.payload) && x.payload.run_id === runId && x.payload.active_path === 'A');
      this.run.deviceState = rec.payload;
      await step('device resume', () => this.device.resume(runId), (r) => r && r.run_id === runId && r.ready === true);
      await step('device health', () => this.device.healthz(), (h) => h && h.run_id === runId && h.run_ready === true);
      this.ready = true;
      this.startedOk = true;
      this.resetEligible = true;
      this.dependencyFailure = null;
      this._startTimers();
      this._audit('RUN_STARTED', `run ready (${this.mode})`);
      this.log.info(`run ${runId} ready (${this.mode})`);
      return { run_id: runId, ready: true };
    } catch (e) {
      this._closeGate();
      this.dependencyFailure = e.message;
      await this._safePause();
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
    this.queue.run(() => {
      if (!this._alive(gen)) return;
      if (this.run.detector.expire(this.clock.nowMs())) this._afterCountChange();
    });
    if (this.mode === 'polling') this.pollTelemetry(gen);
  }

  async probePeer(gen = this.generation) {
    if (!this._alive(gen)) return;
    let h;
    try {
      h = await this.device.healthz();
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
    const gen = this.generation;
    return this.queue.run(async () => {
      if (!this._alive(gen)) return;
      const records = await this._retrieve('telemetry', ref);
      if (!records || !this._alive(gen)) return;
      await this._admitTelemetry(records, receivedAtMs, gen);
    });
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
          records = await this.cse.listCins('telemetry', this.s.mni.telemetry);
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

  async _retrieve(container, ref) {
    try {
      if (ref && this.cse.retrieveCin) return [await this.cse.retrieveCin(container, ref)];
      const recs = await this.cse.listCins(container, HINT_LOOKBACK);
      return ref ? recs.filter((r) => r.resource_id === ref) : recs;
    } catch (e) {
      this.log.warn(`${container} retrieval failed: ${e.message}`);
      return null;
    }
  }

  async _admitTelemetry(records, receivedAtMs, gen) {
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
      this._recordObservation(obs, now, receivedAtMs);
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
    if (receivedAtMs != null && !run.received.has(p.event_id)) {
      run.received.add(p.event_id);
      this.measure({ ...base, stage: 'TELEMETRY_RECEIVED', timestamp_ms: receivedAtMs });
    }
    if (obs.aValid) this.measure({ ...base, stage: 'TELEMETRY_ACQUIRED', timestamp_ms: now });
    if (obs.detected) this.measure({ ...base, stage: 'FAULT_DETECTED', timestamp_ms: now });
  }

  _afterCountChange() {
    const run = this.run;
    if (!run.reconciler && run.preControl === 'BLOCKED' && !run.detector.confirmed) {
      run.preControl = 'IDLE';
      this._touch();
      this._audit('CONTROL_STATE', 'IDLE: A anomaly condition cleared');
    }
  }

  async _decide(obs, gen) {
    const run = this.run;
    const control = this._control();
    if (control === 'SUCCESS' && run.deviceState && run.deviceState.active_path === 'B') {
      const bad = !obs.bHealthy;          // §4.5: alarm only, never fail back
      if (bad && !run.bAlarmed) this._alarm('WARNING', 'path B degraded after failover; no automatic failback');
      run.bAlarmed = bad;
    }
    if (run.reconciler) return;           // PENDING/UNKNOWN/SUCCESS/FAILED are not overridden
    if (!run.detector.confirmed) {
      this._afterCountChange();
      return;
    }
    if (run.commandIssued || !run.deviceState || run.deviceState.active_path !== 'A') return;
    if (obs.bHealthy) {
      await this._issueCommand(obs.sample, gen);
      return;
    }
    if (run.preControl !== 'BLOCKED') {
      run.preControl = 'BLOCKED';
      this._touch();
      this._alarm('WARNING', 'path A persistently abnormal but backup path B is unavailable');
    }
  }

  // ------------------------------------------------------- command + §9
  async _issueCommand(sample, gen) {
    const run = this.run;
    run.commandIssued = true; // at most one command ID per run, even if the peer check fails
    let h = null;
    try {
      h = await this.device.healthz();
    } catch (e) {
      h = null;
    }
    if (!h || h.run_id !== run.runId || h.run_ready !== true) {
      await this._peerFailure('device not ready before command');
      return;
    }
    if (!this._alive(gen)) return;
    const now = this.clock.nowMs();
    const cmd = { run_id: run.runId, command_id: this.newId('cmd'), action: 'SWITCH_PATH', from_path: 'A',
      target_path: 'B', trigger_event_id: sample.event_id, issued_at: isoMs(now) };
    const t2Mono = this.clock.monoMs();
    run.reconciler = new CommandReconciler(cmd, { t2Mono, timeoutMs: this.s.ack_timeout_ms });
    if (run.dropAckNotify) run.ackNotifyDropFor = cmd.command_id;
    this._touch();
    this._later(this.s.ack_timeout_ms + 1, () => this._onDeadline(gen));
    this.measure({ run_id: run.runId, event_id: sample.event_id, command_id: cmd.command_id,
      stage: 'COMMAND_SENT', timestamp_ms: now });
    this._audit('COMMAND_SENT', `SWITCH_PATH A->B (trigger ${sample.event_id})`, cmd.command_id);
    // Not awaited: an ACK may be reconciled before the CREATE response arrives (F18).
    this.cse.createCin('commands', cmd).then(
      () => this.log.info(`command ${cmd.command_id} created`),
      (e) => this.log.warn(`command ${cmd.command_id} CREATE outcome unknown/failed: ${e.message}`),
    );
  }

  onAckNotification(ref) {
    const gen = this.generation;
    return this.queue.run(async () => {
      if (!this._alive(gen)) return;
      const run = this.run;
      if (!run.reconciler) return;
      if (run.ackNotifyDropFor === run.reconciler.command.command_id) {
        this.log.info('ACK_NOTIFY_DROP: ignoring ACK notification (test hook)');
        return;
      }
      const records = await this._retrieve('acknowledgements', ref);
      if (!records || !this._alive(gen)) return;
      this._feedAcks(records);
      await this._refreshStates(gen);
      this._scheduleStateRecheck(gen);
    });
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
      this._handleControlEvents(r.events);
    }
  }

  async _refreshStates(gen, limit = this.s.mni.state) {
    let records;
    try {
      records = await this.cse.listCins('state', limit);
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

  _scheduleStateRecheck(gen) {
    const rc = this.run.reconciler;
    if (!rc || rc.resolved || rc.conflicted || rc.acks.size === 0) return;
    if (this.clock.monoMs() - rc.t2Mono > rc.timeoutMs) return;
    this._later(STATE_RECHECK_MS, () => this.queue.run(async () => {
      if (!this._alive(gen)) return;
      await this._refreshStates(gen);
      this._scheduleStateRecheck(gen);
    }));
  }

  _onDeadline(gen) {
    return this.queue.run(async () => {
      if (!this._alive(gen)) return;
      const events = this.run.reconciler.tick(this.clock.monoMs());
      this._handleControlEvents(events);
      if (events.some((e) => e.type === 'TIMEOUT')) await this._reconcileRound(gen, 1);
    });
  }

  async _reconcileRound(gen, round) {
    if (!this._alive(gen)) return;
    const run = this.run;
    const rc = run.reconciler;
    try {
      const acks = await this.cse.listCins('acknowledgements', this.s.mni.acknowledgements);
      if (this._alive(gen)) this._feedAcks(acks);
    } catch (e) {
      this.log.warn(`reconciliation round ${round}: ACK query failed: ${e.message}`);
    }
    if (this._alive(gen)) await this._refreshStates(gen);
    if (!this._alive(gen) || rc.resolved || rc.conflicted || round >= RECONCILE_ROUNDS) return;
    this._later(RECONCILE_GAP_MS, () => this.queue.run(() => this._reconcileRound(gen, round + 1)));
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
        resp = await this.device.scenario(body);
      } catch (e) {
        if (e.status === 409) throw errors.conflict(`device rejected scenario: ${e.message}`);
        throw errors.dependencyUnavailable(`device scenario failed: ${e.message}`);
      }
      if (!isScenarioResponse(resp) || resp.run_id !== this.runId || resp.scenario !== body.scenario) {
        throw errors.dependencyUnavailable('device returned an unexpected scenario response');
      }
      if (body.scenario === 'ACK_NOTIFY_DROP') this.run.dropAckNotify = true;
      this._audit('SCENARIO_APPLIED', `${body.scenario} applied at ${resp.applied_at}`);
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

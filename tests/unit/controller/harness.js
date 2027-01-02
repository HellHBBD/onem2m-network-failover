'use strict';
// Test harness: fake clock + timers, in-memory CSE and a scripted Device peer.

const { ControllerCore } = require('../../../controller/lib/core');
const { MeasurementLog } = require('../../../controller/lib/measurements');
const { isoMs } = require('../../../controller/lib/time');

const T0 = Date.UTC(2026, 0, 1);
const SETTINGS = {
  telemetry_interval_ms: 1000, latency_threshold_ms: 100, packet_loss_threshold_pct: 10,
  consecutive_abnormal_samples: 3, freshness_ms: 3000, ack_timeout_ms: 5000,
  mni: { telemetry: 600, commands: 200, acknowledgements: 200, state: 100, alarms: 200, audit: 1000 },
};

class FakeTime {
  constructor() {
    this.now = T0;
    this.mono = 0;
    this.timers = [];
    this.nextId = 1;
    this.clock = { nowMs: () => this.now, monoMs: () => this.mono };
    const add = (fn, ms, every) => {
      const id = this.nextId++;
      this.timers.push({ id, at: this.mono + ms, fn, every });
      return id;
    };
    const clear = (id) => { this.timers = this.timers.filter((t) => t.id !== id); };
    this.api = { setTimeout: (fn, ms) => add(fn, ms, null), setInterval: (fn, ms) => add(fn, ms, ms),
      clearTimeout: clear, clearInterval: clear };
  }

  /** Advance time, firing due timers in order and letting the core settle after each. */
  async advance(ms, core) {
    const target = this.mono + ms;
    for (;;) {
      const due = this.timers.filter((t) => t.at <= target).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      this.now += due.at - this.mono;
      this.mono = due.at;
      if (due.every) due.at += due.every;
      else this.timers = this.timers.filter((t) => t !== due);
      due.fn();
      await settle(core);
    }
    this.now += target - this.mono;
    this.mono = target;
    await settle(core);
  }
}

async function settle(core) {
  for (let i = 0; i < 5; i++) {
    await new Promise((r) => setImmediate(r));
    if (core) await core.idle();
  }
}

class FakeCSE {
  constructor(time) {
    this.time = time;
    this.c = { telemetry: [], commands: [], acknowledgements: [], state: [], alarms: [], audit: [] };
    this.n = 0;
    this.down = false;
    this.lists = [];   // container of every listCins call
  }

  _check() {
    if (this.down) return Promise.reject(new Error('CSE unavailable'));
    return null;
  }

  createCin(container, payload) {
    const err = this._check();
    if (err) return err;
    this.n += 1;
    const rec = { resource_id: `cin${String(this.n).padStart(6, '0')}`, resource_name: `cin_${this.n}`,
      payload: JSON.parse(JSON.stringify(payload)), created_at: isoMs(this.time.now) };
    this.c[container].push(rec);
    return Promise.resolve(rec);
  }

  getLatest(container) {
    const err = this._check();
    if (err) return err;
    const list = this.c[container];
    return Promise.resolve(list.length ? list[list.length - 1] : null);
  }

  listCins(container, limit = 1000) {
    this.lists.push(container);
    const err = this._check();
    if (err) return err;
    return Promise.resolve([...this.c[container]].reverse().slice(0, limit));
  }

  payloads(container) {
    return this.c[container].map((r) => r.payload);
  }
}

/** Minimal scripted device: lifecycle + publishes initial state on prepare. */
class FakeDevice {
  constructor(cse, time) {
    this.cse = cse;
    this.time = time;
    this.runId = null;
    this.ready = false;
    this.healthy = true;
    this.calls = [];
    this.scenarioResponse = null;
  }

  async healthz() {
    if (!this.healthy) throw new Error('timeout');
    return { callback_ready: true, run_ready: this.ready, run_id: this.runId };
  }

  async pause() { this.calls.push('pause'); this.ready = false; return { paused: true }; }

  async prepare(runId) {
    this.calls.push('prepare');
    this.runId = runId;
    await this.cse.createCin('state', { run_id: runId, active_path: 'A', last_command_id: null, timestamp: isoMs(this.time.now) });
    return { run_id: runId, prepared: true };
  }

  async resume(runId) { this.calls.push('resume'); this.ready = true; return { run_id: runId, ready: true }; }

  async scenario(body) {
    this.calls.push(`scenario:${body.scenario}`);
    return this.scenarioResponse || { run_id: body.run_id, scenario: body.scenario, applied_at: isoMs(this.time.now),
      ...(/^(FAULT|RECOVER)_/.test(body.scenario) ? { changed: this.changed !== false } : {}) };
  }
}

function makeCore({ mode = 'notification', testMode = true } = {}) {
  const time = new FakeTime();
  const cse = new FakeCSE(time);
  const device = new FakeDevice(cse, time);
  const measurements = new MeasurementLog(null);
  let n = 0;
  const journal = [];
  const core = new ControllerCore({ settings: SETTINGS, cse, device, clock: time.clock, timers: time.api,
    newId: (p) => `${p}-${++n}`, measurements,
    journal: (kind, rec) => journal.push({ kind, ...rec }), testMode, acquisitionMode: mode });
  core.callbackReady = true;
  return { core, time, cse, device, measurements, journal };
}

const healthy = () => ({ latency_ms: 20, packet_loss_pct: 0, status: 'UP' });
const bad = () => ({ latency_ms: 200, packet_loss_pct: 20, status: 'UP' });

/** Build a telemetry payload; `a`/`b` override path fields; `bAgeMs` makes B older. */
function sample(runId, seq, nowMs, { a = healthy(), b = healthy(), bAgeMs = 0, active = 'A', eventId } = {}) {
  return {
    run_id: runId, event_id: eventId || `${runId}-evt-${seq}`, sequence: seq, timestamp: isoMs(nowMs), active_path: active,
    paths: { A: { ...a, measured_at: isoMs(nowMs) }, B: { ...b, measured_at: isoMs(nowMs - bAgeMs) } },
  };
}

/** Device publishes a sample one second later and the Controller is notified. */
async function publish(h, seq, opts) {
  await h.time.advance(1000, h.core);
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, seq, h.time.now, opts));
  await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  await settle(h.core);
  return rec;
}

/** Simulate the Device executing the pending command (state then ACK). */
async function deviceExecutes(h, { success = true, ack = true, notify = true, delayMs = 100 } = {}) {
  const cmd = h.cse.payloads('commands').slice(-1)[0];
  await h.time.advance(delayMs, h.core);
  const ts = isoMs(h.time.now);
  const prior = h.cse.payloads('state').filter((s) => s.run_id === cmd.run_id).at(-1);
  await h.cse.createCin('state', success
    ? { run_id: cmd.run_id, active_path: cmd.target_path, last_command_id: cmd.command_id, timestamp: ts }
    : { ...prior, timestamp: ts });
  if (!ack) return cmd;
  const rec = await h.cse.createCin('acknowledgements', { run_id: cmd.run_id, command_id: cmd.command_id,
    status: success ? 'SUCCESS' : 'FAILED', active_path: success ? cmd.target_path : cmd.from_path,
    message: success ? 'switched' : 'failed', timestamp: ts });
  if (notify) await h.core.onAckNotification(rec.resource_id);
  await settle(h.core);
  return cmd;
}

/** Make CSE queries hang, like a frozen CSE. While frozen, call time.advance(ms) without the core. */
function freezeQueries(h) {
  const orig = h.cse.listCins.bind(h.cse);
  const waiting = [];
  h.cse.listCins = (...args) => new Promise((resolve) => { waiting.push(() => resolve(orig(...args))); });
  return {
    waiting,
    release() {
      h.cse.listCins = orig;
      waiting.splice(0).forEach((answer) => answer());
    },
  };
}

module.exports = { freezeQueries, makeCore, sample, publish, deviceExecutes, healthy, bad, settle, T0, SETTINGS, FakeTime };

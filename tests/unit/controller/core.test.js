'use strict';
// Controller core with an in-memory CSE and a scripted Device: lifecycle, scenarios F01–F22.
const test = require('node:test');
const assert = require('node:assert/strict');
const { freezeQueries, makeCore, publish, deviceExecutes, bad, healthy, settle, sample } = require('./harness');

async function started(opts) {
  const h = makeCore(opts);
  const r = await h.core.start();
  assert.equal(r.ready, true);
  return h;
}
const stages = (h) => h.measurements.records.map((m) => m.stage);
const status = (h) => h.core.statusSnapshot();

test('start: pause -> prepare -> initial state check -> resume -> health -> ready (P00)', async () => {
  const h = makeCore();
  assert.throws(() => h.core.statusSnapshot(), { code: 'NOT_READY' });
  const r = await h.core.start();
  assert.deepEqual(h.device.calls, ['pause', 'prepare', 'resume']);
  assert.equal(r.run_id, h.device.runId);
  assert.deepEqual(h.core.healthz(), { callback_ready: true, run_ready: true, run_id: r.run_id });
  const s = status(h);
  assert.equal(s.control_status, 'IDLE');
  assert.equal(s.active_path, 'A');
  assert.equal(s.latest_telemetry, null);
  await assert.rejects(h.core.start(), { code: 'CONFLICT' });
});

test('start fails closed when the initial state cannot be verified', async () => {
  const h = makeCore();
  h.device.prepare = async (runId) => ({ run_id: runId, prepared: true });  // publishes nothing
  await assert.rejects(h.core.start(), { code: 'DEPENDENCY_UNAVAILABLE' });
  assert.equal(h.core.ready, false);
  assert.equal(h.device.calls.at(-1), 'pause');
  assert.throws(() => h.core.statusSnapshot(), { code: 'DEPENDENCY_UNAVAILABLE' });
});

test('NORMAL: no command, no alarm (F01)', async () => {
  const h = await started();
  for (let i = 1; i <= 5; i++) await publish(h, i);
  assert.equal(h.cse.payloads('commands').length, 0);
  assert.equal(status(h).control_status, 'IDLE');
  assert.equal(status(h).latest_telemetry.sequence, 5);
});

test('TRANSIENT: fewer than 3 consecutive abnormal samples sends no command (F02)', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  await publish(h, 2, { a: bad() });
  await publish(h, 3);
  await publish(h, 4, { a: bad() });
  assert.equal(h.cse.payloads('commands').length, 0);
});

test('PERSISTENT: A->B after the 3rd abnormal sample, confirmed by ACK + state (F03)', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  await publish(h, 2, { a: bad() });
  assert.equal(h.cse.payloads('commands').length, 0);
  const third = await publish(h, 3, { a: bad() });
  const cmds = h.cse.payloads('commands');
  assert.equal(cmds.length, 1);
  assert.equal(cmds[0].trigger_event_id, third.payload.event_id);
  assert.equal(status(h).control_status, 'PENDING');
  assert.equal(status(h).pending_command_id, cmds[0].command_id);
  await publish(h, 4, { a: bad() });
  assert.equal(h.cse.payloads('commands').length, 1);         // one unresolved command at a time
  await deviceExecutes(h);
  const s = status(h);
  assert.equal(s.control_status, 'SUCCESS');
  assert.equal(s.active_path, 'B');
  assert.equal(s.last_command_id, cmds[0].command_id);
  assert.equal(s.pending_command_id, null);
  assert.deepEqual(stages(h).filter((x) => !x.startsWith('TELEMETRY')),
    ['FAULT_DETECTED', 'COMMAND_SENT', 'CONTROL_CONFIRMED']);
  const sent = h.measurements.records.find((m) => m.stage === 'COMMAND_SENT');
  assert.equal(sent.timestamp_ms, Date.parse(cmds[0].issued_at));
  const types = h.core.eventHistory(100).items.map((e) => e.type);
  assert.ok(types.includes('COMMAND') && types.includes('ACK'));
});

test('BOTH_BAD: BLOCKED with alarm, then B recovers while A is still abnormal -> command (F04)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad(), b: bad() });
  assert.equal(status(h).control_status, 'BLOCKED');
  assert.equal(h.cse.payloads('commands').length, 0);
  assert.equal(h.cse.payloads('alarms').length, 1);
  await publish(h, 4, { a: bad(), b: bad() });
  assert.equal(h.cse.payloads('alarms').length, 1);            // alarm on transition only
  await publish(h, 5, { a: bad() });
  assert.equal(status(h).control_status, 'PENDING');
});

test('BOTH_BAD then A recovers -> IDLE (F04)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad(), b: bad() });
  await publish(h, 4, { b: bad() });
  assert.equal(status(h).control_status, 'IDLE');
});

test('STALE_BACKUP: B older than 3 s forbids switching (F05)', async () => {
  const h = await started();
  for (let i = 1; i <= 4; i++) await publish(h, i, { a: bad(), bAgeMs: 3500 + i * 1000 });
  assert.equal(h.cse.payloads('commands').length, 0);
  assert.equal(status(h).control_status, 'BLOCKED');
});

test('duplicate notifications and gaps do not fake three in a row (F06)', async () => {
  const h = await started();
  const r1 = await publish(h, 1, { a: bad() });
  await h.core.onTelemetryNotification(r1.resource_id, h.time.now);           // duplicate hint
  const forged = await h.cse.createCin('telemetry', sample(h.core.runId, 1, h.time.now - 500, { a: bad() }));
  await h.core.onTelemetryNotification(forged.resource_id, h.time.now);       // same event, other content
  assert.equal(h.core.run.detector.count, 1);
  assert.ok(h.cse.payloads('audit').some((x) => x.action === 'SECURITY_TELEMETRY_CONFLICT'));
  await publish(h, 2, { a: bad() });
  await publish(h, 4, { a: bad() });  // gap
  assert.equal(h.cse.payloads('commands').length, 0);
  assert.equal(h.core.run.detector.count, 1);
});

test('ACK_DROP: UNKNOWN after 5 s, no SUCCESS without a complete ACK (F08)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h, { ack: false });
  await h.time.advance(5000, h.core);
  assert.equal(status(h).control_status, 'UNKNOWN');
  await h.time.advance(4000, h.core);                          // reconciliation rounds
  assert.equal(status(h).control_status, 'UNKNOWN');
  assert.equal(h.measurements.records.filter((m) => m.stage === 'CONTROL_TIMEOUT').length, 1);
  assert.ok(!stages(h).includes('CONTROL_CONFIRMED'));
  assert.equal(status(h).pending_command_id, h.cse.payloads('commands')[0].command_id);
});

test('EXECUTION_FAIL: matching FAILED ACK + A/null state -> FAILED (F09)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h, { success: false });
  assert.equal(status(h).control_status, 'FAILED');
  assert.equal(status(h).active_path, 'A');
  assert.ok(stages(h).includes('CONTROL_FAILED'));
});

test('RECOVERY after success keeps B, no repeated switching (F10)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h);
  for (let i = 4; i <= 8; i++) await publish(h, i, { active: 'B' });
  assert.equal(h.cse.payloads('commands').length, 1);
  assert.equal(status(h).control_status, 'SUCCESS');
});

test('LINK_DOWN needs three samples too (F11)', async () => {
  const h = await started();
  const down = { latency_ms: 20, packet_loss_pct: 100, status: 'DOWN' };
  await publish(h, 1, { a: down });
  await publish(h, 2, { a: down });
  assert.equal(h.cse.payloads('commands').length, 0);
  await publish(h, 3, { a: down });
  assert.equal(h.cse.payloads('commands').length, 1);
});

test('CSE unavailable: retrieval errors never produce control (F12)', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  h.cse.down = true;
  await h.time.advance(1000, h.core);
  await h.core.onTelemetryNotification('cin999999', h.time.now);
  h.cse.down = false;
  assert.equal(h.cse.payloads('commands').length, 0);
});

test('reset: old-run notifications are ignored by the new run (F13)', async () => {
  const h = await started();
  const old = h.core.runId;
  await publish(h, 1, { a: bad() });
  const r = await h.core.testReset();
  assert.notEqual(r.run_id, old);
  await h.cse.createCin('telemetry', sample(old, 2, h.time.now, { a: bad() }));
  await h.core.onTelemetryNotification(null, h.time.now);
  assert.equal(h.core.run.detector.count, 0);
  assert.equal(status(h).latest_telemetry, null);
});

test('lost resume response keeps the controller not ready (F13)', async () => {
  const h = makeCore();
  h.device.resume = async () => { throw new Error('socket hang up'); };
  await assert.rejects(h.core.start(), { code: 'DEPENDENCY_UNAVAILABLE' });
  assert.equal(h.core.healthz().run_ready, false);
});

test('ACK_NOTIFY_DROP: UNKNOWN at 5 s, then late SUCCESS from CSE query (F14)', async () => {
  const h = await started();
  await h.core.testScenario({ run_id: h.core.runId, scenario: 'ACK_NOTIFY_DROP' });
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h);                                     // notification ignored by hook
  assert.equal(status(h).control_status, 'PENDING');
  await h.time.advance(5000, h.core);
  const s = status(h);
  assert.equal(s.control_status, 'SUCCESS');
  const order = stages(h).filter((x) => x.startsWith('CONTROL'));
  assert.deepEqual(order, ['CONTROL_TIMEOUT', 'CONTROL_CONFIRMED']);
  assert.ok(h.core.eventHistory(100).items.some((e) => e.message.includes('late confirmation')));
});

test('state reverting to A after success revokes it to UNKNOWN (F15, B-03)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const cmd = await deviceExecutes(h);
  await publish(h, 4, { active: 'B' });
  const reads = h.cse.lists.filter((c) => c === 'state').length;
  await publish(h, 5, { active: 'B' });
  assert.equal(h.cse.lists.filter((c) => c === 'state').length, reads, 'no extra reads while they agree');
  assert.equal(status(h).control_status, 'SUCCESS');
  await h.time.advance(200, h.core);
  await h.cse.createCin('state', { run_id: cmd.run_id, active_path: 'A', last_command_id: null,
    timestamp: new Date(h.time.now).toISOString() });
  await publish(h, 6, { active: 'A' });                       // telemetry now disagrees
  const s = status(h);
  assert.equal(s.control_status, 'UNKNOWN');
  assert.equal(s.active_path, 'A');
  assert.equal(s.pending_command_id, cmd.command_id);
  assert.equal(h.cse.payloads('commands').length, 1);
});

test('peer failure closes the gate; test reset then needs operator start (F19)', async () => {
  const h = await started();
  h.device.healthy = false;
  await h.time.advance(1000, h.core);
  assert.equal(h.core.ready, false);
  assert.throws(() => h.core.statusSnapshot(), { code: 'DEPENDENCY_UNAVAILABLE' });
  h.device.healthy = true;
  await assert.rejects(h.core.testReset(), { code: 'NOT_READY' });
  await h.core.start();
  assert.equal(h.core.ready, true);
});

test('B failing persistently after a failover switches back to a healthy A (F20)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const first = await deviceExecutes(h);
  const { runId } = h.core;
  await publish(h, 4, { active: 'B', b: bad() });
  await publish(h, 5, { active: 'B', b: bad() });
  assert.equal(h.cse.payloads('commands').length, 1);          // three samples in this direction too
  assert.equal(status(h).control_status, 'SUCCESS');
  const trigger = await publish(h, 6, { active: 'B', b: bad() });
  const second = h.cse.payloads('commands')[1];
  assert.deepEqual([second.from_path, second.target_path, second.trigger_event_id, second.run_id],
    ['B', 'A', trigger.payload.event_id, runId]);
  assert.notEqual(second.command_id, first.command_id);
  assert.equal(status(h).control_status, 'PENDING');
  await deviceExecutes(h);
  const s = status(h);
  assert.deepEqual([s.control_status, s.active_path, s.last_command_id, s.run_id],
    ['SUCCESS', 'A', second.command_id, runId]);
  const results = h.core.eventHistory(200).items.filter((e) => e.type === 'ACK');
  assert.deepEqual(results.map((e) => [e.command_id, e.message]),
    [first, second].map((c) => [c.command_id, 'CONTROL_RESULT: SUCCESS']));
});

test('scenario: run mismatch 409, not ready 503, device response checked (F16)', async () => {
  const h = makeCore();
  await assert.rejects(h.core.testScenario({ run_id: 'x', scenario: 'NORMAL' }), { code: 'NOT_READY' });
  await h.core.start();
  await assert.rejects(h.core.testScenario({ run_id: 'x', scenario: 'NORMAL' }), { code: 'CONFLICT' });
  h.device.scenarioResponse = { run_id: 'other', scenario: 'NORMAL', applied_at: '2026-01-01T00:00:00.000Z' };
  await assert.rejects(h.core.testScenario({ run_id: h.core.runId, scenario: 'NORMAL' }), { code: 'DEPENDENCY_UNAVAILABLE' });
});

test('freshness expiry during silence clears BLOCKED back to IDLE', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad(), b: bad() });
  assert.equal(status(h).control_status, 'BLOCKED');
  await h.time.advance(4000, h.core);
  assert.equal(status(h).control_status, 'IDLE');
});

test('polling mode reaches the same decisions and ignores telemetry callbacks (F22)', async () => {
  const h = await started({ mode: 'polling' });
  for (let i = 1; i <= 3; i++) {
    await h.cse.createCin('telemetry', sample(h.core.runId, i, h.time.now, { a: bad() }));
    await h.core.onTelemetryNotification(null, h.time.now);     // residual callback: ignored
    await h.time.advance(1000, h.core);                          // poll tick
  }
  assert.equal(h.cse.payloads('commands').length, 1);
  assert.ok(!stages(h).includes('TELEMETRY_RECEIVED'));
  assert.equal(stages(h).filter((x) => x === 'TELEMETRY_ACQUIRED').length, 3);
});

test('polling: one query in flight, skipped ticks are counted (F22)', async () => {
  const h = await started({ mode: 'polling' });
  let release;
  const orig = h.cse.listCins.bind(h.cse);
  h.cse.listCins = (c, l) => (c === 'telemetry' ? new Promise((r) => { release = () => r(orig(c, l)); }) : orig(c, l));
  h.core.pollTelemetry();
  h.core.pollTelemetry();
  h.core.pollTelemetry();
  await settle();
  assert.equal(h.core.run.skippedPolls, 2);
  release();
  await settle(h.core);
  assert.equal(h.core.run.pollInFlight, false);
});

test('polling: a batch is processed in sequence order', async () => {
  const h = await started({ mode: 'polling' });
  const now = h.time.now + 500;
  h.time.now = now;
  for (const seq of [3, 1, 2]) await h.cse.createCin('telemetry', sample(h.core.runId, seq, now - (3 - seq) * 100, { a: bad() }));
  await h.core.pollTelemetry();
  await settle(h.core);
  assert.equal(h.core.run.detector.count, 3);
  assert.equal(h.cse.payloads('commands').length, 1);
});

test('ACK reconciled before the command CREATE response (F18)', async () => {
  const h = await started();
  const orig = h.cse.createCin.bind(h.cse);
  let finish;
  let held;
  h.cse.createCin = (c, p) => {
    if (c !== 'commands') return orig(c, p);
    held = p;                                   // CIN stored, HTTP response withheld
    return new Promise((r) => { finish = r; });
  };
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  assert.ok(held, 'command CREATE started');
  h.cse.createCin = orig;
  await h.cse.createCin('commands', held);
  await deviceExecutes(h);                      // ACK arrives while CREATE is still pending
  assert.equal(status(h).control_status, 'SUCCESS');
  finish({});
  await settle(h.core);
  assert.equal(status(h).control_status, 'SUCCESS');
});

test('healthy telemetry history and events are run-scoped and limited (F21)', async () => {
  const h = await started();
  assert.deepEqual(h.core.telemetryHistory(60).items, []);
  for (let i = 1; i <= 4; i++) await publish(h, i, healthy());
  assert.deepEqual(h.core.telemetryHistory(2).items.map((x) => x.sequence), [3, 4]);
  assert.equal(h.core.eventHistory(1).items.length, 1);
});

test('a reset that fails because the Device is down needs an operator start (B-04, F19)', async () => {
  const h = await started();
  const { pause } = h.device;
  h.device.pause = async () => { throw new Error('ECONNREFUSED'); };
  await assert.rejects(h.core.testReset(), { code: 'DEPENDENCY_UNAVAILABLE' });
  h.device.pause = pause;                                      // the Device is back
  await assert.rejects(h.core.testReset(), { code: 'NOT_READY' });
  await h.core.start();
  await h.core.testReset();
});

test('a Device restarted between runs cannot be adopted by a test reset (B-04)', async () => {
  const h = await started();
  await h.core.pause();
  h.device.runId = null;                                       // fresh process
  await assert.rejects(h.core.testReset(), { code: 'DEPENDENCY_UNAVAILABLE' });
  assert.equal(h.core.resetEligible, false);
});

test('a CSE failure during reset keeps the reset available', async () => {
  const h = await started();
  const { getLatest } = h.cse;
  h.cse.getLatest = async () => { throw new Error('CSE unavailable'); };
  await assert.rejects(h.core.testReset(), { code: 'DEPENDENCY_UNAVAILABLE' });
  h.cse.getLatest = getLatest;
  assert.equal((await h.core.testReset()).ready, true);
});

test('a pause during start is not overridden (B-08)', async () => {
  const h = makeCore();
  const { healthz } = h.device;
  h.device.healthz = async () => {
    const r = await healthz.call(h.device);
    assert.deepEqual(await h.core.pause(), { paused: true });
    return r;
  };
  await assert.rejects(h.core.start(), { code: 'NOT_READY' });
  assert.equal(h.core.ready, false);
  assert.equal(h.device.ready, false);
});

test('deadline timer firing at exactly 5000 ms is rescheduled (B-06)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  h.time.mono = h.core.run.reconciler.t2Mono + 5000;
  h.time.timers = [];                                          // the original timer has fired
  await h.core._onDeadline(h.core.generation, h.core.run.reconciler);
  assert.equal(status(h).control_status, 'PENDING');
  await h.time.advance(1, h.core);
  assert.equal(status(h).control_status, 'UNKNOWN');
});

for (const mode of ['notification', 'polling']) {
  test(`a slow CSE query does not delay the 5 s timeout, ${mode} mode (B-16)`, async () => {
    const h = await started({ mode });
    for (let i = 1; i <= 4; i++) await publish(h, i, { a: bad() });
    const { t2Mono } = h.core.run.reconciler;
    const ackReads = () => h.cse.lists.filter((c) => c === 'acknowledgements').length;
    const frozen = freezeQueries(h);
    const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 5, h.time.now, { a: bad() }));
    h.core.onTelemetryNotification(rec.resource_id, h.time.now);  // ignored in Polling: the next poll hangs
    await h.time.advance(t2Mono + 5000 - h.time.mono);
    assert.equal(status(h).control_status, 'PENDING');            // exactly 5 s is still on time
    await h.time.advance(1);
    assert.equal(status(h).control_status, 'UNKNOWN');
    const at = (stage) => h.measurements.records.filter((m) => m.stage === stage).map((m) => m.timestamp_ms);
    assert.deepEqual(at('CONTROL_TIMEOUT'), [at('COMMAND_SENT')[0] + 5001]);
    assert.equal(frozen.waiting.length, 1);                       // reconciliation still waits its turn
    frozen.release();
    await settle(h.core);
    assert.equal(ackReads(), 1);
    await h.time.advance(30000, h.core);
    assert.equal(ackReads(), 3);
  });
}

test('evidence already on its way at the deadline is late and ends reconciliation (B-16)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const { t2Mono } = h.core.run.reconciler;
  await deviceExecutes(h, { notify: false });
  const frozen = freezeQueries(h);
  h.core.onAckNotification(h.cse.c.acknowledgements[0].resource_id);
  await h.time.advance(t2Mono + 5001 - h.time.mono);
  assert.equal(status(h).control_status, 'UNKNOWN');
  frozen.release();
  await settle(h.core);
  assert.equal(status(h).control_status, 'SUCCESS');
  assert.deepEqual(stages(h).filter((s) => s.startsWith('CONTROL_')), ['CONTROL_TIMEOUT', 'CONTROL_CONFIRMED']);
  await h.time.advance(5000, h.core);
  assert.equal(h.cse.lists.filter((c) => c === 'acknowledgements').length, 1);
});

test('the deadline of an old run does not touch the new one (B-16, F13)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const oldGeneration = h.core.generation;
  await h.core.testReset();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  h.time.mono = h.core.run.reconciler.t2Mono + 6000;
  h.core._onDeadline(oldGeneration, h.core.run.reconciler);
  assert.equal(status(h).control_status, 'PENDING');
  h.core._onDeadline(h.core.generation, h.core.run.reconciler);
  assert.equal(status(h).control_status, 'UNKNOWN');
});

test('a slow CSE query does not delay freshness expiry (B-16)', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad(), b: bad() });
  assert.equal(status(h).control_status, 'BLOCKED');
  freezeQueries(h);
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 4, h.time.now, { a: bad(), b: bad() }));
  h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  await h.time.advance(4000);
  assert.equal(status(h).control_status, 'IDLE');
});

test('data that expires during the peer check sends no command (B-07)', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  await publish(h, 2, { a: bad() });
  const { healthz } = h.device;
  const slow = async () => { h.time.now += 900; return healthz.call(h.device); };
  await h.time.advance(1000, h.core);
  h.device.healthz = slow;
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 3, h.time.now, { a: bad(), bAgeMs: 2900 }));
  await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  await settle(h.core);
  assert.equal(h.cse.payloads('commands').length, 0);
  h.device.healthz = healthz;
  await publish(h, 4, { a: bad() });                          // the run can still switch later
  assert.equal(h.cse.payloads('commands').length, 1);
});

test('a failed probe before the command sends nothing and closes the gate', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  await publish(h, 2, { a: bad() });
  await h.time.advance(1000, h.core);
  h.device.healthy = false;
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 3, h.time.now, { a: bad() }));
  await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  await settle(h.core);
  assert.equal(h.cse.payloads('commands').length, 0);
  assert.equal(h.core.ready, false);
});

test('a query answered after a reset cannot touch the new run (F13)', async () => {
  const h = await started();
  await publish(h, 1, { a: bad() });
  const orig = h.cse.listCins.bind(h.cse);
  let release;
  h.cse.listCins = (c, l) => new Promise((r) => { release = () => { h.cse.listCins = orig; r(orig(c, l)); }; });
  const pending = h.core.onTelemetryNotification(null, h.time.now);
  await settle();
  const { run_id: runId } = await h.core.testReset();
  // The late answer even contains a sample of the new run.
  await h.cse.createCin('telemetry', sample(runId, 1, h.time.now, { a: bad() }));
  release();
  await pending;
  assert.equal(h.core.run.detector.count, 0);
  assert.equal(status(h).latest_telemetry, null);
});

test('at most three reconciliation rounds after a timeout', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h, { ack: false });
  const before = h.cse.lists.filter((c) => c === 'acknowledgements').length;
  await h.time.advance(30000, h.core);
  assert.equal(h.cse.lists.filter((c) => c === 'acknowledgements').length - before, 3);
});

test('State that becomes visible after the ACK is found before the deadline', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const orig = h.cse.listCins.bind(h.cse);
  h.cse.listCins = (c, l) => (c === 'state' ? Promise.resolve([]) : orig(c, l));
  await deviceExecutes(h);
  assert.equal(status(h).control_status, 'PENDING');
  h.cse.listCins = orig;
  await h.time.advance(400, h.core);
  assert.equal(status(h).control_status, 'SUCCESS');
  assert.ok(!stages(h).includes('CONTROL_TIMEOUT'));
});

test('scenario and lifecycle operations exclude each other (409)', async () => {
  const h = await started();
  const body = { run_id: h.core.runId, scenario: 'NORMAL' };
  const { scenario } = h.device;
  let answer;
  h.device.scenario = () => {
    h.device.scenario = scenario;                              // only the first call is held
    return new Promise((r) => { answer = r; });
  };
  const first = h.core.testScenario(body);
  await assert.rejects(h.core.testScenario(body), { code: 'CONFLICT' });
  await assert.rejects(h.core.testReset(), { code: 'CONFLICT' });
  await assert.rejects(h.core.start(), { code: 'CONFLICT' });
  answer({ ...body, applied_at: '2026-01-01T00:00:00.000Z' });
  await first;
  const reset = h.core.testReset();
  await assert.rejects(h.core.testScenario(body), { code: 'CONFLICT' });
  await reset;
});

test('duplicate notifications share queries (B-10)', async () => {
  const h = await started();
  await h.time.advance(1000, h.core);
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 1, h.time.now));
  const before = h.cse.lists.length;
  await Promise.all(Array.from({ length: 500 }, () => h.core.onTelemetryNotification(rec.resource_id, h.time.now)));
  assert.equal(h.cse.lists.length - before, 1);
  assert.equal(status(h).latest_telemetry.sequence, 1);
  await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  assert.equal(h.cse.lists.length - before, 1);
});

test('during a query, a duplicate adds no query and a new CIN adds one (B-10)', async () => {
  const h = await started();
  await h.time.advance(1000, h.core);
  const orig = h.cse.listCins.bind(h.cse);
  let answer;
  const holdNextQuery = () => {
    h.cse.listCins = (c, l) => {
      h.cse.listCins = orig;
      const records = orig(c, l);                              // what the CSE holds at this moment
      return new Promise((r) => { answer = () => r(records); });
    };
  };
  const add = (seq) => h.cse.createCin('telemetry', sample(h.core.runId, seq, h.time.now));
  const notify = (rec) => h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  const before = h.cse.lists.length;

  const one = await add(1);
  holdNextQuery();
  let pending = [notify(one)];
  await settle();                                              // the query is now in flight
  pending.push(notify(one));
  answer();
  await Promise.all(pending);
  assert.equal(h.cse.lists.length - before, 1);

  const two = await add(2);
  holdNextQuery();
  pending = [notify(two)];
  await settle();
  pending.push(notify(await add(3)));                          // not in the answer on its way
  answer();
  await Promise.all(pending);
  assert.equal(h.cse.lists.length - before, 3);
  assert.equal(status(h).latest_telemetry.sequence, 3);
});

test('a failed retrieval is retried a bounded number of times (F12)', async () => {
  const h = await started();
  await h.time.advance(1000, h.core);
  const rec = await h.cse.createCin('telemetry', sample(h.core.runId, 1, h.time.now));
  h.cse.down = true;
  await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  h.cse.down = false;
  await h.time.advance(300, h.core);
  assert.equal(status(h).latest_telemetry.sequence, 1);
  h.cse.down = true;
  const before = h.cse.lists.length;
  await h.core.onTelemetryNotification('cin999999', h.time.now);
  await h.time.advance(900, h.core);
  assert.equal(h.cse.lists.length - before, 3);
});

test('CIN creates never overlap within a container (B-15)', async () => {
  const h = await started();
  const active = {};
  let overlap = 0;
  h.cse.createCin = async (c) => {
    active[c] = (active[c] || 0) + 1;
    if (active[c] > 1) overlap += 1;
    await new Promise((r) => setTimeout(r, 2));
    active[c] -= 1;
  };
  for (let i = 0; i < 5; i++) {
    h.core._audit('TEST', `${i}`);
    h.core._alarm('INFO', `${i}`);
  }
  await Promise.all(Object.values(h.core.creates));
  assert.equal(overlap, 0);
  assert.deepEqual(active, { audit: 0, alarms: 0 });
});

test('a failed audit write is journaled as not stored; the event is still shown', async () => {
  const h = await started();
  h.cse.down = true;
  h.core._audit('TEST', 'x');
  await settle(h.core);
  const row = h.journal.filter((j) => j.kind === 'audit').at(-1);
  assert.equal(row.stored, false);
  assert.equal(row.record.action, 'TEST');
  assert.ok(h.core.eventHistory(200).items.some((e) => e.message === 'TEST: x'));
});

test('the acquisition mode is kept out of CINs (B-12)', async () => {
  const h = await started({ mode: 'polling' });
  await settle(h.core);
  assert.ok(!/polling|notification/i.test(JSON.stringify(h.cse.c)));
  const run = h.journal.find((j) => j.kind === 'run');
  assert.deepEqual([run.run_id, run.acquisition_mode], [h.core.runId, 'polling']);
});

test('a later scenario ends ACK_NOTIFY_DROP', async () => {
  const h = await started();
  await h.core.testScenario({ run_id: h.core.runId, scenario: 'ACK_NOTIFY_DROP' });
  await h.core.testScenario({ run_id: h.core.runId, scenario: 'PERSISTENT' });
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h);
  assert.equal(status(h).control_status, 'SUCCESS');
});

// --------------------------------------------- bidirectional, multi-command (demo v3)
/** Failover A->B confirmed with samples 1..3. */
async function onB(opts) {
  const h = await started(opts);
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h);
  return h;
}
const commandCount = (h) => h.cse.payloads('commands').length;

test('classroom sequence: BLOCKED, A->B, no failback, B->A, no failback', async () => {
  const h = await started();
  const run = h.core.runId;
  let seq = 0;
  const feed = async (n, opts) => { for (let i = 0; i < n; i++) await publish(h, ++seq, opts); };
  await feed(5, { a: bad(), b: bad() });
  assert.deepEqual([status(h).control_status, commandCount(h)], ['BLOCKED', 0]);
  await feed(1, { a: bad() });
  await deviceExecutes(h);
  assert.deepEqual([status(h).control_status, status(h).active_path], ['SUCCESS', 'B']);
  await feed(6, { active: 'B' });
  assert.deepEqual([status(h).control_status, status(h).active_path, commandCount(h)], ['SUCCESS', 'B', 1]);
  await feed(3, { active: 'B', b: bad() });
  await deviceExecutes(h);
  await feed(6, { active: 'A' });
  assert.deepEqual([status(h).control_status, status(h).active_path, commandCount(h)], ['SUCCESS', 'A', 2]);
  const cmds = h.cse.payloads('commands');
  assert.equal(new Set(cmds.map((c) => c.command_id)).size, 2);
  assert.ok(cmds.every((c) => c.run_id === run));
  assert.ok(!stages(h).includes('CONTROL_TIMEOUT'));
});

test('on B: both bad is BLOCKED; A recovering then switches', async () => {
  const h = await onB();
  for (let i = 4; i <= 7; i++) await publish(h, i, { active: 'B', a: bad(), b: bad() });
  assert.deepEqual([status(h).control_status, status(h).pending_command_id, commandCount(h)], ['BLOCKED', null, 1]);
  await publish(h, 8, { active: 'B', b: bad() });
  assert.deepEqual([status(h).control_status, commandCount(h)], ['PENDING', 2]);
});

test('BLOCKED after a success shows that outcome again when the active path recovers', async () => {
  const h = await onB();
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', a: bad(), b: bad() });
  assert.equal(status(h).control_status, 'BLOCKED');
  await publish(h, 7, { active: 'B', a: bad() });
  assert.deepEqual([status(h).control_status, status(h).active_path], ['SUCCESS', 'B']);
});

test('on B: a stale A blocks the switch', async () => {
  const h = await onB();
  for (let seq = 4; seq <= 6; seq++) {
    await h.time.advance(1000, h.core);
    const s = sample(h.core.runId, seq, h.time.now, { active: 'B', b: bad() });
    s.paths.A.measured_at = new Date(h.time.now - 3001).toISOString();
    const rec = await h.cse.createCin('telemetry', s);
    await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
    await settle(h.core);
  }
  assert.deepEqual([status(h).control_status, commandCount(h)], ['BLOCKED', 1]);
});

test('an unresolved command blocks every further switch, whatever the paths do', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h, { ack: false });                     // the Device is on B, unconfirmed
  for (let i = 4; i <= 14; i++) await publish(h, i, { active: 'B', b: bad() });
  const s = status(h);
  assert.deepEqual([s.control_status, commandCount(h)], ['UNKNOWN', 1]);
  assert.equal(s.pending_command_id, h.cse.payloads('commands')[0].command_id);
});

test('late evidence settles the first command, and only then a second one may follow', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const cmd = await deviceExecutes(h, { ack: false });
  const at = new Date(h.time.now).toISOString();
  for (let i = 4; i <= 12; i++) await publish(h, i, { active: 'B', b: bad() });
  assert.equal(status(h).control_status, 'UNKNOWN');
  const rec = await h.cse.createCin('acknowledgements', { run_id: cmd.run_id, command_id: cmd.command_id,
    status: 'SUCCESS', active_path: 'B', message: 'switched', timestamp: at });
  await h.core.onAckNotification(rec.resource_id);
  assert.equal(status(h).control_status, 'SUCCESS');
  await publish(h, 13, { active: 'B', b: bad() });
  assert.deepEqual([status(h).control_status, commandCount(h)], ['PENDING', 2]);
});

test('delayed, duplicate or conflicting ACKs of the first command never touch the second', async () => {
  const h = await onB();
  const [firstAck] = h.cse.payloads('acknowledgements');
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', b: bad() });
  const second = h.cse.payloads('commands')[1];
  const inject = async (ack) => {
    const rec = await h.cse.createCin('acknowledgements', ack);
    await h.core.onAckNotification(rec.resource_id);
    await settle(h.core);
  };
  const rejected = () => h.cse.payloads('audit').filter((x) => x.action === 'SECURITY_ACK_REJECTED');
  await inject(firstAck);                                      // resent by the Device
  assert.equal(rejected().length, 0);
  await inject({ ...firstAck, status: 'FAILED', active_path: 'A', timestamp: new Date(h.time.now).toISOString() });
  assert.deepEqual(rejected().map((x) => x.command_id), [firstAck.command_id]);
  assert.deepEqual([status(h).control_status, status(h).pending_command_id], ['PENDING', second.command_id]);
  await deviceExecutes(h);
  assert.deepEqual([status(h).control_status, status(h).last_command_id], ['SUCCESS', second.command_id]);
  assert.equal(stages(h).filter((x) => x === 'CONTROL_CONFIRMED').length, 2);
});

test('the deadline of a settled command does not touch the next one', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  const old = h.core.run.reconciler;
  await deviceExecutes(h);
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', b: bad() });
  const sent = h.core.run.reconciler.t2Mono;
  h.core._onDeadline(h.core.generation, old);
  await h.time.advance(sent + 5000 - h.time.mono, h.core);
  assert.equal(status(h).control_status, 'PENDING');
  await h.time.advance(1, h.core);
  assert.equal(status(h).control_status, 'UNKNOWN');
  assert.equal(stages(h).filter((x) => x === 'CONTROL_TIMEOUT').length, 1);
});

test('a FAILED command is not repeated until the path conditions change', async () => {
  const h = await started();
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h, { success: false });
  for (let i = 4; i <= 10; i++) await publish(h, i, { a: bad() });
  assert.deepEqual([status(h).control_status, commandCount(h)], ['FAILED', 1]);
  await publish(h, 11, { a: bad(), b: bad() });                // the alternate goes away ...
  assert.equal(status(h).control_status, 'BLOCKED');
  await publish(h, 12, { a: bad() });                          // ... and is usable again
  assert.deepEqual([status(h).control_status, commandCount(h)], ['PENDING', 2]);
  await deviceExecutes(h);
  assert.equal(status(h).control_status, 'SUCCESS');
});

test('a FAILED B->A command leaves B active with its previous command', async () => {
  const h = await onB();
  const first = status(h).last_command_id;
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', b: bad() });
  await deviceExecutes(h, { success: false });
  assert.deepEqual([status(h).control_status, status(h).active_path, status(h).last_command_id], ['FAILED', 'B', first]);
});

test('telemetry from before a switch, admitted after it, decides nothing', async () => {
  const h = await onB();
  await h.time.advance(1000, h.core);
  for (let i = 4; i <= 6; i++) {
    const rec = await h.cse.createCin('telemetry', sample(h.core.runId, i, h.time.now - 1050, { a: bad() }));
    await h.core.onTelemetryNotification(rec.resource_id, h.time.now);
  }
  await settle(h.core);
  assert.equal(h.core.run.detector.confirmed, true);           // on A, which is no longer active
  assert.deepEqual([status(h).control_status, status(h).active_path, commandCount(h)], ['SUCCESS', 'B', 1]);
});

test('polling mode also switches in both directions', async () => {
  const h = await started({ mode: 'polling' });
  const feed = async (from, to, opts) => {
    for (let i = from; i <= to; i++) {
      await h.cse.createCin('telemetry', sample(h.core.runId, i, h.time.now, opts));
      await h.time.advance(1000, h.core);
    }
  };
  await feed(1, 3, { a: bad() });
  await deviceExecutes(h);
  await feed(4, 6, { active: 'B', b: bad() });
  await deviceExecutes(h);
  assert.deepEqual([status(h).control_status, status(h).active_path, commandCount(h)], ['SUCCESS', 'A', 2]);
});

test('path operations: a repeated one leaves no record and hooks stay armed', async () => {
  const h = await started();
  const apply = (scenario) => h.core.testScenario({ run_id: h.core.runId, scenario });
  const records = () => h.cse.payloads('audit').filter((x) => x.action === 'SCENARIO_APPLIED').length;
  await apply('ACK_NOTIFY_DROP');
  await apply('FAULT_A');
  await settle(h.core);
  assert.equal(records(), 2);
  h.device.changed = false;
  assert.equal((await apply('FAULT_A')).changed, false);
  await settle(h.core);
  assert.equal(records(), 2);
  assert.equal(h.core.run.dropAckNotify, true);
  h.device.scenarioResponse = { run_id: h.core.runId, scenario: 'FAULT_A', applied_at: '2026-01-01T00:00:00.000Z' };
  await assert.rejects(apply('FAULT_A'), { code: 'DEPENDENCY_UNAVAILABLE' });   // changed is required
});

test('ACK_NOTIFY_DROP applies to one command only', async () => {
  const h = await started();
  await h.core.testScenario({ run_id: h.core.runId, scenario: 'ACK_NOTIFY_DROP' });
  for (let i = 1; i <= 3; i++) await publish(h, i, { a: bad() });
  await deviceExecutes(h);
  await h.time.advance(5000, h.core);
  assert.equal(status(h).control_status, 'SUCCESS');
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', b: bad() });
  await deviceExecutes(h);
  assert.equal(status(h).control_status, 'SUCCESS');           // no timeout this time
  assert.equal(stages(h).filter((x) => x === 'CONTROL_TIMEOUT').length, 1);
});

test('a contradiction found while BLOCKED shows UNKNOWN and stops switching', async () => {
  const h = await onB();
  for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', a: bad(), b: bad() });
  assert.equal(status(h).control_status, 'BLOCKED');
  const [ack] = h.cse.payloads('acknowledgements');
  const rec = await h.cse.createCin('acknowledgements', { ...ack, message: 'different' });
  await h.core.onAckNotification(rec.resource_id);
  assert.deepEqual([status(h).control_status, status(h).pending_command_id], ['UNKNOWN', ack.command_id]);
  for (let i = 7; i <= 10; i++) await publish(h, i, { active: 'B', b: bad() });
  assert.equal(commandCount(h), 1);
});

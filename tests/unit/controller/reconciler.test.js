'use strict';
// §9 ACK reconciliation (F08, F09, F14, F15, F18).
const test = require('node:test');
const assert = require('node:assert/strict');
const { CommandReconciler } = require('../../../controller/lib/reconciler');
const { isoMs } = require('../../../controller/lib/time');
const { T0 } = require('./harness');

const ISSUED = T0 + 10_000;
const cmd = { run_id: 'r', command_id: 'c1', action: 'SWITCH_PATH', from_path: 'A', target_path: 'B',
  trigger_event_id: 'e3', issued_at: isoMs(ISSUED) };
const ack = (status, dt, extra = {}) => ({ run_id: 'r', command_id: 'c1', status, active_path: status === 'SUCCESS' ? 'B' : 'A',
  message: 'm', timestamp: isoMs(ISSUED + dt), ...extra });
const stateB = (dt) => ({ run_id: 'r', active_path: 'B', last_command_id: 'c1', timestamp: isoMs(ISSUED + dt) });
const stateA = (dt) => ({ run_id: 'r', active_path: 'A', last_command_id: null, timestamp: isoMs(ISSUED + dt) });
const NOW = ISSUED + 60_000;
const mk = () => new CommandReconciler(cmd, { t2Mono: 0, timeoutMs: 5000 });
const types = (evs) => evs.map((e) => e.type);

test('SUCCESS ACK plus matching B state confirms on time', () => {
  const r = mk();
  assert.deepEqual(r.addAck(ack('SUCCESS', 200), NOW, 300).events, []);  // ACK alone is not enough
  const ev = r.addStates([stateA(-5000), stateB(100)], NOW, 400);
  assert.deepEqual(ev, [{ type: 'CONFIRMED', late: false }]);
  assert.equal(r.status, 'SUCCESS');
});

test('evidence completing at exactly 5000 ms is timely; 5001 ms is late after a timeout (F18)', () => {
  const r = mk();
  r.addAck(ack('SUCCESS', 200), NOW, 0);
  assert.deepEqual(r.addStates([stateB(100)], NOW, 5000), [{ type: 'CONFIRMED', late: false }]);
  const late = mk();
  late.addAck(ack('SUCCESS', 200), NOW, 0);
  assert.deepEqual(types(late.addStates([stateB(100)], NOW, 5001)), ['TIMEOUT', 'CONFIRMED']);
  assert.equal(late.status, 'SUCCESS');
});

test('timer only fires when elapsed > timeout, then late success is recorded once (F14)', () => {
  const r = mk();
  assert.deepEqual(r.tick(5000), []);
  assert.deepEqual(types(r.tick(5001)), ['TIMEOUT']);
  assert.equal(r.status, 'UNKNOWN');
  assert.deepEqual(r.tick(9000), []);
  r.addStates([stateB(100)], NOW, 6000);
  assert.deepEqual(r.addAck(ack('SUCCESS', 200), NOW, 6100).events, [{ type: 'CONFIRMED', late: true }]);
});

test('ACK without state stays unresolved: never a false success (F08)', () => {
  const r = mk();
  r.addAck(ack('SUCCESS', 200), NOW, 100);
  r.tick(5001);
  r.addStates([stateA(-5000)], NOW, 6000);
  assert.equal(r.status, 'UNKNOWN');
});

test('FAILED ACK needs a re-published A/null state (F09)', () => {
  const r = mk();
  r.addAck(ack('FAILED', 200), NOW, 100);
  assert.equal(r.status, 'PENDING');                 // initial A state predates issued_at
  r.addStates([stateA(-5000)], NOW, 150);
  assert.equal(r.status, 'PENDING');
  assert.deepEqual(r.addStates([stateA(150)], NOW, 200), [{ type: 'FAILED', late: false }]);
});

test('conflicts: two ACKs, FAILED with B applied, SUCCESS with later A (F15)', () => {
  const two = mk();
  two.addAck(ack('SUCCESS', 200), NOW, 1);
  assert.equal(types(two.addAck(ack('FAILED', 300), NOW, 2).events)[0], 'CONFLICT');
  assert.equal(two.status, 'UNKNOWN');

  const failedB = mk();
  failedB.addStates([stateB(100)], NOW, 1);
  assert.equal(types(failedB.addAck(ack('FAILED', 200), NOW, 2).events)[0], 'CONFLICT');

  const backToA = mk();
  backToA.addAck(ack('SUCCESS', 200), NOW, 1);
  backToA.addStates([stateB(100)], NOW, 2);
  assert.equal(backToA.status, 'SUCCESS');
  const ev = backToA.addStates([stateA(900)], NOW, 3);
  assert.deepEqual(ev, [{ type: 'CONFLICT', reason: 'SUCCESS ACK with later A state', revoked: true }]);
  assert.equal(backToA.status, 'UNKNOWN');
  assert.deepEqual(backToA.addStates([stateB(1000)], NOW, 4), []);   // stays UNKNOWN
});

test('A state at the ACK time conflicts with SUCCESS; earlier A does not', () => {
  const r = mk();
  r.addStates([stateA(50), stateB(100)], NOW, 1);
  assert.equal(r.addAck(ack('SUCCESS', 200), NOW, 2).events[0].type, 'CONFIRMED');
  const r2 = mk();
  r2.addStates([stateB(100), stateA(200)], NOW, 1);
  assert.equal(r2.addAck(ack('SUCCESS', 200), NOW, 2).events[0].type, 'CONFLICT');
});

test('ACKs outside [issued_at, now], other commands and duplicates are not evidence', () => {
  const r = mk();
  assert.equal(r.addAck(ack('SUCCESS', -1), NOW, 1).reason, 'outside [issued_at, now]');
  assert.equal(r.addAck(ack('SUCCESS', 200), ISSUED + 100, 1).reason, 'outside [issued_at, now]');
  assert.equal(r.addAck(ack('SUCCESS', 200, { command_id: 'c2' }), NOW, 1).reason, 'not this command');
  assert.equal(r.addAck({ ...ack('SUCCESS', 200), active_path: 'A' }, NOW, 1).reason, 'invalid');
  assert.equal(r.addAck(ack('SUCCESS', 200), NOW, 1).accepted, true);
  assert.equal(r.addAck(ack('SUCCESS', 200), NOW, 1).reason, 'duplicate');
});

test('future and other-run states are ignored', () => {
  const r = mk();
  r.addAck(ack('SUCCESS', 200), NOW, 1);
  assert.deepEqual(r.addStates([stateB(100)], ISSUED + 50, 2), []);   // future relative to now
  assert.deepEqual(r.addStates([{ ...stateB(100), run_id: 'old' }], NOW, 3), []);
  assert.equal(r.status, 'PENDING');
});

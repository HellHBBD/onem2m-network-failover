'use strict';
// §4.1–4.2 anomaly detection, including the F06/F17 boundaries.
const test = require('node:test');
const assert = require('node:assert/strict');
const { AnomalyDetector } = require('../../../controller/lib/detector');
const { isoMs } = require('../../../controller/lib/time');
const { sample, healthy, bad, T0 } = require('./harness');

const RUN = 'run-1';
const at = (i) => T0 + i * 1000;

function feed(d, specs) {
  return specs.map(([seq, opts = {}, evalDelay = 0]) => d.observe(sample(RUN, seq, at(seq), opts), at(seq) + evalDelay));
}

test('three consecutive abnormal A samples confirm, with one detection transition', () => {
  const d = new AnomalyDetector(RUN);
  const r = feed(d, [[1, { a: bad() }], [2, { a: bad() }], [3, { a: bad() }], [4, { a: bad() }]]);
  assert.deepEqual(r.map((x) => x.count), [1, 2, 3, 4]);
  assert.deepEqual(r.map((x) => x.detected), [false, false, true, false]);
  assert.equal(d.confirmed, true);
  assert.equal(r[2].alternateHealthy, true);
});

test('threshold boundaries count as abnormal (F17)', () => {
  for (const a of [{ latency_ms: 100, packet_loss_pct: 0, status: 'UP' },
    { latency_ms: 20, packet_loss_pct: 10, status: 'UP' },
    { latency_ms: 20, packet_loss_pct: 0, status: 'DOWN' }]) {
    const d = new AnomalyDetector(RUN);
    assert.equal(feed(d, [[1, { a }]])[0].activeAbnormal, true);
  }
  const d = new AnomalyDetector(RUN);
  assert.equal(feed(d, [[1, { a: { latency_ms: 99.9, packet_loss_pct: 9.99, status: 'UP' } }]])[0].activeAbnormal, false);
});

test('B health boundaries: latency 100 or loss 10 is not healthy', () => {
  const d = new AnomalyDetector(RUN);
  const r = feed(d, [[1, { b: { latency_ms: 100, packet_loss_pct: 0, status: 'UP' } }],
    [2, { b: { latency_ms: 20, packet_loss_pct: 10, status: 'UP' } }], [3, {}]]);
  assert.deepEqual(r.map((x) => x.alternateHealthy), [false, false, true]);
});

test('freshness: age exactly 3000 ms is valid, 3001 ms is not (F17)', () => {
  const d = new AnomalyDetector(RUN);
  const ok = d.observe(sample(RUN, 1, at(1), { a: bad() }), at(1) + 3000);
  assert.equal(ok.activeValid, true);
  const d2 = new AnomalyDetector(RUN);
  const stale = d2.observe(sample(RUN, 1, at(1), { a: bad() }), at(1) + 3001);
  assert.equal(stale.activeValid, false);
  assert.equal(stale.count, 0);
});

test('stale B does not count as healthy but A still counts (F05)', () => {
  const d = new AnomalyDetector(RUN);
  const r = feed(d, [[1, { a: bad(), bAgeMs: 3500 }], [2, { a: bad(), bAgeMs: 4500 }], [3, { a: bad(), bAgeMs: 5500 }]]);
  assert.equal(r[2].count, 3);
  assert.equal(r[2].alternateUsable, false);
  assert.equal(r[2].alternateHealthy, false);
});

test('future timestamps are unusable and break the run', () => {
  const d = new AnomalyDetector(RUN);
  feed(d, [[1, { a: bad() }], [2, { a: bad() }]]);
  const future = d.observe(sample(RUN, 3, at(3) + 5000, { a: bad() }), at(3));
  assert.equal(future.activeValid, false);
  assert.equal(d.count, 0);
});

test('a sequence gap resets the count; the current abnormal sample counts as 1 (F06)', () => {
  const d = new AnomalyDetector(RUN);
  const r = feed(d, [[1, { a: bad() }], [2, { a: bad() }], [4, { a: bad() }]]);
  assert.equal(r[2].gap, true);
  assert.equal(r[2].count, 1);
});

test('duplicates and older sequences are not recounted (F06)', () => {
  const d = new AnomalyDetector(RUN);
  const s1 = sample(RUN, 1, at(1), { a: bad() });
  const s2 = sample(RUN, 2, at(2), { a: bad() });
  const s3 = sample(RUN, 3, at(3), { a: bad() });
  d.observe(s1, at(1));
  d.observe(s3, at(3));                 // gap -> count 1
  assert.equal(d.observe(s2, at(3)).kind, 'older');
  assert.equal(d.observe(s3, at(3)).kind, 'duplicate');
  assert.equal(d.count, 1);
});

test('conflicting content for an event ID or sequence is rejected', () => {
  const d = new AnomalyDetector(RUN);
  const s1 = sample(RUN, 1, at(1));
  d.observe(s1, at(1));
  assert.equal(d.observe({ ...s1, active_path: 'B' }, at(1)).kind, 'conflict');
  assert.equal(d.observe({ ...s1, event_id: 'other' }, at(1)).kind, 'conflict');
});

test('invalid current-run payload breaks the count but advances the high-water mark', () => {
  const d = new AnomalyDetector(RUN);
  feed(d, [[1, { a: bad() }], [2, { a: bad() }]]);
  const broken = sample(RUN, 3, at(3), { a: bad() });
  delete broken.paths.B;
  assert.equal(d.observe(broken, at(3)).kind, 'invalid');
  assert.equal(d.count, 0);
  assert.equal(d.highWater, 3);
  assert.equal(d.observe(sample(RUN, 4, at(4), { a: bad() }), at(4)).count, 1);
});

test('a malformed sample with an already-passed sequence is ignored (B-09)', () => {
  const d = new AnomalyDetector(RUN);
  feed(d, [[1, { a: bad() }], [2, { a: bad() }]]);
  const old = sample(RUN, 1, at(1));
  delete old.paths.B;
  assert.equal(d.observe(old, at(2)).kind, 'older');
  assert.equal(d.count, 2);
  delete old.sequence;                                     // sequence unknown: breaks the count
  assert.equal(d.observe(old, at(2)).kind, 'invalid');
  assert.equal(d.count, 0);
});

test('other runs are ignored without touching counters', () => {
  const d = new AnomalyDetector(RUN);
  feed(d, [[1, { a: bad() }]]);
  assert.equal(d.observe(sample('old-run', 2, at(2), { a: bad() }), at(2)).kind, 'other-run');
  assert.equal(d.count, 1);
});

test('expire clears the count once the last valid A is older than freshness', () => {
  const d = new AnomalyDetector(RUN);
  feed(d, [[1, { a: bad() }], [2, { a: bad() }]]);
  assert.equal(d.expire(at(2) + 3000), false);
  assert.equal(d.expire(at(2) + 3001), true);
  assert.equal(d.count, 0);
});

test('a normal A resets the count (TRANSIENT, F02)', () => {
  const d = new AnomalyDetector(RUN);
  const r = feed(d, [[1, { a: bad() }], [2, { a: healthy() }], [3, { a: bad() }], [4, { a: bad() }]]);
  assert.deepEqual(r.map((x) => x.count), [1, 0, 1, 2]);
  assert.equal(d.confirmed, false);
  assert.equal(isoMs(at(0)), '2026-01-01T00:00:00.000Z');
});

test('the count follows the active path and restarts after a switch', () => {
  const d = new AnomalyDetector(RUN);
  const B = { active: 'B' };
  const r = feed(d, [[1, { a: bad() }], [2, { a: bad() }], [3, { a: bad() }],
    [4, { ...B, a: bad() }],                                   // A still bad, but B is active now
    [5, { ...B, b: bad() }], [6, { ...B, b: bad() }], [7, { ...B, b: bad() }],
    [8, { a: healthy(), b: bad() }]]);
  assert.deepEqual(r.map((x) => x.path), ['A', 'A', 'A', 'B', 'B', 'B', 'B', 'A']);
  assert.deepEqual(r.map((x) => x.count), [1, 2, 3, 0, 1, 2, 3, 0]);
  assert.deepEqual(r.map((x) => x.detected), [false, false, true, false, false, false, true, false]);
  assert.equal(r[6].alternateHealthy, true);
});

test('abnormal samples before a switch never add to the new active path', () => {
  const d = new AnomalyDetector(RUN);
  const both = { a: bad(), b: bad() };
  const r = feed(d, [[1, both], [2, both], [3, both], [4, { ...both, active: 'B' }]]);
  assert.deepEqual(r.map((x) => x.count), [1, 2, 3, 1]);
});

test('with B active, a stale A is not a usable target and a stale B breaks the count', () => {
  const d = new AnomalyDetector(RUN);
  const staleA = sample(RUN, 1, at(1), { active: 'B', b: bad() });
  staleA.paths.A.measured_at = isoMs(at(1) - 3001);
  const r = d.observe(staleA, at(1));
  assert.deepEqual([r.count, r.alternateUsable, r.alternateHealthy], [1, false, false]);
  const staleB = d.observe(sample(RUN, 2, at(2), { active: 'B', b: bad(), bAgeMs: 3001 }), at(2));
  assert.deepEqual([staleB.activeValid, staleB.count], [false, 0]);
});

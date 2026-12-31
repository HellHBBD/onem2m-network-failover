import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { pathObservation, readDashboard, utcMillis } from './api.mjs';
import { chartSeries, isMock } from './dashboard.mjs';

const NOW = Date.parse('2026-12-10T09:00:00Z');
const run_id = 'run-129';
const date = (offset = 0) => new Date(NOW + offset).toISOString();
const measurement = (overrides = {}) => ({ latency_ms: 27, packet_loss_pct: 0, status: 'UP', measured_at: date(), ...overrides });
function sample(sequence = 1, offset = 0) {
  return { run_id, event_id: `sample-${sequence}`, sequence, timestamp: date(offset), active_path: 'A',
    paths: { A: measurement({ measured_at: date(offset) }), B: measurement({ measured_at: date(offset) }) } };
}
function status(overrides = {}) {
  return { run_id, active_path: 'A', last_command_id: null, pending_command_id: null,
    control_status: 'IDLE', state_timestamp: date(-9000), updated_at: date(), latest_telemetry: null, ...overrides };
}
const STATUS = '/api/status';
const TELEMETRY = '/api/telemetry?limit=60';
const EVENTS = '/api/events?limit=100';
const json = (data, status = 200) => new Response(JSON.stringify(data), { status });
function read(overrides = {}, options = {}) {
  const responses = { [STATUS]: status(), [TELEMETRY]: { run_id, items: [] }, [EVENTS]: { run_id, items: [] }, ...overrides };
  return readDashboard({ now: () => NOW, fetcher: (path, init) => {
    assert.ok(Object.hasOwn(responses, path));
    assert.equal(init.method, 'GET');
    assert.equal(init.mode, 'same-origin');
    assert.equal(init.cache, 'no-store');
    assert.equal(init.credentials, 'omit');
    assert.equal(init.redirect, 'error');
    assert.deepEqual(init.headers, { Accept: 'application/json' });
    const response = responses[path];
    return typeof response === 'function' ? response(init.signal) : json(response);
  }, ...options });
}

test('UTC parser rejects normalized dates, trailing data and non-UTC timestamps', () => {
  for (const value of ['2026-02-30T12:00:00Z', '2026-12-10T24:00:00Z', `${date()}\n`,
    '2026-12-10T09:00:00', '2026-12-10T09:00:00+00:00', null]) assert.ok(Number.isNaN(utcMillis(value)));
  assert.equal(utcMillis('2024-02-29T01:02:03Z'), Date.UTC(2024, 1, 29, 1, 2, 3));
  assert.ok(utcMillis('2026-12-10T09:00:00.0001Z') > NOW);
});

test('link freshness is independent and inclusive through 3000 ms', () => {
  const latest = sample();
  latest.paths.B.measured_at = date(-3001);
  latest.paths.A.measured_at = date(-3000);
  assert.equal(pathObservation(latest, run_id, 'A', NOW).kind, 'healthy');
  assert.equal(pathObservation(latest, run_id, 'A', NOW + 1).kind, 'stale');
  const backup = pathObservation(latest, run_id, 'B', NOW);
  assert.equal(backup.kind, 'stale');
  assert.equal(backup.latency, undefined);
});

test('missing, malformed, future, and wrong-run samples do not become usable', () => {
  assert.equal(pathObservation(null, run_id, 'A', NOW).kind, 'missing');
  const missing = sample();
  delete missing.paths.B;
  assert.equal(pathObservation(missing, run_id, 'B', NOW).kind, 'missing');
  assert.equal(pathObservation(sample(1, 1), run_id, 'A', NOW).kind, 'invalid');
  assert.equal(pathObservation(sample(1, 1), run_id, 'A', NOW + 2, NOW).kind, 'invalid');
  assert.equal(pathObservation(sample(), 'other-run', 'A', NOW).kind, 'invalid');
  for (const overrides of [
    { latency_ms: '27' }, { latency_ms: Infinity }, { latency_ms: -1 }, { packet_loss_pct: 101 },
    { status: 'up' }, { measured_at: date(-19) }, { measured_at: 'yesterday' },
  ]) {
    const past = sample(1, -20);
    past.paths.B = measurement({ measured_at: date(-20), ...overrides });
    assert.equal(pathObservation(past, run_id, 'B', NOW).kind, 'invalid');
    assert.equal(pathObservation(past, run_id, 'A', NOW).kind, 'healthy');
  }
});

test('contract thresholds and DOWN override low metric readings', () => {
  const latest = sample();
  for (const [overrides, kind] of [[{ latency_ms: 100 }, 'degraded'], [{ packet_loss_pct: 10 }, 'degraded'],
    [{ status: 'DOWN' }, 'down'], [{ latency_ms: 99.999, packet_loss_pct: 9.999 }, 'healthy']]) {
    latest.paths.A = measurement(overrides);
    assert.equal(pathObservation(latest, run_id, 'A', NOW).kind, kind);
  }
});

test('observed route and control outcome remain independent without telemetry', async () => {
  const observed = status({ active_path: 'B', last_command_id: 'cmd', control_status: 'UNKNOWN', pending_command_id: 'cmd' });
  const result = await read({ [STATUS]: observed });
  assert.deepEqual(result.status, observed);
  assert.deepEqual(result.telemetry.items, []);
  const unobserved = status({ active_path: null, state_timestamp: null });
  assert.deepEqual((await read({ [STATUS]: unobserved })).status, unobserved);
  // After a B -> A switch, path A names the command that was applied.
  const back = status({ last_command_id: 'cmd-2', control_status: 'SUCCESS' });
  assert.deepEqual((await read({ [STATUS]: back })).status, back);
  for (const invalid of [status({ control_status: 'SUCCESS' }), status({ active_path: 'B' }),
    status({ active_path: null, state_timestamp: null, last_command_id: 'cmd' }), status({ control_status: 'PENDING' }),
    status({ state_timestamp: date(1) }), status({ updated_at: date(1) })]) {
    assert.deepEqual(await read({ [STATUS]: invalid }), { problem: 'invalid' });
  }
});

test('503 from any endpoint invalidates the snapshot without waiting for a hanging history read', async () => {
  let interrupted = false;
  const result = await read({ [EVENTS]: () => json({ error: { code: 'NOT_READY', message: 'private detail' } }, 503),
    [TELEMETRY]: signal => new Promise(() => signal.addEventListener('abort', () => { interrupted = true; })) });
  assert.deepEqual(result, { problem: 'not-ready' });
  assert.equal(interrupted, true);
  assert.deepEqual(await read({ [STATUS]: () => json({ error: { code: 'DEPENDENCY_UNAVAILABLE' } }, 503) }),
    { problem: 'dependency' });
});

test('failed status never reuses history; one failed history read leaves valid status', async () => {
  const malformed = () => new Response('<html>');
  assert.deepEqual(await read({ [STATUS]: malformed }), { problem: 'invalid' });
  assert.deepEqual(await read({ [STATUS]: () => { throw new TypeError('Failed to fetch'); } }), { problem: 'network' });
  const partial = await read({ [EVENTS]: malformed });
  assert.equal(partial.status.run_id, run_id);
  assert.deepEqual(partial.telemetry.items, []);
  assert.deepEqual(partial.events, { problem: 'invalid' });
});

test('a reset between API reads hides the whole mixed run', async () => {
  assert.deepEqual(await read({ [STATUS]: status({ run_id: 'new-run' }) }), { problem: 'run-changed' });
});

test('timeout and refresh pause abort outstanding reads', async () => {
  const hung = () => new Promise(() => {});
  assert.deepEqual(await read({ [STATUS]: hung }, { timeout: 5 }), { problem: 'timeout' });
  const controller = new AbortController();
  const pending = read({ [STATUS]: hung }, { signal: controller.signal });
  controller.abort();
  assert.deepEqual(await pending, { problem: 'paused' });
});

test('charts keep old valid samples without bridging missing sequence or per-path measurements', async () => {
  const unusableB = sample(2, -9000);
  unusableB.paths.B.measured_at = date(-13000);
  const items = [sample(1, -10000), unusableB, sample(4, -7000), sample(5, -6000),
    { ...sample(6, -5000), run_id: 'old-run' }, sample(7, 1)];
  const result = await read({ [TELEMETRY]: { run_id, items } });
  assert.equal(result.telemetry.omitted, 2);
  const rows = result.telemetry.items;
  const segments = path => chartSeries(rows, path, 'latency').map(segment => segment.map(point => point.sequence));
  assert.deepEqual(segments('A'), [[1, 2], [4, 5]]);
  assert.deepEqual(segments('B'), [[1], [4, 5]]);
  assert.equal(rows[1].B.kind, 'stale');
});

test('history never grows past the requested window; duplicate telemetry is not graphed', async () => {
  const overLimit = await read({ [EVENTS]: { run_id, items: Array(101).fill({}) },
    [TELEMETRY]: { run_id, items: Array(61).fill({}) } });
  assert.deepEqual(overLimit.events, { problem: 'invalid' });
  assert.deepEqual(overLimit.telemetry, { problem: 'invalid' });
  const duplicate = await read({ [TELEMETRY]: { run_id, items: [sample(1), sample(1), sample(2)] } });
  assert.deepEqual(duplicate.telemetry.items.map(row => row.sequence), [2]);
});

test('events keep server ordering in reverse, with correlation and literal message intact', async () => {
  const base = { run_id, timestamp: date(-20), type: 'COMMAND', message: '<em>Switch A → B</em>', command_id: 'cmd-1' };
  const command = { ...base, event_id: 'event-1' };
  const ack = { ...base, event_id: 'event-2', type: 'ACK' };
  const wrongRun = { ...base, event_id: 'old-event', run_id: 'old-run' };
  const result = await read({ [EVENTS]: { run_id, items: [command, ack, wrongRun] } });
  assert.deepEqual(result.events, { items: [ack, command], omitted: 1 });
});

test('mock mode requires the injected meta and production HTML exposes the root asset contract', async () => {
  const doc = content => ({ querySelector(selector) {
    assert.equal(selector, 'meta[name="dashboard-mode"]');
    return content && { getAttribute(name) { assert.equal(name, 'content'); return content; } };
  } });
  assert.equal(isMock(doc(null)), false);
  assert.equal(isMock(doc('production')), false);
  assert.equal(isMock(doc('mock')), true);
  const html = await readFile(new URL('./index.html', import.meta.url), 'utf8');
  assert.ok(html.includes('<!-- dashboard-mode -->'));
  assert.ok(!html.includes('<meta name="dashboard-mode"'));
  assert.ok(html.includes('href="/dashboard.css"'));
  assert.ok(html.includes('src="/dashboard.mjs"'));
});

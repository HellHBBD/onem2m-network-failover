'use strict';
// HTTP-level behaviour: OpenAPI validation order, tokens, limits, callbacks (F16, F21, S06).
const test = require('node:test');
const assert = require('node:assert/strict');
const { createApi, parseLimit } = require('../../../controller/lib/api');
const { makeCore, publish, settle } = require('./harness');

function setup({ testMode = true } = {}) {
  const h = makeCore({ testMode });
  h.api = createApi(h.core, { testMode, testToken: 'tt', internalToken: 'it', clock: h.time.clock });
  h.call = (method, path, { body, headers = {}, query = '' } = {}) => h.api.handle({ method, path, query, headers, body });
  return h;
}
const code = (r) => r.body && r.body.error && r.body.error.code;

test('parseLimit follows the OpenAPI rules', () => {
  assert.equal(parseLimit('', 60, 600), 60);
  assert.equal(parseLimit('limit=600', 60, 600), 600);
  for (const q of ['limit=0', 'limit=601', 'limit=1.5', 'limit=abc', 'limit=1&limit=2', 'limit=-1', 'limit=']) {
    assert.throws(() => parseLimit(q, 60, 600), { code: 'INVALID_REQUEST' }, q);
  }
});

test('dashboard endpoints return 503 before ready, then data (F21)', async () => {
  const h = setup();
  assert.equal((await h.call('GET', '/api/status')).status, 503);
  assert.equal(code(await h.call('GET', '/api/events')), 'NOT_READY');
  assert.equal((await h.call('POST', '/internal/run/start', { body: {}, headers: { 'x-internal-token': 'it' } })).status, 200);
  assert.equal((await h.call('GET', '/api/status')).status, 200);
  const t = await h.call('GET', '/api/telemetry', { query: 'limit=5' });
  assert.deepEqual(t.body.items, []);
  assert.equal((await h.call('GET', '/api/telemetry', { query: 'limit=601' })).status, 400);
  assert.equal((await h.call('GET', '/api/events', { query: 'limit=201' })).status, 400);
});

test('internal lifecycle requires the internal token and an empty body', async () => {
  const h = setup();
  assert.equal(code(await h.call('POST', '/internal/run/start', { body: {} })), 'UNAUTHORIZED');
  assert.equal(code(await h.call('POST', '/internal/run/start', { body: {}, headers: { 'x-internal-token': 'tt' } })), 'UNAUTHORIZED');
  assert.equal(code(await h.call('POST', '/internal/run/start', { body: { x: 1 }, headers: { 'x-internal-token': 'it' } })), 'INVALID_REQUEST');
  assert.equal(h.core.ready, false);
  const r = await h.call('POST', '/internal/run/pause', { body: '{}', headers: { 'x-internal-token': 'it' } });
  assert.deepEqual(r, { status: 200, body: { paused: true } });
});

test('test API order: test mode, token, body, then lifecycle (F16)', async () => {
  const off = setup({ testMode: false });
  assert.equal(code(await off.call('POST', '/api/test/reset', { body: {}, headers: { 'x-test-token': 'tt' } })), 'TEST_DISABLED');
  assert.equal(code(await off.call('POST', '/api/test/reset', { body: 'garbage' })), 'TEST_DISABLED');

  const h = setup();
  assert.equal(code(await h.call('POST', '/api/test/reset', { body: {} })), 'UNAUTHORIZED');
  assert.equal(code(await h.call('POST', '/api/test/reset', { body: {}, headers: { 'x-test-token': 'it' } })), 'UNAUTHORIZED');
  assert.equal(code(await h.call('POST', '/api/test/reset', { body: { a: 1 }, headers: { 'x-test-token': 'tt' } })), 'INVALID_REQUEST');
  // Cold start: reset cannot replace the operator start.
  assert.equal(code(await h.call('POST', '/api/test/reset', { body: {}, headers: { 'x-test-token': 'tt' } })), 'NOT_READY');
  await h.core.start();
  const reset = await h.call('POST', '/api/test/reset', { body: {}, headers: { 'x-test-token': 'tt' } });
  assert.equal(reset.status, 200);
  assert.equal(reset.body.ready, true);
  const bad = await h.call('POST', '/api/test/scenario', { body: { run_id: reset.body.run_id, scenario: 'NOPE' }, headers: { 'x-test-token': 'tt' } });
  assert.equal(code(bad), 'INVALID_REQUEST');
  const mismatch = await h.call('POST', '/api/test/scenario', { body: { run_id: 'other', scenario: 'NORMAL' }, headers: { 'x-test-token': 'tt' } });
  assert.equal(code(mismatch), 'CONFLICT');
  const ok = await h.call('POST', '/api/test/scenario', { body: { run_id: reset.body.run_id, scenario: 'PERSISTENT' }, headers: { 'x-test-token': 'tt' } });
  assert.equal(ok.status, 200);
  assert.equal(ok.body.scenario, 'PERSISTENT');
});

test('notification callbacks: verification only, invalid 400, event triggers retrieval (S06)', async () => {
  const h = setup();
  await h.core.start();
  assert.equal((await h.call('POST', '/notify/telemetry', { body: { 'm2m:sgn': { vrq: true } } })).status, 200);
  assert.equal((await h.call('POST', '/notify/telemetry', { body: { hello: 1 } })).status, 400);
  assert.equal((await h.call('POST', '/notify/telemetry', { body: 'not json' })).status, 400);
  // A forged notification body is ignored: control data comes only from the CSE.
  const forged = { 'm2m:sgn': { nev: { rep: { 'm2m:cin': { ri: 'forged', con: '{"run_id":"x"}' } } } } };
  assert.equal((await h.call('POST', '/notify/telemetry', { body: forged })).status, 200);
  await settle(h.core);
  assert.equal(h.core.statusSnapshot().latest_telemetry, null);
  await publish(h, 1);
  assert.equal(h.core.statusSnapshot().latest_telemetry.sequence, 1);
});

test('rejected tokens and callbacks are audited without secrets, limited per kind (B-11, S07)', async () => {
  const h = setup();
  await h.core.start();
  for (let i = 0; i < 5; i++) {
    await h.call('POST', '/internal/run/pause', { body: {}, headers: { 'x-internal-token': 'guess-123' } });
    await h.call('POST', '/api/test/reset', { body: {}, headers: { 'x-test-token': 'guess-123' } });
    await h.call('POST', '/notify/ack', { body: { secret: 'guess-123' } });
  }
  await h.core.onTelemetryNotification('/in-cse/cin-unknown', h.time.now);
  await settle(h.core);
  const audit = h.cse.payloads('audit').filter((a) => a.action.startsWith('SECURITY_'));
  assert.deepEqual(audit.map((a) => a.action), ['SECURITY_TOKEN_REJECTED', 'SECURITY_TOKEN_REJECTED',
    'SECURITY_CALLBACK_REJECTED', 'SECURITY_CALLBACK_UNVERIFIED']);
  assert.ok(audit.every((a) => a.actor === 'unauthenticated'));
  assert.equal(h.journal.filter((j) => j.kind === 'audit' && j.container === null).length, 16);
  assert.ok(!JSON.stringify([h.cse.c, h.journal]).includes('guess-123'));
});

test('unknown routes are 404', async () => {
  const h = setup();
  assert.equal((await h.call('GET', '/nope')).status, 404);
  assert.equal((await h.call('POST', '/notify/commands', { body: {} })).status, 404);
});

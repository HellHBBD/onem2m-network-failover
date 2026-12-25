'use strict';
// CSE adapter against an HTTP mock (B-01, B-02). Not evidence of live OM2M behaviour.
const test = require('node:test');
const assert = require('node:assert/strict');
const { createOm2mCse, parseCt } = require('../../../controller/lib/om2m-cse');
const { createDeviceClient } = require('../../../controller/lib/device-client');
const { attemptRow } = require('../../../controller/lib/journal');
const { loadSettings } = require('../../../controller/lib/config');
const { startMockCse } = require('./mock-cse');

async function setup(t, options = {}) {
  const mock = await startMockCse();
  t.after(() => mock.close());
  const sent = [];
  const warnings = [];
  const cse = createOm2mCse({ baseUrl: mock.url, originator: 'Cctrl', auth: { 'X-Extra': 'v' },
    onRequest: (a, ctx) => sent.push(attemptRow(a, ctx, 'cse')), log: { warn: (m) => warnings.push(m) }, ...options });
  return { mock, cse, sent, warnings };
}

test('createCin sends one ASCII write with oneM2M headers and returns the record', async (t) => {
  const { mock, cse, sent } = await setup(t);
  const payload = { run_id: 'r', reason: '路徑 A 異常 😀' };
  const rec = await cse.createCin('alarms', payload, { class: 'audit_alarm', run_id: 'r', scope: 'trial' });
  assert.deepEqual(rec.payload, payload);
  const req = mock.requests[0];
  assert.equal(req.target, '/~/in-cse/in-name/Network_Controller/alarms');
  assert.equal(req.headers['x-m2m-origin'], 'Cctrl');
  assert.equal(req.headers['x-extra'], 'v');
  assert.equal(req.headers['content-type'], 'application/json;ty=4');
  assert.match(req.body, /^[\x20-\x7e]+$/);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].attempt_id, req.headers['x-m2m-ri']);
  assert.deepEqual([sent[0].class, sent[0].run_id, sent[0].sender, sent[0].receiver], ['audit_alarm', 'r', 'controller', 'cse']);
});

test('listCins: newest first, ties by resource ID, limit, single child, empty', async (t) => {
  const { mock, cse } = await setup(t);
  const path = 'Network_Device/state';
  assert.deepEqual(await cse.listCins('state', 10), []);
  mock.add(path, '{"n":1}', '20261225T041000');
  assert.deepEqual((await cse.listCins('state', 10)).map((r) => r.payload.n), [1]);
  mock.add(path, '{"n":2}', '20261225T041001,500');
  mock.add(path, '{"n":3}', '20261225T041001,500');
  const all = await cse.listCins('state', 10);
  assert.deepEqual(all.map((r) => r.payload.n), [2, 3, 1]);
  assert.equal(all[0].created_at, '2026-12-25T04:10:01.500Z');
  assert.equal((await cse.listCins('state', 2)).length, 2);
});

test('listCins skips malformed CINs by ID only, and rejects a truncated list', async (t) => {
  const { mock, cse, warnings } = await setup(t);
  mock.add('Network_Device/telemetry', 'private-garbage');
  mock.add('Network_Device/telemetry', '[1]');
  mock.add('Network_Device/telemetry', '{"n":1}');
  assert.equal((await cse.listCins('telemetry', 10)).length, 1);
  assert.equal(warnings.length, 2);
  assert.ok(!warnings.join().includes('garbage'));
  mock.cniOffset = -1;                                   // OM2M can under-report cni
  assert.equal((await cse.listCins('telemetry', 10)).length, 1);
  mock.cniOffset = 1;
  await assert.rejects(cse.listCins('telemetry', 10), { kind: 'UNSUPPORTED' });
});

test('getLatest distinguishes empty, missing and malformed', async (t) => {
  const { mock, cse, sent } = await setup(t);
  assert.equal(await cse.getLatest('state'), null);
  assert.equal(sent.length, 2);                          // /la and the parent are both recorded
  mock.add('Network_Device/state', '{"n":1}');
  mock.add('Network_Device/state', '{"n":2}');
  assert.equal((await cse.getLatest('state')).payload.n, 2);
  mock.add('Network_Device/state', 'x');
  await assert.rejects(cse.getLatest('state'), { kind: 'DECODE' });
  delete mock.cins['Network_Device/state'];
  await assert.rejects(cse.getLatest('state'), { kind: 'HTTP', httpStatus: 404 });
});

test('errors: denied, wrong RSC, timeout and refused connection', async (t) => {
  const { mock, cse, sent } = await setup(t, { timeoutMs: 150 });
  mock.fail = [403, 4103];
  await assert.rejects(cse.createCin('audit', {}), { kind: 'HTTP', httpStatus: 403, rsc: 4103 });
  mock.fail = [200, 5000];
  await assert.rejects(cse.listCins('state', 1), { kind: 'RSC' });
  mock.fail = null;
  mock.delayMs = 400;
  const began = Date.now();
  await assert.rejects(cse.listCins('state', 1), { kind: 'TRANSPORT' });
  assert.ok(Date.now() - began < 350);
  assert.equal(sent.length, 3);                          // a timed-out request was still sent
  const refused = createOm2mCse({ baseUrl: 'http://127.0.0.1:1/x', originator: 'C', onRequest: () => sent.push('no') });
  await assert.rejects(refused.getLatest('state'), { kind: 'TRANSPORT' });
  assert.equal(sent.length, 3);                          // a refused connection was not
});

test('device client reports no status when the Device does not answer', async () => {
  const sent = [];
  const device = createDeviceClient('http://127.0.0.1:1', 't', { onRequest: (a) => sent.push(a) });
  await assert.rejects(device.healthz({}), (e) => e.status === null);
  assert.equal(sent.length, 0);
});

test('parseCt accepts OM2M timestamps only', () => {
  assert.equal(parseCt('20261225T041000'), Date.UTC(2026, 11, 25, 4, 10));
  assert.throws(() => parseCt('2026-12-25T04:10:00Z'));
});

test('startup is refused without a Controller originator or a real CSE URL (B-01)', () => {
  const env = { INTERNAL_TOKEN: 'i' };
  assert.throws(() => loadSettings(env), /OM2M_CONTROLLER_ORIGINATOR/);
  assert.throws(() => loadSettings({ ...env, OM2M_CONTROLLER_ORIGINATOR: 'C1' }), /cse_base_url/);
});

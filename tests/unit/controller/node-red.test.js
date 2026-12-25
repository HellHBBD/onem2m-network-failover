'use strict';
// Through a real Node-RED process: body handling, error order and static hosting (B-13, F16).
// Skipped when Node-RED is not installed globally (or NODE_RED_JS does not point to red.js).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const net = require('net');
const os = require('os');
const path = require('path');
const { spawn, execSync } = require('child_process');

const ROOT = path.resolve(__dirname, '..', '..', '..');

function findNodeRed() {
  if (process.env.NODE_RED_JS) return process.env.NODE_RED_JS;
  try {
    const file = path.join(execSync('npm root -g', { encoding: 'utf8' }).trim(), 'node-red', 'red.js');
    return fs.existsSync(file) ? file : null;
  } catch (e) {
    return null;
  }
}
const freePort = () => new Promise((resolve) => {
  const s = net.createServer().listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => resolve(port)); });
});
const redJs = findNodeRed();

async function launch(t, testMode) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'nf-nodered-'));
  const port = await freePort();
  const file = path.join(dir, 'settings.json');
  fs.writeFileSync(file, JSON.stringify({ cse_base_url: 'http://127.0.0.1:1/~/in-cse/in-name',
    controller_url: `http://127.0.0.1:${port}`, device_url: 'http://127.0.0.1:1' }));
  const child = spawn(process.execPath, [redJs, '--settings', 'controller/settings.js', '--userDir', dir], { cwd: ROOT,
    env: { ...process.env, ONEM2M_SETTINGS_FILE: file, OM2M_CONTROLLER_ORIGINATOR: 'Ctest', INTERNAL_TOKEN: 'it',
      TEST_MODE: String(testMode), TEST_TOKEN: 'tt', TELEMETRY_ACQUISITION_MODE: 'notification' } });
  let output = '';
  child.stdout.on('data', (d) => { output += d; });
  child.stderr.on('data', (d) => { output += d; });
  t.after(async () => {
    const gone = new Promise((r) => { child.once('exit', r); });
    child.kill();
    await gone;
    fs.rmSync(dir, { recursive: true, force: true });
  });
  const url = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 120; i++) {
    try {
      if ((await (await fetch(`${url}/healthz`)).json()).callback_ready) return url;
    } catch (e) { /* not up yet */ }
    if (child.exitCode !== null) break;
    await new Promise((r) => { setTimeout(r, 250); });
  }
  throw new Error(`Node-RED did not start:\n${output}`);
}

async function post(url, body, headers = {}) {
  const r = await fetch(url, { method: 'POST', body, headers: { 'Content-Type': 'application/json', ...headers } });
  const text = await r.text();
  return [r.status, text ? JSON.parse(text).error.code : null];
}

test('malformed JSON gets contract errors in order, through Node-RED (B-13)', { skip: !redJs && 'Node-RED not installed' }, async (t) => {
  const url = await launch(t, true);
  for (const p of ['/api/test/reset', '/api/test/scenario']) {
    assert.deepEqual(await post(url + p, '{bad'), [401, 'UNAUTHORIZED'], p);
    assert.deepEqual(await post(url + p, '{bad', { 'X-Test-Token': 'tt' }), [400, 'INVALID_REQUEST'], p);
    assert.deepEqual(await post(url + p, '', { 'X-Test-Token': 'tt' }), [400, 'INVALID_REQUEST'], p);
  }
  assert.deepEqual(await post(`${url}/api/test/reset`, '{}', { 'X-Test-Token': 'tt' }), [503, 'NOT_READY']);
  assert.deepEqual(await post(`${url}/internal/run/start`, '{bad'), [401, 'UNAUTHORIZED']);
  assert.deepEqual(await post(`${url}/internal/run/start`, '{bad', { 'X-Internal-Token': 'it' }), [400, 'INVALID_REQUEST']);
  assert.deepEqual(await post(`${url}/internal/run/start`, '{}', { 'X-Internal-Token': 'it' }), [503, 'DEPENDENCY_UNAVAILABLE']);
  assert.deepEqual(await post(`${url}/notify/telemetry`, '{bad'), [400, null]);
  assert.deepEqual(await post(`${url}/notify/telemetry`, '{"m2m:sgn":{"m2m:vrq":true,"m2m:sud":false}}'), [200, null]);
  const page = await fetch(`${url}/`);
  assert.equal(page.status, 200);
  assert.match(page.headers.get('content-type'), /text\/html/);
  const script = await fetch(`${url}/dashboard.mjs`);
  assert.match(script.headers.get('content-type'), /javascript/);
});

test('test mode off answers 403 before looking at the token or body', { skip: !redJs && 'Node-RED not installed' }, async (t) => {
  const url = await launch(t, false);
  assert.deepEqual(await post(`${url}/api/test/reset`, '{bad'), [403, 'TEST_DISABLED']);
});

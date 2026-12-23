'use strict';
// HTTP client for the Device Agent's local interface (CONTRACT §8).
// /healthz probes time out after 1 s; other internal requests after 5 s. No redirects, no proxy.

const http = require('http');
const https = require('https');

class DeviceError extends Error {
  constructor(message, status = null, code = null) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function createDeviceClient(deviceUrl, internalToken) {
  const base = new URL(deviceUrl);
  const lib = base.protocol === 'https:' ? https : http;

  function request(method, path, body, timeoutMs) {
    return new Promise((resolve, reject) => {
      const data = body === undefined ? null : Buffer.from(JSON.stringify(body), 'utf8');
      const headers = { Accept: 'application/json' };
      if (data) {
        headers['Content-Type'] = 'application/json';
        headers['Content-Length'] = data.length;
      }
      if (method === 'POST') headers['X-Internal-Token'] = internalToken;
      const req = lib.request({ protocol: base.protocol, hostname: base.hostname, port: base.port,
        path, method, headers }, (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          clearTimeout(timer);
          let parsed = null;
          try {
            parsed = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : null;
          } catch (e) {
            reject(new DeviceError('device returned invalid JSON', res.statusCode));
            return;
          }
          if (res.statusCode === 200) resolve(parsed);
          else {
            const err = parsed && parsed.error ? parsed.error : {};
            reject(new DeviceError(err.message || `device returned ${res.statusCode}`, res.statusCode, err.code || null));
          }
        });
      });
      const timer = setTimeout(() => req.destroy(new DeviceError(`device ${path} timed out`)), timeoutMs);
      req.on('error', (e) => {
        clearTimeout(timer);
        reject(e instanceof DeviceError ? e : new DeviceError(e.message));
      });
      if (data) req.write(data);
      req.end();
    });
  }

  return {
    healthz: () => request('GET', '/healthz', undefined, 1000),
    pause: () => request('POST', '/internal/run/pause', {}, 5000),
    prepare: (runId) => request('POST', '/internal/run/prepare', { run_id: runId }, 5000),
    resume: (runId) => request('POST', '/internal/run/resume', { run_id: runId }, 5000),
    scenario: (body) => request('POST', '/internal/test/scenario', body, 5000),
  };
}

module.exports = { createDeviceClient, DeviceError };

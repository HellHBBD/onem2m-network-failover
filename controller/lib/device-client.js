'use strict';
// HTTP client for the Device Agent's local interface (CONTRACT §8).
// /healthz probes time out after 1 s; other internal requests after 5 s.

const crypto = require('crypto');
const { httpRequest } = require('./http-request');
const { asciiJson } = require('./om2m-cse');

/** status is the Device's HTTP status, or null when no valid answer arrived. */
class DeviceError extends Error {
  constructor(message, status = null, code = null) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function createDeviceClient(deviceUrl, internalToken, { onRequest = null } = {}) {
  const origin = deviceUrl.replace(/\/+$/, '');

  async function request(method, path, body, timeoutMs, ctx) {
    const headers = {};
    if (method === 'POST') Object.assign(headers, { 'Content-Type': 'application/json', 'X-Internal-Token': internalToken });
    let res;
    try {
      res = await httpRequest({ url: origin + path, method, headers, timeoutMs, body: body === null ? null : asciiJson(body),
        onSend: () => onRequest && onRequest({ attempt_id: crypto.randomUUID(), started_at_ms: Date.now(), method,
          target: path }, ctx) });
    } catch (e) {
      throw new DeviceError(`device ${path}: ${e.message || e.code}`);
    }
    let parsed;
    try {
      parsed = JSON.parse(res.body);
    } catch (e) {
      throw new DeviceError('device returned invalid JSON');
    }
    if (res.status === 200) return parsed;
    const err = (parsed && parsed.error) || {};
    throw new DeviceError(err.message || `device returned ${res.status}`, res.status, err.code || null);
  }

  return {
    healthz: (ctx) => request('GET', '/healthz', null, 1000, ctx),
    pause: (ctx) => request('POST', '/internal/run/pause', {}, 5000, ctx),
    prepare: (runId, ctx) => request('POST', '/internal/run/prepare', { run_id: runId }, 5000, ctx),
    resume: (runId, ctx) => request('POST', '/internal/run/resume', { run_id: runId }, 5000, ctx),
    scenario: (body, ctx) => request('POST', '/internal/test/scenario', body, 5000, ctx),
  };
}

module.exports = { createDeviceClient, DeviceError };

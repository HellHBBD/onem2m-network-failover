'use strict';
// Framework-neutral HTTP handlers for the Controller: Dashboard API, Test API (OpenAPI),
// internal lifecycle API (CONTRACT §8) and notification callbacks. Node-RED flows call
// handle() from one function node; tests call it directly.

const crypto = require('crypto');
const errors = require('./errors');
const { classify } = require('./notifications');
const { isScenarioRequest } = require('./validate');

function tokenOk(expected, supplied) {
  if (!expected || typeof supplied !== 'string') return false;
  const a = Buffer.from(expected, 'utf8');
  const b = Buffer.from(supplied, 'utf8');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

/** Parse ?limit= per OpenAPI: one value, integer, within [1, max]; default otherwise. */
function parseLimit(query, def, max) {
  const values = new URLSearchParams(query || '').getAll('limit');
  if (values.length === 0) return def;
  if (values.length > 1 || !/^[0-9]+$/.test(values[0])) throw errors.invalid('limit must be a single integer');
  const n = Number(values[0]);
  if (n < 1 || n > max) throw errors.invalid(`limit must be within 1..${max}`);
  return n;
}

function parseBody(body) {
  if (body === undefined || body === null || body === '') return undefined;
  if (typeof body === 'string' || Buffer.isBuffer(body)) {
    try {
      return JSON.parse(body.toString('utf8'));
    } catch (e) {
      throw errors.invalid('body must be JSON');
    }
  }
  return body;
}

const isEmptyObject = (b) => b && typeof b === 'object' && !Array.isArray(b) && Object.keys(b).length === 0;

function createApi(core, { testMode, testToken, internalToken, clock }) {
  const header = (headers, name) => {
    if (!headers) return undefined;
    const v = headers[name] !== undefined ? headers[name] : headers[name.toLowerCase()];
    return Array.isArray(v) ? v[0] : v;
  };

  const requireToken = (expected, headers, name, path) => {
    if (tokenOk(expected, header(headers, name))) return;
    core.recordRejection('SECURITY_TOKEN_REJECTED', `POST ${path}: missing or invalid ${name}`);
    throw errors.unauthorized();
  };

  async function route(req) {
    const { method, path, query, headers } = req;
    if (method === 'GET') {
      if (path === '/healthz') return { status: 200, body: core.healthz() };
      if (path === '/api/status') return { status: 200, body: core.statusSnapshot() };
      if (path === '/api/telemetry') return { status: 200, body: core.telemetryHistory(parseLimit(query, 60, 600)) };
      if (path === '/api/events') return { status: 200, body: core.eventHistory(parseLimit(query, 100, 200)) };
    }
    if (method === 'POST') {
      if (path === '/notify/telemetry' || path === '/notify/ack') {
        let body;
        try {
          body = parseBody(req.body);
        } catch (e) {
          body = undefined;
        }
        const n = classify(body);
        if (n.kind === 'invalid') {
          core.recordRejection('SECURITY_CALLBACK_REJECTED', `POST ${path}: not a oneM2M notification`);
          return { status: 400, body: null };
        }
        if (n.kind === 'event') {
          const receivedAtMs = req.receivedAtMs != null ? req.receivedAtMs : clock.nowMs();
          // Processing is serialized in the core; respond to the CSE immediately.
          if (path === '/notify/telemetry') core.onTelemetryNotification(n.ref, receivedAtMs);
          else core.onAckNotification(n.ref);
        }
        return { status: 200, body: null };
      }
      if (path === '/api/test/reset' || path === '/api/test/scenario') {
        // OpenAPI order: test mode, token, body, then lifecycle/readiness checks in the core.
        if (!testMode) throw errors.testDisabled();
        requireToken(testToken, headers, 'x-test-token', path);
        const body = parseBody(req.body);
        if (path === '/api/test/reset') {
          if (!isEmptyObject(body)) throw errors.invalid('body must be {}');
          return { status: 200, body: await core.testReset() };
        }
        if (!isScenarioRequest(body)) throw errors.invalid('body must match scenario-request');
        return { status: 200, body: await core.testScenario(body) };
      }
      if (path === '/internal/run/start' || path === '/internal/run/pause') {
        requireToken(internalToken, headers, 'x-internal-token', path);
        if (!isEmptyObject(parseBody(req.body))) throw errors.invalid('body must be {}');
        return { status: 200, body: path.endsWith('start') ? await core.start() : await core.pause() };
      }
    }
    return { status: 404, body: { error: { code: 'NOT_FOUND', message: 'unknown route' } } };
  }

  async function handle(req) {
    try {
      return await route(req);
    } catch (e) {
      if (e instanceof errors.ApiError) return { status: e.status, body: e.body() };
      return { status: 500, body: { error: { code: 'INTERNAL', message: 'internal error' } } };
    }
  }

  return { handle };
}

module.exports = { createApi, parseLimit, tokenOk };

'use strict';
// Controller CSE port over HTTP: the Node equivalent of A's om2m/client.py (python-api.md).
// Wire behaviour follows A's OM2M 1.4.1 results: X-M2M-RSC status, zone-less UTC `ct`,
// and rcn=4 to read a container with its retained children.

const crypto = require('crypto');
const { httpRequest } = require('./http-request');
const { canonical } = require('./validate');

const DEVICE_CONTAINERS = ['telemetry', 'commands', 'acknowledgements', 'state'];
const CONTROLLER_CONTAINERS = ['alarms', 'audit'];

class CseError extends Error {
  constructor(kind, message, { requestId = '', httpStatus = null, rsc = null } = {}) {
    super(`${kind}: ${message} (http=${httpStatus}, rsc=${rsc}, ri=${requestId})`);
    Object.assign(this, { kind, requestId, httpStatus, rsc });
  }
}

/** JSON with every non-ASCII character escaped: OM2M decodes bodies with the JVM's charset. */
function asciiJson(value) {
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g,
    (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`);
}

/** CSE creation time (20261225T041000[,123]) -> epoch ms. Zone-less values are UTC. */
function parseCt(value) {
  const m = /^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(?:[.,](\d{1,9}))?Z?$/.exec(typeof value === 'string' ? value : '');
  if (!m) throw new Error('unrecognised CSE timestamp');
  return Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], Number(`${m[7] || ''}000`.slice(0, 3)));
}

class MalformedContent extends Error {}

function toRecord(a) {
  if (!a || typeof a !== 'object') throw new Error('response has no contentInstance');
  for (const k of ['ri', 'rn']) if (typeof a[k] !== 'string' || !a[k]) throw new Error(`contentInstance has no usable ${k}`);
  const createdMs = parseCt(a.ct);
  let payload = null;
  try {
    payload = JSON.parse(a.con);
  } catch (e) { /* handled below */ }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new MalformedContent('contentInstance content is not a JSON object');
  }
  return { resource_id: a.ri, resource_name: a.rn, payload, created_at: new Date(createdMs).toISOString() };
}

const byCodePoint = (a, b) => Buffer.compare(Buffer.from(a, 'utf8'), Buffer.from(b, 'utf8'));

/** onRequest({attempt_id, started_at_ms, method, operation, target}, ctx) runs per request sent. */
function createOm2mCse({ baseUrl, originator, auth = null, deviceAeName = 'Network_Device',
  controllerAeName = 'Network_Controller', timeoutMs = 5000, onRequest = null, log = { warn() {} } }) {
  const base = baseUrl.replace(/\/+$/, '');
  const pathOf = (container) => {
    if (DEVICE_CONTAINERS.includes(container)) return `${deviceAeName}/${container}`;
    if (CONTROLLER_CONTAINERS.includes(container)) return `${controllerAeName}/${container}`;
    throw new Error('unknown container');
  };

  async function call(operation, method, path, deadline, ctx, { query = '', body = null } = {}) {
    const requestId = crypto.randomUUID().replace(/-/g, '');
    const headers = { ...(auth || {}), 'X-M2M-Origin': originator, 'X-M2M-RI': requestId };
    if (body !== null) headers['Content-Type'] = 'application/json;ty=4';
    let res;
    try {
      const timeLeft = deadline - performance.now();
      if (timeLeft <= 0) throw new Error('deadline exceeded');
      res = await httpRequest({ url: `${base}/${path}${query}`, method, headers, body, timeoutMs: timeLeft,
        onSend: () => onRequest && onRequest({ attempt_id: requestId, started_at_ms: Date.now(), method, operation,
          target: path }, ctx) });
    } catch (e) {
      throw new CseError('TRANSPORT', e.code || e.message, { requestId });
    }
    const rsc = /^\d+$/.test(res.headers['x-m2m-rsc'] || '') ? Number(res.headers['x-m2m-rsc']) : null;
    const info = { requestId, httpStatus: res.status, rsc };
    const echoed = res.headers['x-m2m-ri'];
    if (echoed !== undefined && echoed.trim() !== requestId) throw new CseError('RSC', 'response belongs to a different request', info);
    const [wantHttp, wantRsc] = method === 'POST' ? [201, 2001] : [200, 2000];
    if (res.status !== wantHttp) throw new CseError('HTTP', `${method} was not successful`, info);
    if (rsc !== wantRsc) throw new CseError('RSC', 'missing or unexpected oneM2M status', info);
    try {
      return { doc: JSON.parse(res.body), info };
    } catch (e) {
      throw new CseError('DECODE', 'response body is not JSON', info);
    }
  }

  // Error text never quotes CIN content.
  const decode = (info, fn) => {
    try {
      return fn();
    } catch (e) {
      throw e instanceof CseError ? e : new CseError('DECODE', e instanceof SyntaxError ? 'invalid JSON' : e.message, info);
    }
  };
  const countOf = (doc) => {
    const n = doc && doc['m2m:cnt'] ? Number(doc['m2m:cnt'].cni) : NaN;
    if (!Number.isInteger(n)) throw new Error('container does not report cni');
    return n;
  };

  return {
    async createCin(container, payload, ctx) {
      const con = asciiJson(payload);
      const { doc, info } = await call('create_cin', 'POST', pathOf(container), performance.now() + timeoutMs, ctx,
        { body: asciiJson({ 'm2m:cin': { cnf: 'application/json:0', con } }) });
      return decode(info, () => {
        const rec = toRecord({ con, ...doc['m2m:cin'] });
        if (canonical(rec.payload) !== canonical(payload)) throw new Error('CSE returned different content than was sent');
        return rec;
      });
    },

    async getLatest(container, ctx) {
      const path = pathOf(container);
      const deadline = performance.now() + timeoutMs;
      for (let attempt = 0; ; attempt++) {
        try {
          const { doc, info } = await call('get_latest', 'GET', `${path}/la`, deadline, ctx);
          return decode(info, () => toRecord(doc['m2m:cin']));
        } catch (e) {
          if (e.httpStatus !== 404) throw e;
          // OM2M answers 404 for an empty and for a missing container: ask the parent.
          const parent = await call('get_latest', 'GET', path, deadline, ctx);
          if (decode(parent.info, () => countOf(parent.doc)) === 0) return null;
          if (attempt) throw e;
        }
      }
    },

    async listCins(container, limit = 1000, ctx) {
      const { doc, info } = await call('list_cins', 'GET', pathOf(container), performance.now() + timeoutMs, ctx, { query: '?rcn=4' });
      return decode(info, () => {
        const count = countOf(doc);
        const raw = doc['m2m:cnt']['m2m:cin'];
        const items = raw === undefined ? [] : [].concat(raw);
        const seen = new Set();
        const records = new Map();
        for (const item of items) {
          try {
            const rec = toRecord(item);
            records.set(rec.resource_id, rec);
          } catch (e) {
            if (!(e instanceof MalformedContent)) throw e;
            if (!seen.has(item.ri)) log.warn(`skipped malformed CIN ${item.ri} in ${container}`);
          }
          seen.add(item.ri);
        }
        if (seen.size < count) {
          throw new CseError('UNSUPPORTED', `incomplete enumeration: ${seen.size} of ${count} instances`, info);
        }
        return [...records.values()]
          .sort((a, b) => (Date.parse(b.created_at) - Date.parse(a.created_at)) || byCodePoint(a.resource_id, b.resource_id))
          .slice(0, limit);
      });
    },
  };
}

module.exports = { createOm2mCse, CseError, asciiJson, parseCt };

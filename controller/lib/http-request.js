'use strict';
// One HTTP exchange with an overall deadline. No redirects, proxies or connection reuse.

const http = require('http');
const https = require('https');

const MAX_BODY = 64 * 1024 * 1024;

/**
 * body must be an ASCII string: Node then sends headers and body in a single write, which OM2M
 * 1.4.1 needs (it ignores a body that has not arrived when it handles the headers).
 * onSend runs once the connection is open, just before the request leaves. A refused connection
 * is therefore not reported as an HTTP attempt, matching om2m.client's on_request.
 */
function httpRequest({ url, method, headers = {}, body = null, timeoutMs, onSend }) {
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const secure = u.protocol === 'https:';
    const all = { Accept: 'application/json', Connection: 'close', ...headers };
    if (body !== null) all['Content-Length'] = Buffer.byteLength(body);
    const req = (secure ? https : http).request(u, { method, headers: all, agent: false });
    const timer = setTimeout(() => req.destroy(new Error('deadline exceeded')), Math.max(1, timeoutMs));
    const fail = (e) => {
      clearTimeout(timer);
      reject(e);
    };
    req.on('socket', (socket) => {
      socket.once(secure ? 'secureConnect' : 'connect', () => {
        try {
          if (onSend) onSend();
        } catch (e) { /* recording must never stop the request */ }
      });
    });
    req.on('error', fail);
    req.on('response', (res) => {
      const chunks = [];
      let size = 0;
      res.on('data', (c) => {
        size += c.length;
        if (size > MAX_BODY) req.destroy(new Error('response too large'));
        else chunks.push(c);
      });
      res.on('error', fail);
      res.on('end', () => {
        clearTimeout(timer);
        resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString('utf8') });
      });
    });
    req.end(body === null ? undefined : body);
  });
}

module.exports = { httpRequest };

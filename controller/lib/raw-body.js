'use strict';
// Node-RED httpNodeMiddleware: hand POST bodies to lib/api.js unparsed. Otherwise Node-RED's own
// JSON parser answers malformed bodies with a plain-text error before the test-mode and token checks.

const LIMIT = 1024 * 1024;

function rawBody(req, res, next) {
  if (req.method !== 'POST') return next();
  const chunks = [];
  let size = 0;
  req._body = true; // tells the body parsers that the body has been consumed
  req.on('data', (c) => {
    size += c.length;
    if (size <= LIMIT) chunks.push(c);
  });
  req.on('error', next);
  req.on('end', () => {
    // An oversized body becomes invalid JSON, so it is rejected in the contract's order.
    req.body = size <= LIMIT ? Buffer.concat(chunks).toString('utf8') : 'body too large';
    next();
  });
  return undefined;
}

module.exports = { rawBody };

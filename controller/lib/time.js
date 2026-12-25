'use strict';
// UTC RFC 3339 helpers (CONTRACT §3) and clocks (§7: wall time for records, monotonic for timeouts).

const RFC3339_UTC = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$/;

function isoMs(ms) {
  return new Date(ms).toISOString(); // always YYYY-MM-DDTHH:MM:SS.mmmZ
}

/** Strict UTC RFC 3339 -> epoch ms, or NaN for anything else (including impossible dates). */
function parseIso(value) {
  if (typeof value !== 'string') return NaN;
  const m = RFC3339_UTC.exec(value);
  if (!m) return NaN;
  const [, y, mo, d, h, mi, s, frac] = m;
  const ms = frac ? Number((frac.slice(1) + '000').slice(0, 3)) : 0;
  const t = Date.UTC(+y, +mo - 1, +d, +h, +mi, +s, ms);
  const back = new Date(t);
  if (back.getUTCFullYear() !== +y || back.getUTCMonth() !== +mo - 1 || back.getUTCDate() !== +d ||
      back.getUTCHours() !== +h || back.getUTCMinutes() !== +mi || back.getUTCSeconds() !== +s) {
    return NaN;
  }
  return t;
}

const systemClock = {
  nowMs: () => Date.now(),
  monoMs: () => Number(process.hrtime.bigint() / 1000000n),
};

module.exports = { isoMs, parseIso, systemClock };

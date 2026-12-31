'use strict';
// Hand-written validators mirroring docs/development/contracts/schemas (structure only).
// Cross-record and timing semantics live in detector.js and reconciler.js.

const { parseIso } = require('./time');

const isId = (v) => typeof v === 'string' && v.length >= 1 && v.length <= 128;
const isTs = (v) => !Number.isNaN(parseIso(v));
const isNum = (v) => typeof v === 'number' && Number.isFinite(v);
const exactKeys = (o, keys) => {
  if (!o || typeof o !== 'object' || Array.isArray(o)) return false;
  const k = Object.keys(o);
  return k.length === keys.length && keys.every((x) => Object.prototype.hasOwnProperty.call(o, x));
};

function canonical(value) {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canonical(value[k])}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

function pathOk(p) {
  return exactKeys(p, ['latency_ms', 'packet_loss_pct', 'status', 'measured_at']) &&
    isNum(p.latency_ms) && p.latency_ms >= 0 &&
    isNum(p.packet_loss_pct) && p.packet_loss_pct >= 0 && p.packet_loss_pct <= 100 &&
    (p.status === 'UP' || p.status === 'DOWN') && isTs(p.measured_at);
}

function isTelemetry(t) {
  return exactKeys(t, ['run_id', 'event_id', 'sequence', 'timestamp', 'active_path', 'paths']) &&
    isId(t.run_id) && isId(t.event_id) && Number.isInteger(t.sequence) && t.sequence >= 1 &&
    isTs(t.timestamp) && (t.active_path === 'A' || t.active_path === 'B') &&
    exactKeys(t.paths, ['A', 'B']) && pathOk(t.paths.A) && pathOk(t.paths.B);
}

function isState(s) {
  return exactKeys(s, ['run_id', 'active_path', 'last_command_id', 'timestamp']) &&
    isId(s.run_id) && isTs(s.timestamp) &&
    // A run starts on A without a command; afterwards either path names the last applied command.
    ((s.active_path === 'A' && s.last_command_id === null) ||
     ((s.active_path === 'A' || s.active_path === 'B') && isId(s.last_command_id)));
}

function isAck(a) {
  return exactKeys(a, ['run_id', 'command_id', 'status', 'active_path', 'message', 'timestamp']) &&
    isId(a.run_id) && isId(a.command_id) && typeof a.message === 'string' && isTs(a.timestamp) &&
    (a.status === 'SUCCESS' || a.status === 'FAILED') && (a.active_path === 'A' || a.active_path === 'B');
}

const SCENARIOS = ['NORMAL', 'TRANSIENT', 'PERSISTENT', 'BOTH_BAD', 'STALE_BACKUP', 'LINK_DOWN',
  'RECOVERY', 'ACK_DROP', 'EXECUTION_FAIL', 'ACK_NOTIFY_DROP'];
// These change only the paths they name; their response says whether anything changed.
const PATH_OPERATIONS = ['FAULT_A', 'FAULT_B', 'FAULT_ALL', 'RECOVER_A', 'RECOVER_B', 'RECOVER_ALL'];

function isScenarioRequest(b) {
  return exactKeys(b, ['run_id', 'scenario']) && isId(b.run_id) &&
    (SCENARIOS.includes(b.scenario) || PATH_OPERATIONS.includes(b.scenario));
}

function isScenarioResponse(b) {
  const operation = Boolean(b) && PATH_OPERATIONS.includes(b.scenario);
  return exactKeys(b, ['run_id', 'scenario', 'applied_at', ...(operation ? ['changed'] : [])]) && isId(b.run_id) &&
    (operation ? typeof b.changed === 'boolean' : SCENARIOS.includes(b.scenario)) && isTs(b.applied_at);
}

module.exports = {
  canonical, exactKeys, isId, isTs, isTelemetry, isState, isAck, isScenarioRequest, isScenarioResponse, SCENARIOS,
  PATH_OPERATIONS,
};

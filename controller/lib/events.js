'use strict';
// Dashboard projections (CONTRACT §5, OpenAPI /api/events and /api/telemetry).

const { parseIso } = require('./time');

const MAX_EVENTS = 1000;
const MAX_TELEMETRY = 600;

/** Audit action -> event type. Unlisted actions project as SYSTEM. */
function auditType(action) {
  if (action === 'COMMAND_SENT') return 'COMMAND';
  if (action === 'CONTROL_RESULT') return 'ACK';
  if (action.startsWith('STATE_')) return 'STATE';
  if (action.startsWith('SECURITY_')) return 'SECURITY';
  return 'SYSTEM';
}

function compareCodePoints(a, b) {
  // Unicode code point order (not UTF-16 unit order, which differs above U+FFFF).
  const x = [...a];
  const y = [...b];
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = x[i].codePointAt(0) - y[i].codePointAt(0);
    if (d) return d;
  }
  return x.length - y.length;
}

class EventLog {
  constructor() {
    this.items = [];
    this.ids = new Set();
  }

  addAlarm(alarm) {
    this._add({ run_id: alarm.run_id, event_id: alarm.alarm_id, timestamp: alarm.timestamp,
      type: 'ALARM', message: alarm.reason, command_id: null });
  }

  addAudit(audit) {
    this._add({ run_id: audit.run_id, event_id: audit.event_id, timestamp: audit.timestamp,
      type: auditType(audit.action), message: `${audit.action}: ${audit.result}`, command_id: audit.command_id });
  }

  _add(item) {
    if (this.ids.has(item.event_id)) return; // a resend never creates a second event
    this.ids.add(item.event_id);
    this.items.push(item);
    if (this.items.length > MAX_EVENTS) this.ids.delete(this.items.shift().event_id);
  }

  list(limit) {
    const sorted = [...this.items].sort((a, b) =>
      (parseIso(a.timestamp) - parseIso(b.timestamp)) || compareCodePoints(a.event_id, b.event_id));
    return sorted.slice(Math.max(0, sorted.length - limit));
  }
}

class TelemetryHistory {
  constructor() {
    this.items = []; // ascending sequence, unique
  }

  add(sample) {
    if (this.items.some((x) => x.sequence === sample.sequence || x.event_id === sample.event_id)) return;
    let i = this.items.length;
    while (i > 0 && this.items[i - 1].sequence > sample.sequence) i--;
    this.items.splice(i, 0, sample);
    if (this.items.length > MAX_TELEMETRY) this.items.shift();
  }

  latest() {
    return this.items.length ? this.items[this.items.length - 1] : null;
  }

  list(limit) {
    return this.items.slice(Math.max(0, this.items.length - limit));
  }
}

module.exports = { EventLog, TelemetryHistory, auditType, compareCodePoints };

'use strict';
// CONTRACT §9: correlate one command with ACK and State evidence under a monotonic deadline.
// Pure: the caller passes wall time (nowMs, for record windows) and monotonic time (monoMs).

const { parseIso } = require('./time');
const { canonical, isAck, isState } = require('./validate');

class CommandReconciler {
  constructor(command, { t2Mono, timeoutMs = 5000 }) {
    this.command = command;
    this.issuedMs = parseIso(command.issued_at);
    this.t2Mono = t2Mono;
    this.timeoutMs = timeoutMs;
    this.acks = new Map();      // canonical -> ack
    this.states = new Map();    // canonical -> { state, ts }
    this.status = 'PENDING';    // PENDING | SUCCESS | FAILED | UNKNOWN
    this.timedOut = false;
    this.conflicted = false;
  }

  get resolved() {
    return this.status === 'SUCCESS' || this.status === 'FAILED';
  }

  /** Returns { accepted, reason?, events } ; events drive measurements, audit and status. */
  addAck(ack, nowMs, monoMs) {
    if (!isAck(ack)) return { accepted: false, reason: 'invalid', events: [] };
    if (ack.run_id !== this.command.run_id || ack.command_id !== this.command.command_id) {
      return { accepted: false, reason: 'not this command', events: [] };
    }
    const ts = parseIso(ack.timestamp);
    if (ts < this.issuedMs || ts > nowMs) return { accepted: false, reason: 'outside [issued_at, now]', events: [] };
    const key = canonical(ack);
    if (this.acks.has(key)) return { accepted: false, reason: 'duplicate', events: [] };
    this.acks.set(key, ack);
    return { accepted: true, events: this._evaluate(monoMs) };
  }

  addStates(states, nowMs, monoMs) {
    let added = false;
    for (const s of states) {
      if (!isState(s) || s.run_id !== this.command.run_id) continue;
      const ts = parseIso(s.timestamp);
      if (ts > nowMs) continue; // future data is not evidence
      const key = canonical(s);
      if (this.states.has(key)) continue;
      this.states.set(key, { state: s, ts });
      added = true;
    }
    return added ? this._evaluate(monoMs) : [];
  }

  /** Deadline check: only elapsed > timeout turns an unresolved command into UNKNOWN. */
  tick(monoMs) {
    if (this.status === 'PENDING' && !this.timedOut && monoMs - this.t2Mono > this.timeoutMs) {
      this.timedOut = true;
      this.status = 'UNKNOWN';
      return [{ type: 'TIMEOUT' }];
    }
    return [];
  }

  _outcome() {
    const acks = [...this.acks.values()];
    if (acks.length >= 2) return { result: 'CONFLICT', reason: 'contradictory ACKs' };
    if (acks.length === 0) return null;
    const ack = acks[0];
    const ackTs = parseIso(ack.timestamp);
    const cid = this.command.command_id;
    const all = [...this.states.values()];
    const bForCmd = all.filter((x) => x.state.active_path === 'B' && x.state.last_command_id === cid);
    if (ack.status === 'SUCCESS') {
      const earliestB = bForCmd.length ? Math.min(...bForCmd.map((x) => x.ts)) : null;
      const contradicting = all.some((x) => x.state.active_path === 'A' &&
        (x.ts >= ackTs || (earliestB !== null && x.ts > earliestB)));
      if (contradicting) return { result: 'CONFLICT', reason: 'SUCCESS ACK with later A state' };
      const evidence = bForCmd.some((x) => x.ts >= this.issuedMs && x.ts <= ackTs);
      return evidence ? { result: 'SUCCESS' } : null;
    }
    if (bForCmd.length) return { result: 'CONFLICT', reason: 'FAILED ACK with B applied' };
    const evidence = all.some((x) => x.state.active_path === 'A' && x.ts >= this.issuedMs && x.ts <= ackTs);
    return evidence ? { result: 'FAILED' } : null;
  }

  _evaluate(monoMs) {
    if (this.conflicted) return [];
    const outcome = this._outcome();
    if (!outcome) return [];
    if (outcome.result === 'CONFLICT') {
      const revoked = this.resolved;
      this.conflicted = true;
      this.status = 'UNKNOWN';
      return [{ type: 'CONFLICT', reason: outcome.reason, revoked }];
    }
    if (this.resolved) return [];
    const events = [];
    const late = this.timedOut || monoMs - this.t2Mono > this.timeoutMs;
    if (late && !this.timedOut) {
      this.timedOut = true;
      events.push({ type: 'TIMEOUT' }); // record CONTROL_TIMEOUT before the late result
    }
    this.status = outcome.result;
    events.push({ type: outcome.result === 'SUCCESS' ? 'CONFIRMED' : 'FAILED', late });
    return events;
  }

  /** Latest state evidence (by timestamp) that the status snapshot can show. */
  latestState() {
    let best = null;
    for (const x of this.states.values()) if (!best || x.ts > best.ts) best = x;
    return best && best.state;
  }
}

module.exports = { CommandReconciler };

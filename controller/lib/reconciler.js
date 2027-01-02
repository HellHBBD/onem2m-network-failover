'use strict';
// CONTRACT §9: correlate one command with ACK and State evidence under a monotonic deadline.
// Works for either direction. A run may hold many commands, but only one reconciler is current:
// evidence of an earlier command never matches, because every rule compares the command ID.
// Pure: the caller passes wall time (nowMs, for record windows) and monotonic time (monoMs).

const { parseIso } = require('./time');
const { canonical, isAck, isState } = require('./validate');

class CommandReconciler {
  /** priorCommandId: last applied command when this one was issued (null at the start of a run). */
  constructor(command, { t2Mono, timeoutMs = 5000, priorCommandId = null }) {
    this.command = command;
    this.priorCommandId = priorCommandId;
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
    // SUCCESS must report the target path and FAILED the path the Device stayed on.
    const { from_path: from, target_path: target } = this.command;
    if (ack.active_path !== (ack.status === 'SUCCESS' ? target : from)) {
      return { accepted: false, reason: 'invalid', events: [] };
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
    const { command_id: cid, from_path: from, target_path: target } = this.command;
    const all = [...this.states.values()];
    const names = all.filter((x) => x.state.last_command_id === cid);
    const applied = names.filter((x) => x.state.active_path === target);
    if (ack.status === 'SUCCESS') {
      const earliest = applied.length ? Math.min(...applied.map((x) => x.ts)) : null;
      // While this command is the latest one, nothing legitimate can replace its result.
      const contradicting = all.find((x) => !applied.includes(x) &&
        (x.ts >= ackTs || (earliest !== null && x.ts > earliest)));
      if (contradicting) {
        return { result: 'CONFLICT', reason: `SUCCESS ACK with later ${contradicting.state.active_path} state` };
      }
      const evidence = applied.some((x) => x.ts >= this.issuedMs && x.ts <= ackTs);
      return evidence ? { result: 'SUCCESS' } : null;
    }
    if (names.length) return { result: 'CONFLICT', reason: `FAILED ACK with ${target} applied` };
    const evidence = all.some((x) => x.state.active_path === from &&
      x.state.last_command_id === this.priorCommandId && x.ts >= this.issuedMs && x.ts <= ackTs);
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

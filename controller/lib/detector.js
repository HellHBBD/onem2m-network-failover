'use strict';
// CONTRACT §4.1–4.2: freshness, deduplication, ordering and consecutive A-anomaly counting.
// Pure: no I/O, the caller passes the evaluation time.

const { parseIso } = require('./time');
const { canonical, isTelemetry } = require('./validate');

const DEFAULTS = { latencyMs: 100, lossPct: 10, freshnessMs: 3000, consecutive: 3 };

/** Usable = measured_at <= timestamp <= now and 0 <= now - measured_at <= freshness. */
function pathUsable(path, sampleTsMs, nowMs, freshnessMs) {
  const measured = parseIso(path && path.measured_at);
  if (Number.isNaN(measured) || Number.isNaN(sampleTsMs)) return false;
  if (!(measured <= sampleTsMs && sampleTsMs <= nowMs)) return false;
  const age = nowMs - measured;
  return age >= 0 && age <= freshnessMs;
}

function pathAbnormal(path, t) {
  return path.latency_ms >= t.latencyMs || path.packet_loss_pct >= t.lossPct || path.status === 'DOWN';
}

function pathHealthy(path, t) {
  return path.status === 'UP' && path.latency_ms < t.latencyMs && path.packet_loss_pct < t.lossPct;
}

class AnomalyDetector {
  constructor(runId, thresholds = {}) {
    this.runId = runId;
    this.t = { ...DEFAULTS, ...thresholds };
    this.count = 0;               // consecutive valid abnormal A observations
    this.highWater = 0;           // highest recognized sequence of this run
    this.lastValidAMs = null;     // measured_at of the last valid A observation
    this.byEvent = new Map();     // event_id -> canonical payload
    this.bySeq = new Map();       // sequence -> canonical payload
  }

  get confirmed() {
    return this.count >= this.t.consecutive;
  }

  /** Clear the run when the last valid A is older than freshness (no silent filling). */
  expire(nowMs) {
    if (this.count > 0 && (this.lastValidAMs === null || nowMs - this.lastValidAMs > this.t.freshnessMs)) {
      this.count = 0;
      return true;
    }
    return false;
  }

  /**
   * Observe one authoritative telemetry payload at evaluation time nowMs.
   * Returns { kind, reason?, ... } where kind is one of:
   *   'other-run'  ignored, does not touch counters
   *   'duplicate'  identical payload already seen
   *   'older'      new payload with an already-passed sequence (out of order): ignored
   *   'conflict'   same event_id or same sequence with different content: rejected, audit it
   *   'invalid'    current-run payload with bad structure: breaks the consecutive count
   *   'observed'   new sequence processed (A may still be unusable)
   */
  observe(payload, nowMs) {
    if (!payload || typeof payload !== 'object' || payload.run_id !== this.runId) {
      return { kind: 'other-run' };
    }
    const prevCount = this.count;
    if (!isTelemetry(payload)) {
      const seq = payload.sequence;
      const known = Number.isInteger(seq) && seq >= 1;
      if (known && seq <= this.highWater) return { kind: 'older' }; // already passed: ignore (§4.2)
      this.count = 0;
      if (known) this.highWater = seq;
      return { kind: 'invalid', reason: 'structure', broke: prevCount > 0 };
    }

    const canon = canonical(payload);
    const seenEvent = this.byEvent.get(payload.event_id);
    if (seenEvent !== undefined) {
      return seenEvent === canon ? { kind: 'duplicate' } : { kind: 'conflict', reason: 'event_id reused' };
    }
    if (this.bySeq.has(payload.sequence)) {
      return { kind: 'conflict', reason: 'sequence reused' };
    }
    this.byEvent.set(payload.event_id, canon);
    this.bySeq.set(payload.sequence, canon);
    if (payload.sequence <= this.highWater) return { kind: 'older' };

    const gap = payload.sequence !== this.highWater + 1;
    this.highWater = payload.sequence;
    this.expire(nowMs);
    if (gap) this.count = 0;

    const ts = parseIso(payload.timestamp);
    const { A, B } = payload.paths;
    const aValid = pathUsable(A, ts, nowMs, this.t.freshnessMs);
    const bUsable = pathUsable(B, ts, nowMs, this.t.freshnessMs);
    let aAbnormal = false;
    if (!aValid) {
      this.count = 0;
    } else {
      aAbnormal = pathAbnormal(A, this.t);
      this.count = aAbnormal ? this.count + 1 : 0;
      this.lastValidAMs = parseIso(A.measured_at);
    }
    const n = this.t.consecutive;
    return {
      kind: 'observed',
      sample: payload,
      gap,
      aValid,
      aAbnormal,
      bUsable,
      bHealthy: bUsable && pathHealthy(B, this.t),
      bAbnormal: bUsable && pathAbnormal(B, this.t),
      count: this.count,
      detected: prevCount < n && this.count >= n, // FAULT_DETECTED transition
    };
  }
}

module.exports = { AnomalyDetector, pathUsable, pathAbnormal, pathHealthy, DEFAULTS };

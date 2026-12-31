'use strict';
// CONTRACT §4.1–4.2: freshness, deduplication, ordering and consecutive anomaly counting
// for the active path. Each sample names the path the Device was using, so a switch starts a new count.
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

const otherPath = (path) => (path === 'A' ? 'B' : 'A');

class AnomalyDetector {
  constructor(runId, thresholds = {}) {
    this.runId = runId;
    this.t = { ...DEFAULTS, ...thresholds };
    this.path = 'A';              // active path of the latest sample; the count belongs to it
    this.count = 0;               // consecutive valid abnormal observations of that path
    this.highWater = 0;           // highest recognized sequence of this run
    this.lastValidMs = null;      // measured_at of its last valid observation
    this.byEvent = new Map();     // event_id -> canonical payload
    this.bySeq = new Map();       // sequence -> canonical payload
  }

  get confirmed() {
    return this.count >= this.t.consecutive;
  }

  /** Clear the run when the last valid observation is older than freshness (no silent filling). */
  expire(nowMs) {
    if (this.count > 0 && (this.lastValidMs === null || nowMs - this.lastValidMs > this.t.freshnessMs)) {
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
   *   'observed'   new sequence processed (the active path may still be unusable)
   */
  observe(payload, nowMs) {
    if (!payload || typeof payload !== 'object' || payload.run_id !== this.runId) {
      return { kind: 'other-run' };
    }
    let prevCount = this.count;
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
    if (payload.active_path !== this.path) {
      this.path = payload.active_path;
      this.count = 0;
      this.lastValidMs = null;
      prevCount = 0;
    }

    const ts = parseIso(payload.timestamp);
    const active = payload.paths[this.path];
    const alternate = payload.paths[otherPath(this.path)];
    const activeValid = pathUsable(active, ts, nowMs, this.t.freshnessMs);
    const alternateUsable = pathUsable(alternate, ts, nowMs, this.t.freshnessMs);
    let activeAbnormal = false;
    if (!activeValid) {
      this.count = 0;
    } else {
      activeAbnormal = pathAbnormal(active, this.t);
      this.count = activeAbnormal ? this.count + 1 : 0;
      this.lastValidMs = parseIso(active.measured_at);
    }
    const n = this.t.consecutive;
    return {
      kind: 'observed',
      sample: payload,
      gap,
      path: this.path,
      activeValid,
      activeAbnormal,
      alternateUsable,
      alternateHealthy: alternateUsable && pathHealthy(alternate, this.t),
      count: this.count,
      detected: prevCount < n && this.count >= n, // FAULT_DETECTED transition
    };
  }
}

module.exports = { AnomalyDetector, otherPath, pathUsable, pathAbnormal, pathHealthy, DEFAULTS };

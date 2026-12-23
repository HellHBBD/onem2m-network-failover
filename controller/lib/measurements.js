'use strict';
// Controller JSON Lines measurements (CONTRACT §7, measurement.schema.json).

const fs = require('fs');
const path = require('path');

const DEFAULT_PATH = path.resolve(__dirname, '..', '..', 'runtime', 'measurements', 'controller.jsonl');
const STAGES = new Set(['TELEMETRY_RECEIVED', 'TELEMETRY_ACQUIRED', 'FAULT_DETECTED', 'COMMAND_SENT',
  'CONTROL_CONFIRMED', 'CONTROL_TIMEOUT', 'CONTROL_FAILED']);

class MeasurementLog {
  /** filePath=null keeps records in memory only (tests). Appends and flushes per line. */
  constructor(filePath = DEFAULT_PATH) {
    this.filePath = filePath;
    this.records = [];
    if (filePath) fs.mkdirSync(path.dirname(filePath), { recursive: true });
  }

  record({ run_id, stage, timestamp_ms, outcome = 'OK', event_id = null, command_id = null }) {
    if (!STAGES.has(stage)) throw new Error(`stage ${stage} is not recorded by the controller`);
    const rec = { run_id, event_id, command_id, source: 'controller', stage,
      timestamp_ms: Math.trunc(timestamp_ms), outcome };
    this.records.push(rec);
    if (this.records.length > 10000) this.records.shift();
    if (this.filePath) fs.appendFileSync(this.filePath, `${JSON.stringify(rec)}\n`, 'utf8');
    return rec;
  }
}

module.exports = { MeasurementLog, DEFAULT_PATH };

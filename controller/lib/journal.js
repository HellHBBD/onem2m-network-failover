'use strict';
// Local JSON Lines records kept outside CINs (git-ignored runtime/).
//   measurements/attempts-controller.jsonl  every HTTP request the Controller sent (§7), in the
//                                           row format of tests/integration/analysis_evidence.py
//   measurements/runs.jsonl                 acquisition mode and test mode keyed by Run ID
//   logs/controller-audit.jsonl             audit/alarm records with their CSE outcome, rejections

const fs = require('fs');
const path = require('path');

const RUNTIME = path.resolve(__dirname, '..', '..', 'runtime');
const FILES = {
  attempt: 'measurements/attempts-controller.jsonl',
  run: 'measurements/runs.jsonl',
  audit: 'logs/controller-audit.jsonl',
};

function createJournal({ dir = RUNTIME, log = console } = {}) {
  return (kind, record) => {
    try {
      const file = path.join(dir, FILES[kind]);
      fs.mkdirSync(path.dirname(file), { recursive: true });
      fs.appendFileSync(file, `${JSON.stringify(record)}\n`, 'utf8');
    } catch (e) {
      log.error(`[controller] ${kind} record not written: ${e.message}`);
    }
  };
}

/** Row for one request actually sent. ctx = { class, run_id, scope }. */
function attemptRow(attempt, ctx, receiver) {
  const { class: cls = 'other', run_id: runId = null, scope = 'trial' } = ctx || {};
  return { attempt_id: attempt.attempt_id, run_id: runId, started_at_ms: attempt.started_at_ms, sender: 'controller',
    receiver, observation: 'sender', class: cls, scope, method: attempt.method, target: attempt.target };
}

module.exports = { createJournal, attemptRow };

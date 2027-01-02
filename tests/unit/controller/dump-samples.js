'use strict';
// Run representative Controller flows against fakes and print every produced payload as JSON,
// so tests/unit/device/test_controller_schemas.py can validate them against the contract schemas.
const { makeCore, publish, deviceExecutes, bad } = require('./harness');

async function main() {
  const out = { status: [], 'telemetry-response': [], 'events-response': [], command: [], alarm: [], audit: [],
    measurement: [], 'reset-response': [] };
  const grab = (h) => {
    out.status.push(h.core.statusSnapshot());
    out['telemetry-response'].push(h.core.telemetryHistory(600));
    out['events-response'].push(h.core.eventHistory(200));
  };
  const finish = (h) => {
    out.command.push(...h.cse.payloads('commands'));
    out.alarm.push(...h.cse.payloads('alarms'));
    out.audit.push(...h.cse.payloads('audit'));
    out.measurement.push(...h.measurements.records);
  };

  for (const variant of ['success', 'failed', 'blocked', 'timeout', 'notify-drop', 'round-trip']) {
    const h = makeCore();
    out['reset-response'].push(await h.core.start());
    grab(h);
    if (variant === 'notify-drop') await h.core.testScenario({ run_id: h.core.runId, scenario: 'ACK_NOTIFY_DROP' });
    for (let i = 1; i <= 3; i++) await publish(h, i, variant === 'blocked' ? { a: bad(), b: bad() } : { a: bad() });
    grab(h);
    if (['success', 'notify-drop', 'round-trip'].includes(variant)) await deviceExecutes(h);
    if (variant === 'failed') await deviceExecutes(h, { success: false });
    if (variant === 'timeout') await deviceExecutes(h, { ack: false });
    if (variant === 'round-trip') {
      for (let i = 4; i <= 6; i++) await publish(h, i, { active: 'B', a: bad(), b: bad() });
      grab(h);
      await publish(h, 7, { active: 'B', b: bad() });
      grab(h);
      await deviceExecutes(h);
    }
    await h.time.advance(9000, h.core);
    grab(h);
    finish(h);
  }
  process.stdout.write(JSON.stringify(out));
}

main().catch((e) => { console.error(e); process.exit(1); });

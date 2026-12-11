"""Deterministic tests; all measurements and reports are temporary fixtures."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from analysis import analyze
from analysis_report import stats
from experiment import plan


DEVICE_STAGES = {"FAULT_INJECTED", "TELEMETRY_SENT", "COMMAND_EXECUTED"}
NS = 1_000_000


class AnalysisTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.dataset, self.device, self.controller, self.evidence, self.out = (
            self.directory / name for name in ("dataset.json", "device.jsonl", "controller.jsonl", "evidence.json", "out")
        )
        self.manifest = {"experiment_id": "fixture & report", "evidence_kind": "synthetic", "trials": [],
                         "setup_failures": [{"reason": "fixture readiness failure"}]}
        self.aux = {"runs": {}, "http_attempts": []}
        self.rows = {"device": [], "controller": []}

    def trial(self, name, condition, pair="pair1", seed=123):
        index = len(self.manifest["trials"])
        start = 1_000_000 + 61_000 * index
        trial = {"trial_id": name, "pair_id": pair, "order": index + 1, "condition": condition,
                 "run_id": f"run-{name}", "admitted_at_ms": start, "window_end_ms": start + 60_000,
                 "scenario": "PERSISTENT", "seed": seed,
                 "runner_observations": {"status": "SUCCESS", "elapsed_ms": 5}}
        self.manifest["trials"].append(trial)
        self.aux["runs"][trial["run_id"]] = {
            "first_affected_event_id": "affected", "clock": {"device": True, "controller": True, "cross_process": True},
            "controller": {"complete": True, "transitions": []},
        }
        return trial

    def row(self, trial, stage, offset, event=None, command=None, outcome="OK"):
        source = "device" if stage in DEVICE_STAGES else "controller"
        row = dict(run_id=trial["run_id"], event_id=event, command_id=command, source=source,
                   stage=stage, timestamp_ms=trial["admitted_at_ms"] + offset, outcome=outcome)
        self.rows[source].append(row)
        return row

    def transition(self, trial, kind, offset, elapsed_ns):
        self.aux["runs"][trial["run_id"]]["controller"]["transitions"].append({
            "command_id": "cmd", "event_id": "trigger", "kind": kind,
            "timestamp_ms": trial["admitted_at_ms"] + offset, "elapsed_ns": elapsed_ns,
        })

    def command(self, trial, wall_elapsed=500, confirmation=True, causal=True):
        if causal and not any(row.get('run_id') == trial['run_id'] for row in self.rows['device']
                              if isinstance(row, dict)):
            self.row(trial, 'FAULT_INJECTED', 100)
            self.row(trial, 'TELEMETRY_SENT', 120, 'affected')
            self.row(trial, 'TELEMETRY_SENT', 2200, 'trigger')
            self.row(trial, 'FAULT_DETECTED', 2900, 'trigger')
        self.row(trial, "COMMAND_SENT", 3_000, "trigger", "cmd")
        if confirmation:
            self.row(trial, "CONTROL_CONFIRMED", 3_000 + wall_elapsed, "trigger", "cmd")

    def write_inputs(self):
        for path, data in ((self.dataset, self.manifest), (self.evidence, self.aux)):
            path.write_text(json.dumps(data), encoding="utf-8")
        for path, source in ((self.device, "device"), (self.controller, "controller")):
            path.write_text("".join((row if isinstance(row, str) else json.dumps(row)) + "\n"
                                    for row in self.rows[source]), encoding="utf-8")

    def result(self, include_evidence=True):
        self.write_inputs()
        analyze(self.dataset, self.device, self.controller, self.evidence if include_evidence else None, self.out,
                regenerate=self.out.exists())
        return self.read("trials.json")["trials"], self.read("aggregate.json")

    def read(self, name):
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def test_cli_writes_reproducible_synthetic_artifacts(self):
        t = self.trial("t<1>", "notification")
        self.command(t)
        self.transition(t, "confirmed", 3500, 500 * NS)
        self.write_inputs()
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("analysis.py")),
               "--dataset", str(self.dataset), "--device", str(self.device), "--controller", str(self.controller),
               "--evidence", str(self.evidence), "--out-dir", str(self.out)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=15)
        paths = {path.name: path.read_bytes() for path in self.out.iterdir()}
        self.assertEqual(set(paths), {"trials.json", "aggregate.json", "report.md", "comparison.svg",
                                      "measurements-raw.jsonl", "analysis-inputs.json", '.analysis-outputs.json'})
        (self.out / 'unrelated.txt').write_text('unrelated', encoding='utf-8')
        subprocess.run([*cmd, '--regenerate'], check=True, capture_output=True, timeout=15)
        self.assertEqual((self.out / 'unrelated.txt').read_text(encoding='utf-8'), 'unrelated')
        paths['unrelated.txt'] = b'unrelated'
        self.assertEqual(paths, {path.name: path.read_bytes() for path in self.out.iterdir()})
        self.assertIn(b"Synthetic data", paths["report.md"])
        svg = ElementTree.fromstring(paths["comparison.svg"])
        self.assertEqual(svg.find("{*}title").text, "SYNTHETIC comparison: fixture & report")
        self.assertEqual(self.read("aggregate.json")["acceptance"]["E01"]["status"], "SYNTHETIC_ONLY")

    def test_outcomes_deadline_revocation_and_incomplete_monotonic_evidence(self):
        fixtures = [self.trial(str(i), "notification") for i in range(9)]
        boundary, late, revoked, after_window, absent, timed, failed, partial, mismatched = fixtures
        for t in (boundary, late, revoked, after_window, absent, partial, mismatched):
            self.command(t, wall_elapsed=6200 if t is boundary else 500)
        self.transition(boundary, "confirmed", 9200, 5000 * NS)
        self.transition(late, "confirmed", 3500, 5000 * NS + 1)
        for t in (revoked, after_window, partial, mismatched):
            self.transition(t, "confirmed", 3500, 500 * NS)
        self.transition(revoked, "revoked", 59_999, 56_999 * NS)
        self.transition(after_window, "revoked", 60_000, 57_000 * NS)
        self.aux["runs"][partial["run_id"]]["controller"]["complete"] = False
        self.row(mismatched, "CONTROL_TIMEOUT", 8100, "different-trigger", "cmd", "TIMEOUT")
        for t in (timed, failed):
            self.command(t, confirmation=False)
            self.row(t, "CONTROL_TIMEOUT", 8001, "trigger", "cmd", "TIMEOUT")
        self.row(failed, "CONTROL_FAILED", 8500, "trigger", "cmd", "FAILED")
        records, summary = self.result()
        self.assertEqual([r["outcome"] for r in records], [
            "timely_success", "late_success", "other_unresolved", "timely_success", "other_unresolved",
            "unresolved_after_timeout", "confirmed_failure", "other_unresolved", "unresolved_after_timeout",
        ])
        self.assertTrue(records[2]["revoked"])
        self.assertEqual(records[2]["metrics"]["confirmation_ms"]["value"], 500)
        self.assertIn("missing Controller monotonic", records[4]["outcome_reason"])
        self.assertEqual(summary["conditions"]["notification"]["timeouts"], 4)
        self.assertEqual(summary["conditions"]["notification"]["timely_success_rate"], 2 / 9)

    def test_measurements_match_first_event_and_trigger_and_preserve_bad_data(self):
        p = self.trial("p", "polling")
        n = self.trial("n", "notification")
        for t in (p, n):
            self.row(t, "FAULT_INJECTED", 100)
            self.row(t, "FAULT_DETECTED", 50, "before-fault")
            self.row(t, "FAULT_DETECTED", 2900, "trigger")
            sent = self.row(t, "TELEMETRY_SENT", 120, "affected")
            self.rows['device'].append(dict(sent))  # exact duplicate, not a second first POST
            self.row(t, "TELEMETRY_SENT", 2200, "trigger")
            self.row(t, "TELEMETRY_ACQUIRED", 2700, "trigger")
            self.row(t, "TELEMETRY_RECEIVED", 160, "affected")
            self.command(t)
            self.row(t, "COMMAND_EXECUTED", 3300, "trigger", "cmd")
            self.transition(t, "confirmed", 3500, 500 * NS)
        self.row(n, "TELEMETRY_ACQUIRED", 200, "affected")
        self.row(p, "TELEMETRY_ACQUIRED", 60_000, "affected")
        self.row(p, "TELEMETRY_ACQUIRED", 300, "affected", outcome="FAILED")
        self.rows["device"].append("not JSON")
        self.rows["device"].append({**self.rows["controller"][0]})
        self.row({**n, "run_id": "old"}, "FAULT_INJECTED", 100)
        records, summary = self.result()
        pm, nm = (r["metrics"] for r in records)
        self.assertEqual((pm["acquisition_ms"]["value"], pm["acquisition_ms"]["reason"]),
                         (None, "missing first affected t_acq"))
        self.assertEqual(nm["acquisition_ms"]["value"], 80)
        self.assertEqual(nm["detection_ms"]["value"], 2800)
        self.assertEqual(nm["confirmation_ms"]["value"], 500)
        self.assertEqual(nm["fault_to_confirmation_ms"]["value"], 3400)
        self.assertEqual(nm["configuration_ms"]["value"], 300)
        self.assertEqual(nm["trigger_e2e_ms"]["value"], 1300)
        self.assertEqual(nm["notification_diagnostic_ms"]["value"], 40)
        self.assertEqual(pm["notification_diagnostic_ms"]["value"], None)
        paired = summary["paired_notification_minus_polling"]
        self.assertEqual(paired["acquisition_ms"]["n"], 0)
        self.assertEqual(paired["confirmation_ms"]["differences_by_pair"], {"pair1": 0})
        for status in ("invalid_json", "schema_invalid", "wrong_source", "unmatched_run", "outside_window"):
            self.assertEqual(summary["measurement_status"][status], 1)

    def test_no_evidence_or_invalid_clocks_do_not_invent_values(self):
        n = self.trial("n", "notification")
        self.row(n, "FAULT_INJECTED", 1, "affected")
        self.row(n, "TELEMETRY_SENT", 100, "affected")
        self.row(n, "TELEMETRY_ACQUIRED", 90, "affected")
        self.command(n)
        records, _ = self.result(include_evidence=False)
        self.assertEqual(records[0]["outcome"], "other_unresolved")
        self.assertIn("missing Device", records[0]["metrics"]["acquisition_ms"]["reason"])
        self.assertIn("clock unknown: controller", records[0]["metrics"]["confirmation_ms"]["reason"])
        self.transition(n, "confirmed", 3500, 500 * NS)
        self.aux["runs"][n["run_id"]]["clock"]["controller"] = False
        self.aux['runs'][n['run_id']]['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        records, summary = self.result()
        self.assertEqual(records[0]["outcome"], "timely_success")
        self.assertIn("negative elapsed time", records[0]["metrics"]["acquisition_ms"]["reason"])
        self.assertEqual(summary["acceptance"]["E02"]["computed_status"], "NOT_EVALUABLE")

    def test_conflicting_first_send_and_confirmation_are_not_selected(self):
        trial = self.trial('conflict', 'notification', seed=None)
        self.row(trial, 'TELEMETRY_SENT', 100, 'affected')
        self.row(trial, 'TELEMETRY_SENT', 150, 'affected')
        self.row(trial, 'TELEMETRY_ACQUIRED', 200, 'affected')
        self.command(trial)
        self.row(trial, 'CONTROL_CONFIRMED', 3400, 'trigger', 'cmd')
        self.transition(trial, 'confirmed', 3500, 500 * NS)
        records, _ = self.result()
        record = records[0]
        self.assertEqual(record['outcome'], 'other_unresolved')
        self.assertIsNone(record['metrics']['acquisition_ms']['value'])
        self.assertIsNone(record['metrics']['confirmation_ms']['value'])
        self.assertTrue(any('conflicting records' in issue for issue in record['issues']))

    def attempt(self, trial, ident, sender="device", receiver="cse", offset=3, observation="sender",
                scope="trial", request_class="telemetry_publication", unattributed=False):
        row = {"attempt_id": ident, "run_id": None if unattributed else trial["run_id"],
               "started_at_ms": trial["admitted_at_ms"] + offset, "sender": sender, "receiver": receiver,
               "observation": observation, "scope": scope, "class": request_class}
        self.aux["http_attempts"].append(row)
        return row

    def test_http_counts_retries_sender_preference_coverage_and_setup(self):
        p = self.trial("p", "polling")
        n = self.trial("n", "notification")
        zero = self.trial("zero", "notification", pair="pair2")
        for t in (p, zero):
            self.aux["runs"][t["run_id"]]["http_coverage"] = {
                actor: "sender_complete" for actor in ("runner", "device", "controller", "cse")}
        self.attempt(p, "first", offset=0)
        retry = self.attempt(p, "retry")
        self.aux["http_attempts"].append(dict(retry))
        self.attempt(p, "first", observation="receiver")
        self.attempt(p, "end", offset=60_000)
        self.attempt(p, "reset", scope="reset")
        self.attempt(p, "dash", scope="dashboard")
        self.attempt(n, "third")
        self.attempt(n, "receiver-on-sender-direction", observation="receiver")
        self.attempt(n, "receiver-only", sender="cse", receiver="controller", observation="receiver",
                     request_class="notification_delivery")
        self.attempt(n, "unknown", unattributed=True)
        records, summary = self.result()
        ph, nh, zh = [row["http"] for row in records]
        self.assertEqual(ph["count"], 2)
        self.assertEqual(zh["count"], 0)
        self.assertIsNone(nh["count"])
        self.assertEqual(nh["observed_lower_bound"], 2)
        self.assertEqual(nh["receiver_lower_bound_by_class"], {"notification_delivery": 1})
        self.assertEqual(nh["suppressed_receiver_records"], 1)
        self.assertEqual(len(nh["unattributed_attempts"]), 1)
        self.assertEqual(summary["non_trial_http_evidence"]["reset"], {"sender": 1})
        self.assertEqual(summary["paired_notification_minus_polling"]["http_count"]["n"], 0)

    def test_20_pairs_e01_e02_and_sample_statistics(self):
        for i in range(20):
            for mode in (("polling", "notification") if i % 2 == 0 else ("notification", "polling")):
                t = self.trial(f"{mode}-{i}", mode, pair=f"pair-{i}", seed=i)
                if mode == "notification" and i < 19:
                    self.command(t, wall_elapsed=1000 + 100 * i, confirmation=i != 0)
                    self.transition(t, "confirmed", 4000 + 100 * i, (1000 + 100 * i) * NS)
        self.manifest['schedule'] = [{key: t[key] for key in ('trial_id', 'pair_id', 'order', 'condition',
                                                             'scenario', 'seed')} for t in self.manifest['trials']]
        _, summary = self.result()
        self.assertEqual(summary["conditions"]["notification"]["outcomes"]["timely_success"], 19)
        self.assertEqual(summary["acceptance"]["E01"]["computed_status"], "TARGET_MET")
        self.assertEqual(summary["acceptance"]["E02"]["computed_status"], "PARTIAL")
        self.assertEqual(summary["acceptance"]["E04"]["computed_status"], "MANIFEST_CHECKS_MET")
        self.assertEqual(summary["first_condition_counts"], {"notification": 10, "polling": 10})
        e02 = summary["conditions"]["notification"]["metrics"]["timely_confirmation_ms"]
        self.assertEqual((e02["n"], e02["eligible"], e02["p95"]), (18, 19, 2800))
        self.assertEqual(stats(range(1, 21), 20)["p95"], 19)
        self.assertAlmostEqual(stats([1, 3], 3)["sample_stdev"], 2 ** 0.5)
        self.assertIsNone(stats([1], 1)["sample_stdev"])

    def test_twenty_pre_fault_confirmations_never_qualify(self):
        for i in range(20):
            trial = self.trial(str(i), 'notification', pair=str(i))
            self.row(trial, 'FAULT_INJECTED', 4000)
            self.command(trial, causal=False)
            self.transition(trial, 'confirmed', 3500, 500 * NS)
        trials, result = self.result()
        self.assertTrue(all(t['fault_attribution']['status'] == 'invalid' for t in trials))
        self.assertTrue(all(t['timestamps_ms']['t4'] and t['metrics']['confirmation_ms']['value'] is None
                            for t in trials))
        notification = result['conditions']['notification']
        self.assertEqual((notification['admitted'], notification['outcomes']['timely_success']), (20, 0))
        self.assertEqual(result['acceptance']['E01']['computed_status'], 'TARGET_NOT_MET')
        self.assertEqual(result['acceptance']['E02']['computed_status'], 'NOT_EVALUABLE')

    def test_failed_execution_conflicts_with_same_command_success(self):
        trial = self.trial('conflicting-execution', 'notification')
        self.command(trial)
        self.transition(trial, 'confirmed', 3500, 500 * NS)
        self.row(trial, 'COMMAND_EXECUTED', 3250, 'trigger', 'cmd', 'FAILED')
        (row,), _ = self.result()
        self.assertEqual(row['outcome'], 'other_unresolved')
        self.assertIn('contradictory Controller evidence', row['issues'])
        self.assertIn('Device FAILED execution contradicts Controller confirmation', row['issues'])
        self.assertIsNone(row['metrics']['timely_confirmation_ms']['value'])

    def test_missing_wrong_and_noncomparable_attribution(self):
        missing, wrong, incomparable = [self.trial(name, 'notification') for name in ('missing', 'wrong', 'clock')]
        self.command(missing, causal=False)
        self.command(wrong, causal=False)
        self.row(wrong, 'FAULT_INJECTED', 100)
        self.row(wrong, 'TELEMETRY_SENT', 2200, 'unrelated')
        self.row(wrong, 'FAULT_DETECTED', 2900, 'unrelated')
        self.row({**wrong, 'run_id': 'old-run'}, 'FAULT_DETECTED', 2900, 'trigger')
        self.aux['runs'][wrong['run_id']]['fault_attribution'] = {'command_id': 'another', 'event_id': 'trigger'}
        self.command(incomparable)
        self.aux['runs'][incomparable['run_id']]['clock']['cross_process'] = False
        for trial in (missing, wrong, incomparable):
            self.transition(trial, 'confirmed', 3500, 500 * NS)
        trials, result = self.result()
        self.assertEqual([t['fault_attribution']['status'] for t in trials], ['missing'] * 3)
        self.assertEqual(result['conditions']['notification']['admitted'], 3)
        self.assertTrue(all(t['outcome'] == 'other_unresolved' for t in trials))

    def test_causal_order_before_either_attribution_path(self):
        cases = (
            ('exact', True, False, 2900, 'timely_success'),
            ('late', True, False, 2900, 'late_success'),
            ('detection-before-send', True, False, 1000, 'other_unresolved'),
            ('explicit-detection-before-send', True, True, 1000, 'other_unresolved'),
            ('explicit-detection-after-command', False, True, 3200, 'other_unresolved'),
            ('explicit-incomparable', False, True, 1000, 'timely_success'),
            ('missing-incomparable', False, False, 1000, 'other_unresolved'),
            ('explicit-failed', True, True, 2900, 'other_unresolved'),
            ('explicit-revoked', True, True, 2900, 'other_unresolved'),
        )
        for name, comparable, explicit, detect, _ in cases:
            trial = self.trial(name, 'notification')
            late = name == 'late'
            self.command(trial, wall_elapsed=5001 if late else 5000)
            self.rows['controller'][-3]['timestamp_ms'] = trial['admitted_at_ms'] + detect
            self.transition(trial, 'confirmed', 8001 if late else 8000, 5000 * NS + late)
            evidence = self.aux['runs'][trial['run_id']]
            evidence['clock']['cross_process'] = comparable
            if name in ('explicit-incomparable', 'missing-incomparable'):
                evidence['clock']['controller'] = False
            if explicit:
                evidence['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
            if name == 'explicit-failed':
                self.row(trial, 'COMMAND_EXECUTED', 3100, 'trigger', 'cmd', 'FAILED')
            if name == 'explicit-revoked':
                self.transition(trial, 'revoked', 9000, 6000 * NS)
        rows, summary = self.result()
        self.assertEqual(summary['conditions']['notification']['admitted'], len(cases))
        for row, (name, *_, outcome) in zip(rows, cases, strict=True):
            with self.subTest(case=name):
                self.assertEqual((row['trial_id'], row['outcome']), (name, outcome))
        self.assertEqual(rows[0]['metrics']['timely_confirmation_ms']['value'], 5000)
        self.assertIsNone(rows[5]['metrics']['timely_confirmation_ms']['value'])
        self.assertTrue(rows[-1]['revoked'])

    def test_twenty_contradictory_explicit_traces_do_not_qualify(self):
        schedule = self.manifest['schedule'] = plan('causal comparison', 'mock')['schedule']
        for slot in schedule:
            trial = self.trial(slot['trial_id'], slot['condition'], pair=slot['pair_id'], seed=slot['seed'])
            trial.update(slot)
            if slot['condition'] == 'notification':
                self.command(trial)
                self.rows['controller'][-3]['timestamp_ms'] = trial['admitted_at_ms'] + 1000
                self.transition(trial, 'confirmed', 3500, 500 * NS)
                self.aux['runs'][trial['run_id']]['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        rows, summary = self.result()
        self.assertEqual([r['trial_id'] for r in rows], [s['trial_id'] for s in schedule])
        notification = summary['conditions']['notification']
        self.assertEqual((notification['admitted'], notification['outcomes']['timely_success']), (20, 0))
        self.assertEqual(summary['acceptance']['E01']['computed_status'], 'TARGET_NOT_MET')
        self.assertEqual(summary['acceptance']['E02']['computed_status'], 'NOT_EVALUABLE')
        self.assertEqual(summary['acceptance']['E04']['computed_status'], 'MANIFEST_CHECKS_MET')

    def test_admission_prefix_and_interleaved_or_duplicate_slots(self):
        schedule = plan('plan', 'mock')['schedule']
        self.manifest['schedule'] = schedule

        def set_order(slots):
            self.manifest['trials'] = [dict(slot, run_id=f'run-{n}', admitted_at_ms=n * 61000,
                                            window_end_ms=n * 61000 + 60000)
                                       for n, slot in enumerate(slots)]

        for slots, expected in ((schedule[:3], 'INCOMPLETE'), (schedule, 'MANIFEST_CHECKS_MET'),
                                (schedule[::2] + schedule[1::2], 'PROTOCOL_DEVIATION'),
                                ([schedule[0], dict(schedule[1], order=1)], 'PROTOCOL_DEVIATION')):
            with self.subTest(expected=expected):
                set_order(slots)
                trials, summary = self.result()
                self.assertEqual(len(trials), len(slots))
                self.assertEqual(summary['acceptance']['E04']['computed_status'], expected)
                self.assertEqual(bool(summary['manifest_deviations']), expected == 'PROTOCOL_DEVIATION')

    def test_output_protects_sentinel_tampered_output_and_input_alias(self):
        self.write_inputs()
        self.out.mkdir()
        report = self.out / 'report.md'
        report.write_text('unrelated sentinel', encoding='utf-8')
        for regenerate in (False, True):
            with self.assertRaises(ValueError):
                analyze(self.dataset, self.device, self.controller, self.evidence, self.out, regenerate=regenerate)
            self.assertEqual(report.read_text(encoding='utf-8'), 'unrelated sentinel')
            self.assertEqual(list(self.out.iterdir()), [report])
        report.unlink()
        analyze(self.dataset, self.device, self.controller, self.evidence, self.out)
        report.write_text('replaced by unrelated content', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'receipt'):
            self.result()
        self.assertEqual(report.read_text(encoding='utf-8'), 'replaced by unrelated content')
        collision = self.directory / 'collision'
        collision.mkdir()
        alias = collision / 'report.md'
        alias.hardlink_to(self.device)
        with self.assertRaisesRegex(ValueError, 'collision with an input'):
            analyze(self.dataset, self.device, self.controller, self.evidence, collision)
        self.assertEqual(alias.read_bytes(), self.device.read_bytes())


if __name__ == "__main__":
    unittest.main()

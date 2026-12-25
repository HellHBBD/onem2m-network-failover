"""Deterministic tests; all measurements and reports are temporary fixtures."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

from analysis import analyze
from analysis_evidence import ACTORS, http_counts, normalize
from analysis_report import stats
from experiment import plan


DEVICE_STAGES = {"FAULT_INJECTED", "TELEMETRY_SENT", "COMMAND_EXECUTED"}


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
                 "runner_observations": {"status": "SUCCESS", "elapsed_ms": 5},
                 "controller_events": {"requested_at_ms": start + 60_000, "run_id": f"run-{name}", "items": []}}
        self.manifest["trials"].append(trial)
        self.aux["runs"][trial["run_id"]] = {
            "clock": {"device": True, "controller": True, "cross_process": True}}
        return trial

    def row(self, trial, stage, offset, event=None, command=None, outcome="OK", ack=True):
        source = "device" if stage in DEVICE_STAGES else "controller"
        row = dict(run_id=trial["run_id"], event_id=event, command_id=command, source=source,
                   stage=stage, timestamp_ms=trial["admitted_at_ms"] + offset, outcome=outcome)
        self.rows[source].append(row)
        if ack and stage.startswith("CONTROL_"):
            self.ack(trial, offset, command)
        return row

    def ack(self, trial, offset, command="cmd", kind="ACK"):
        """Project one synthetic §9 transition; the contract leaves its message text open."""
        items = trial["controller_events"]["items"]
        at = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=trial["admitted_at_ms"] + offset)
        items.append({"run_id": trial["run_id"], "event_id": f"synthetic-{len(items):03}", "type": kind,
                      "timestamp": at.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                      "message": "Synthetic result transition", "command_id": command})

    def command(self, trial, wall_elapsed=500, confirmation=True, causal=True):
        if causal and not any(row.get('run_id') == trial['run_id'] for row in self.rows['device']
                              if isinstance(row, dict)):
            self.row(trial, 'FAULT_INJECTED', 100, 'affected')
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

    def test_outcomes_timeout_revocation_and_window(self):
        fixtures = [self.trial(str(i), "notification") for i in range(8)]
        timely, late, revoked, late_revoked, after_window, timed, failed, no_command = fixtures
        for t in (timely, revoked, after_window):
            self.command(t)
        for t in (late, late_revoked, timed, failed):
            self.command(t, confirmation=False)
            self.row(t, "CONTROL_TIMEOUT", 8001, "trigger", "cmd", "TIMEOUT")
        for t in (late, late_revoked):
            self.row(t, "CONTROL_CONFIRMED", 8001, "trigger", "cmd")  # Same ms as the timeout, as on real hosts.
        self.row(failed, "CONTROL_FAILED", 8500, "trigger", "cmd", "FAILED")
        self.ack(revoked, 59_999)
        self.ack(late_revoked, 9000)
        self.ack(after_window, 60_000)
        records, summary = self.result()
        self.assertEqual([r["outcome"] for r in records], [
            "timely_success", "late_success", "other_unresolved", "unresolved_after_timeout", "timely_success",
            "unresolved_after_timeout", "confirmed_failure", "other_unresolved",
        ])
        self.assertEqual([r["revoked"] for r in records], [r in (revoked, late_revoked) for r in fixtures])
        self.assertEqual(records[2]["metrics"]["confirmation_ms"]["value"], 500)
        self.assertEqual(records[7]["outcome_reason"], "no command evidence")
        self.assertEqual(summary["conditions"]["notification"]["timeouts"], 4)
        self.assertEqual(summary["conditions"]["notification"]["revoked"], 2)
        self.assertEqual(summary["conditions"]["notification"]["timely_success_rate"], 2 / 8)

    def test_timeliness_follows_timeout_records_not_wall_latency(self):
        """Synthetic §7/§9 boundary records; no hand-written decision evidence is supplied."""
        over = "over 5000 ms, without CONTROL_TIMEOUT"
        cases = (
            ("exactly-5s", 5000, None, "timely_success", "without CONTROL_TIMEOUT"),
            ("just-over-without-timeout", 5001, None, "other_unresolved", over),
            ("far-over-without-timeout", 9000, None, "other_unresolved", over),
            ("late-after-timeout", 5010, 5001, "late_success", "after CONTROL_TIMEOUT"),
            # A stepped wall clock must not turn a recorded timeout into a timely result (§7).
            ("timeout-with-short-latency", 4000, 3900, "late_success", "after CONTROL_TIMEOUT"),
            ("timeout-after-confirmation", 4000, 5001, "unresolved_after_timeout", "contradictory"),
            ("negative", -100, None, "other_unresolved", "negative t4 - t2 (-100 ms)"),
            ("negative-after-timeout", -100, -200, "unresolved_after_timeout", "negative t4 - t2 (-100 ms)"),
        )
        for name, latency, timeout, *_ in cases:
            trial = self.trial(name, "notification")
            self.command(trial, wall_elapsed=latency)
            if timeout is not None:
                self.row(trial, "CONTROL_TIMEOUT", 3000 + timeout, "trigger", "cmd", "TIMEOUT")
        records, summary = self.result()
        for record, (name, latency, timeout, outcome, reason) in zip(records, cases):
            with self.subTest(case=name):
                self.assertEqual(record["outcome"], outcome)
                self.assertIn(reason, record["outcome_reason"])
                self.assertEqual(record["timeout"], timeout is not None)
                if outcome != "unresolved_after_timeout":
                    self.assertEqual(record["metrics"]["confirmation_ms"]["value"], latency if latency >= 0 else None)
                self.assertEqual(record["metrics"]["timely_confirmation_ms"]["value"],
                                 latency if outcome == "timely_success" else None)
        notification = summary["conditions"]["notification"]
        self.assertEqual((notification["admitted"], notification["timely_success_rate"]), (len(cases), 1 / len(cases)))

    def test_uncomputable_latency_only_invalidates_the_sample(self):
        reasons = {"missing-t2": "missing t2", "conflicting-t2": "missing t2",
                   "clock-unknown": "clock unknown: controller", "clock-invalid": "clock invalid: controller"}
        cases = [(name, late) for name in reasons for late in (False, True)]
        for name, late in cases:
            trial = self.trial(f"{name}-{late}", "notification")
            self.command(trial, wall_elapsed=4000)
            if late:
                self.row(trial, "CONTROL_TIMEOUT", 6900, "trigger", "cmd", "TIMEOUT")
            evidence = self.aux["runs"][trial["run_id"]]
            if name == "missing-t2":
                self.rows["controller"] = [r for r in self.rows["controller"]
                                           if (r["run_id"], r["stage"]) != (trial["run_id"], "COMMAND_SENT")]
            elif name == "conflicting-t2":
                self.row(trial, "COMMAND_SENT", 3010, "trigger", "cmd")
            elif name == "clock-unknown":
                del evidence["clock"]["controller"]
            else:  # A known-invalid clock cannot link the fault to the command, so a trace is supplied.
                evidence["clock"]["controller"] = False
                evidence["fault_attribution"] = {"command_id": "cmd", "event_id": "trigger"}
        records, summary = self.result()
        for record, (name, late) in zip(records, cases):
            with self.subTest(case=name, late=late):
                self.assertEqual(record["outcome"], "late_success" if late else "timely_success")
                self.assertIsNone(record["metrics"]["confirmation_ms"]["value"])
                self.assertIn(f"invalid timing: {reasons[name]}", record["issues"])
        e02 = summary["conditions"]["notification"]["metrics"]["timely_confirmation_ms"]
        self.assertEqual((e02["n"], e02["eligible"]), (0, len(reasons)))
        self.assertEqual(summary["acceptance"]["E02"]["computed_status"], "NOT_EVALUABLE")

    def test_weaker_timing_evidence_cannot_hide_a_contradiction(self):
        cases = [(name, clock) for name in ("over", "negative", "conflicting-t2", "detection-after-command")
                 for clock in (None, False)]
        for name, clock in cases:
            trial = self.trial(f"{name}-{clock}", "notification")
            self.command(trial, wall_elapsed={"over": 9000, "negative": -50, "conflicting-t2": 5005}.get(name, 500))
            evidence = self.aux["runs"][trial["run_id"]]
            evidence["fault_attribution"] = {"command_id": "cmd", "event_id": "trigger"}
            evidence["clock"] = {"device": True, "cross_process": True}
            if clock is False:
                evidence["clock"]["controller"] = False
            if name == "conflicting-t2":
                self.row(trial, "COMMAND_SENT", 3010, "trigger", "cmd")  # 4995 ms: only one copy is over.
            elif name == "detection-after-command":
                self.rows["controller"][-3]["timestamp_ms"] = trial["admitted_at_ms"] + 3200
        for record, (name, clock) in zip(self.result()[0], cases):
            with self.subTest(case=name, clock=clock):
                if name == "detection-after-command":  # Order on a known-invalid clock proves nothing.
                    self.assertEqual(record["outcome"], "timely_success" if clock is False else "other_unresolved")
                else:
                    self.assertEqual(record["outcome"], "other_unresolved")
                    self.assertIn("evidence inconsistency", record["outcome_reason"])

    def test_timeliness_never_joins_other_runs_or_commands(self):
        names = ("other-run-timeout", "other-command-timeout", "other-command-sent", "other-command-event",
                 "other-run-confirmation")
        for name in names:
            trial = self.trial(name, "notification")
            self.command(trial, confirmation=name != "other-run-confirmation")
            other = {**trial, "run_id": "unrelated-run"}
            if name == "other-run-timeout":
                self.row(other, "CONTROL_TIMEOUT", 3400, "trigger", "cmd", "TIMEOUT", ack=False)
            elif name == "other-command-timeout":
                self.row(trial, "CONTROL_TIMEOUT", 3400, "trigger", "other", "TIMEOUT")
            elif name == "other-command-sent":
                self.rows["controller"][-2]["command_id"] = "other"
            elif name == "other-command-event":
                self.ack(trial, 3600, "other")
            else:
                self.row(other, "CONTROL_CONFIRMED", 3500, "trigger", "cmd", ack=False)
        records, _ = self.result()
        self.assertEqual({r["trial_id"]: r["outcome"] for r in records}, {
            "other-run-timeout": "timely_success", "other-command-timeout": "unresolved_after_timeout",
            "other-command-sent": "other_unresolved", "other-command-event": "other_unresolved",
            "other-run-confirmation": "other_unresolved"})
        self.assertFalse(records[0]["timeout"])

    def test_first_affected_event_comes_from_fault_injected(self):
        cases = (("recorded", "affected", None, 80), ("fallback", None, "affected", 80),
                 ("agreeing", "affected", "affected", 80), ("disagreeing", "affected", "trigger", None),
                 ("absent", None, None, None))
        for name, recorded, supplied, _ in cases:
            trial = self.trial(name, "notification")
            self.command(trial)
            fault = next(r for r in self.rows["device"] if (r["run_id"], r["stage"]) == (trial["run_id"], "FAULT_INJECTED"))
            fault["event_id"] = recorded
            self.row(trial, "TELEMETRY_ACQUIRED", 200, "affected")
            if supplied:
                self.aux["runs"][trial["run_id"]]["first_affected_event_id"] = supplied
        for record, (name, *_, value) in zip(self.result()[0], cases):
            with self.subTest(case=name):
                self.assertEqual(record["metrics"]["acquisition_ms"]["value"], value)
                self.assertEqual(record["first_affected_event_id"], "affected" if value else None)
                if name in ("disagreeing", "absent"):
                    self.assertIn("conflicting" if name == "disagreeing" else "missing Device",
                                  record["metrics"]["acquisition_ms"]["reason"])

    def test_revocations_come_from_projected_result_transitions(self):
        names = ("complete", "revoked", "other-event-type", "missing", "early", "truncated", "other-run",
                 "omitted", "unmeasured")
        for name in names:
            trial = self.trial(name, "notification")
            self.command(trial)
            events = trial["controller_events"]
            if name == "revoked":
                self.ack(trial, 20_000)
            elif name == "other-event-type":
                self.ack(trial, 20_000, kind="SYSTEM")
            elif name == "missing":
                del trial["controller_events"]
            elif name == "early":
                events["requested_at_ms"] -= 1
            elif name == "truncated":
                for _ in range(199):
                    self.ack(trial, 4000, None, "SYSTEM")
            elif name == "other-run":
                events["run_id"] = "unrelated-run"
            elif name == "omitted":
                events["items"].clear()
            elif name == "unmeasured":
                self.ack(trial, 3400)  # Before the result, so it cannot be its revocation.
        records, summary = self.result()
        for record in records:
            name = record["trial_id"]
            with self.subTest(case=name):
                self.assertEqual(record["outcome"], "timely_success" if name in ("complete", "other-event-type")
                                 else "other_unresolved")
                self.assertEqual(record["revoked"], name == "revoked")
                if name in ("missing", "early", "truncated", "other-run", "omitted"):
                    self.assertIn("revocation coverage incomplete", record["outcome_reason"])
        self.assertEqual(summary["conditions"]["notification"]["revoked"], 1)

    def test_hand_written_decisions_and_malformed_events_are_rejected(self):
        trial = self.trial("t", "notification")
        self.command(trial)
        run = self.aux["runs"][trial["run_id"]]
        run["controller"] = {"complete": True, "transitions": []}
        with self.assertRaisesRegex(ValueError, "Controller measurements"):
            self.result()
        del run["controller"]
        trial["controller_events"]["items"][0]["type"] = "REVOKED"
        with self.assertRaisesRegex(ValueError, "controller_events"):
            self.result()

    def test_missing_http_evidence_stays_null(self):
        self.command(self.trial("t", "notification"))
        (record,), summary = self.result()
        self.assertEqual(record["outcome"], "timely_success")
        self.assertIsNone(record["http"]["count"])
        self.assertIsNone(record["http"]["observed_lower_bound"])
        self.assertEqual(summary["conditions"]["notification"]["metrics"]["http_count"]["n"], 0)

    def test_measurements_match_first_event_and_trigger_and_preserve_bad_data(self):
        p = self.trial("p", "polling")
        n = self.trial("n", "notification")
        for t in (p, n):
            self.row(t, "FAULT_INJECTED", 100, "affected")
            self.row(t, "FAULT_DETECTED", 50, "before-fault")
            self.row(t, "FAULT_DETECTED", 2900, "trigger")
            sent = self.row(t, "TELEMETRY_SENT", 120, "affected")
            self.rows['device'].append(dict(sent))  # exact duplicate, not a second first POST
            self.row(t, "TELEMETRY_SENT", 2200, "trigger")
            self.row(t, "TELEMETRY_ACQUIRED", 2700, "trigger")
            self.row(t, "TELEMETRY_RECEIVED", 160, "affected")
            self.command(t)
            self.row(t, "COMMAND_EXECUTED", 3300, "trigger", "cmd")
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
        self.assertIn("clock unknown: device", records[0]["metrics"]["acquisition_ms"]["reason"])
        self.assertIn("missing comparable fault-to-trigger", records[0]["outcome_reason"])
        self.assertIsNone(records[0]["metrics"]["confirmation_ms"]["value"])
        self.aux["runs"][n["run_id"]]["clock"]["controller"] = False
        self.aux['runs'][n['run_id']]['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        records, summary = self.result()
        self.assertEqual(records[0]["outcome"], "timely_success")
        self.assertIn("invalid timing: clock invalid: controller", records[0]["issues"])
        self.assertIsNone(records[0]["metrics"]["timely_confirmation_ms"]["value"])
        self.assertIn("negative elapsed time", records[0]["metrics"]["acquisition_ms"]["reason"])
        self.assertEqual(summary["acceptance"]["E02"]["computed_status"], "NOT_EVALUABLE")

    def test_conflicting_first_send_and_confirmation_are_not_selected(self):
        trial = self.trial('conflict', 'notification', seed=None)
        self.row(trial, 'TELEMETRY_SENT', 100, 'affected')
        self.row(trial, 'TELEMETRY_SENT', 150, 'affected')
        self.row(trial, 'TELEMETRY_ACQUIRED', 200, 'affected')
        self.command(trial)
        self.row(trial, 'CONTROL_CONFIRMED', 3400, 'trigger', 'cmd')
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
                    self.command(t, wall_elapsed=1000 + 100 * i)
        self.manifest['schedule'] = [{key: t[key] for key in ('trial_id', 'pair_id', 'order', 'condition',
                                                             'scenario', 'seed')} for t in self.manifest['trials']]
        _, summary = self.result()
        self.assertEqual(summary["conditions"]["notification"]["outcomes"]["timely_success"], 19)
        self.assertEqual(summary["acceptance"]["E01"]["computed_status"], "TARGET_MET")
        self.assertEqual(summary["acceptance"]["E02"]["computed_status"], "TARGET_MET")
        self.assertEqual(summary["acceptance"]["E04"]["computed_status"], "MANIFEST_CHECKS_MET")
        self.assertEqual(summary["first_condition_counts"], {"notification": 10, "polling": 10})
        e02 = summary["conditions"]["notification"]["metrics"]["timely_confirmation_ms"]
        self.assertEqual((e02["n"], e02["eligible"], e02["p95"]), (19, 19, 2800))
        self.assertEqual(stats(range(1, 21), 20)["p95"], 19)
        self.assertAlmostEqual(stats([1, 3], 3)["sample_stdev"], 2 ** 0.5)
        self.assertIsNone(stats([1], 1)["sample_stdev"])

    def test_twenty_pre_fault_confirmations_never_qualify(self):
        for i in range(20):
            trial = self.trial(str(i), 'notification', pair=str(i))
            self.row(trial, 'FAULT_INJECTED', 4000)
            self.command(trial, causal=False)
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
            if late:
                self.row(trial, 'CONTROL_TIMEOUT', 8001, 'trigger', 'cmd', 'TIMEOUT')
            evidence = self.aux['runs'][trial['run_id']]
            evidence['clock']['cross_process'] = comparable
            if explicit:
                evidence['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
            if name == 'explicit-failed':
                self.row(trial, 'COMMAND_EXECUTED', 3100, 'trigger', 'cmd', 'FAILED')
            if name == 'explicit-revoked':
                self.ack(trial, 9000)
        rows, summary = self.result()
        self.assertEqual(summary['conditions']['notification']['admitted'], len(cases))
        self.assertEqual(len(rows), len(cases))
        for row, (name, *_, outcome) in zip(rows, cases):
            with self.subTest(case=name):
                self.assertEqual((row['trial_id'], row['outcome']), (name, outcome))
        self.assertEqual(rows[0]['metrics']['timely_confirmation_ms']['value'], 5000)
        self.assertEqual(rows[5]['metrics']['timely_confirmation_ms']['value'], 5000)
        self.assertTrue(rows[-1]['revoked'])

    def test_twenty_contradictory_explicit_traces_do_not_qualify(self):
        schedule = self.manifest['schedule'] = plan('causal comparison', 'mock')['schedule']
        for slot in schedule:
            trial = self.trial(slot['trial_id'], slot['condition'], pair=slot['pair_id'], seed=slot['seed'])
            trial.update(slot)
            if slot['condition'] == 'notification':
                self.command(trial)
                self.rows['controller'][-3]['timestamp_ms'] = trial['admitted_at_ms'] + 1000
                self.aux['runs'][trial['run_id']]['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        rows, summary = self.result()
        self.assertEqual([r['trial_id'] for r in rows], [s['trial_id'] for s in schedule])
        notification = summary['conditions']['notification']
        self.assertEqual((notification['admitted'], notification['outcomes']['timely_success']), (20, 0))
        self.assertEqual(summary['acceptance']['E01']['computed_status'], 'TARGET_NOT_MET')
        self.assertEqual(summary['acceptance']['E02']['computed_status'], 'NOT_EVALUABLE')
        self.assertEqual(summary['acceptance']['E04']['computed_status'], 'MANIFEST_CHECKS_MET')

    def test_trigger_acquisition_and_execution_order(self):
        for name, acquired, executed, clocks, trace in (
            ('valid', 2800, 3300, True, False), ('early', 2800, 2500, True, False),
            ('late', 2800, 4100, True, True), ('delayed-acquisition', 4100, 3300, True, True),
            ('acquisition-before-send', 2100, 3300, True, False), ('explicit', 2800, 4100, False, True),
            ('same-clock-inversion', 4100, 3300, False, True),
        ):
            trial = self.trial(name, 'notification')
            self.command(trial)
            self.row(trial, 'TELEMETRY_ACQUIRED', acquired, 'trigger')
            self.row(trial, 'COMMAND_EXECUTED', executed, 'trigger', 'cmd')
            evidence = self.aux['runs'][trial['run_id']]
            evidence['clock']['cross_process'] = clocks
            if trace:
                evidence['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        rows, summary = self.result()
        self.assertEqual(summary['conditions']['notification']['admitted'], 7)
        for row in rows:
            with self.subTest(case=row['trial_id']):
                valid = row['trial_id'] in ('valid', 'explicit')
                self.assertEqual(row['outcome'], 'timely_success' if valid else 'other_unresolved')
                self.assertEqual(row['metrics']['timely_confirmation_ms']['value'], 500 if valid else None)
                if not valid:
                    self.assertEqual(row['fault_attribution']['status'], 'invalid')

    def test_causal_conflicts_survive_measurement_normalization(self):
        cases = (
            ('two-impossible', (4100, 4200), (), (), True, False, False),
            ('two-impossible-explicit', (4100, 4200), (), (), True, True, False),
            ('mixed', (2800, 4100), (), (), True, False, False),
            ('mixed-explicit', (2800, 4100), (), (), True, True, False),
            ('issuance', (2800,), (4100,), (), True, False, False),
            ('issuance-explicit', (2800,), (4100,), (), True, True, False),
            ('exact-duplicates', (2800, 2800), (), (), True, False, True),
            ('optional-absent', (), (), (), True, False, True),
            ('valid', (2800,), (), (), True, False, True),
            ('consistent-order-conflict', (2700, 2800), (), (), True, False, True),
            ('unrelated-event', (2800,), (), (4100, 4200), True, False, True),
            ('explicit-incomparable', (2100,), (), (), False, True, True),
        )
        for name, acquired, issued, unrelated, comparable, trace, _ in cases:
            trial = self.trial(name, 'notification')
            self.command(trial)
            for offset in acquired:
                self.row(trial, 'TELEMETRY_ACQUIRED', offset, 'trigger')
            for offset in issued:
                self.row(trial, 'COMMAND_SENT', offset, 'trigger', 'cmd')
            for offset in unrelated:
                self.row(trial, 'TELEMETRY_ACQUIRED', offset, 'unrelated')
            evidence = self.aux['runs'][trial['run_id']]
            evidence['clock']['cross_process'] = comparable
            if trace:
                evidence['fault_attribution'] = {'command_id': 'cmd', 'event_id': 'trigger'}
        rows, summary = self.result()
        self.assertEqual(summary['measurement_status'], {'in_window': sum(map(len, self.rows.values()))})
        self.assertEqual(len(rows), len(cases))
        for row, (name, *_, valid) in zip(rows, cases):
            with self.subTest(case=name):
                self.assertEqual(row['outcome'], 'timely_success' if valid else 'other_unresolved')
                self.assertEqual(row['metrics']['timely_confirmation_ms']['value'], 500 if valid else None)
                if name.startswith('issuance'):  # One t2 copy is after the confirmation.
                    self.assertIn('negative t4 - t2', row['outcome_reason'])
                elif not valid:
                    self.assertEqual(row['fault_attribution']['status'], 'invalid')

    def test_e01_cannot_improve_when_causal_conflicts_are_added(self):
        schedule = self.manifest['schedule'] = plan('causal conflict boundary', 'mock')['schedule']
        notification = []
        for slot in schedule:
            trial = self.trial(slot['trial_id'], slot['condition'], pair=slot['pair_id'], seed=slot['seed'])
            trial.update(slot)
            if slot['condition'] == 'notification':
                notification.append(trial)
                self.command(trial)
        for trial in notification[:2]:
            self.row(trial, 'TELEMETRY_ACQUIRED', 4100, 'trigger')

        def check_boundary():
            rows, summary = self.result()
            self.assertEqual(summary['measurement_status'], {'in_window': sum(map(len, self.rows.values()))})
            self.assertEqual([r['trial_id'] for r in rows], [s['trial_id'] for s in schedule])
            condition = summary['conditions']['notification']
            self.assertEqual(condition['admitted'], 20)
            self.assertEqual(summary['conditions']['polling']['admitted'], 20)
            self.assertEqual(summary['acceptance']['E04']['computed_status'], 'MANIFEST_CHECKS_MET')
            self.assertEqual(summary['acceptance']['E01']['status'], 'SYNTHETIC_ONLY')
            self.assertEqual((condition['outcomes']['timely_success'], condition['outcomes']['other_unresolved'],
                              condition['metrics']['timely_confirmation_ms']['n'],
                              summary['acceptance']['E01']['computed_status']), (18, 2, 18, 'TARGET_NOT_MET'))
            affected = next(r for r in rows if r['trial_id'] == notification[0]['trial_id'])
            self.assertIsNone(affected['metrics']['timely_confirmation_ms']['value'])

        check_boundary()
        self.row(notification[0], 'TELEMETRY_ACQUIRED', 4200, 'trigger')
        check_boundary()

    def test_confirmation_timing_matches_credited_decision(self):
        for i, slot in enumerate(plan('confirmation', 'mock')['schedule']):
            trial = self.trial(slot['trial_id'], slot['condition'], pair=slot['pair_id'], seed=slot['seed'])
            trial.update(slot)
            if slot['condition'] != 'notification':
                continue
            latency = 3500 if i == 38 else 2800
            self.command(trial, wall_elapsed=latency)
            if i == 1:
                self.row(trial, 'CONTROL_CONFIRMED', 7800, 'trigger', 'cmd', ack=False)  # Conflicting copy.
        self.manifest['schedule'] = plan('confirmation', 'mock')['schedule']
        rows, summary = self.result()
        self.assertEqual(rows[1]['outcome'], 'other_unresolved')
        self.assertIsNone(rows[1]['metrics']['confirmation_ms']['value'])
        stats = summary['conditions']['notification']['metrics']['timely_confirmation_ms']
        self.assertEqual((stats['n'], stats['eligible'], stats['p95']), (19, 19, 3500))
        self.assertEqual(summary['acceptance']['E01']['computed_status'], 'TARGET_MET')
        self.assertNotEqual(summary['acceptance']['E02']['computed_status'], 'TARGET_MET')

    def test_failure_requires_uncontradicted_end_of_window_evidence(self):
        cases = (
            ('ok', 'confirmed', 'OK', True, False, 3500, 'timely_success'),
            ('failed-vs-confirmed', 'confirmed', 'FAILED', True, False, 3500, 'other_unresolved'),
            ('ok-vs-failed', 'failed', 'OK', True, False, 3500, 'other_unresolved'),
            ('ok-vs-incomplete', 'failed', 'OK', False, False, 3500, 'other_unresolved'),
            ('failed', 'failed', 'FAILED', True, False, 3500, 'confirmed_failure'),
            ('failure-without-device-log', 'failed', None, True, False, 3500, 'confirmed_failure'),
            ('late-conflict', 'failed', 'OK', True, False, 8500, 'unresolved_after_timeout'),
            ('revoked-failure', 'failed', 'FAILED', True, True, 3500, 'other_unresolved'),
            ('incomplete-failure', 'failed', 'FAILED', False, False, 3500, 'other_unresolved'),
        )
        for name, decision, execution, complete, revoked, at, _ in cases:
            trial = self.trial(name, 'notification')
            self.command(trial, confirmation=decision == 'confirmed')
            if execution:
                self.row(trial, 'COMMAND_EXECUTED', 3300, 'trigger', 'cmd', execution)
            if at > 8000:
                self.row(trial, 'CONTROL_TIMEOUT', 8001, 'trigger', 'cmd', 'TIMEOUT')
            if decision == 'failed':
                self.row(trial, 'CONTROL_FAILED', at, 'trigger', 'cmd', 'FAILED')
            if revoked:
                self.ack(trial, 59000)
            if not complete:
                del trial['controller_events']
        rows, _ = self.result()
        self.assertEqual([(r['trial_id'], r['outcome']) for r in rows], [(c[0], c[-1]) for c in cases])

    def test_acknowledged_injection_requires_measured_http_attempt(self):
        trial = self.trial('acknowledged', 'notification')
        complete = {'http_coverage': dict.fromkeys(ACTORS, 'sender_complete')}
        self.assertEqual(http_counts(dict(trial, injection_dispatch='NOT_SENT'), complete, [])['count'], 0)
        trial['injection_dispatch'] = 'ACKNOWLEDGED'
        self.assertIsNone(http_counts(trial, complete, [])['count'])
        attempt = self.attempt(trial, 'injection', sender='runner', receiver='controller', request_class='fault_injection')
        receiver = dict(attempt, observation='receiver')
        self.assertIsNone(http_counts(trial, complete, [receiver])['count'])
        self.assertEqual(http_counts(trial, complete, [receiver])['observed_lower_bound'], 1)
        _, rows = normalize({'http_attempts': [attempt, attempt, receiver]})
        self.assertEqual(http_counts(trial, complete, rows)['count'], 1)
        self.assertIsNone(http_counts(trial, complete, [attempt, dict(attempt, attempt_id='other')])['count'])
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            normalize({'http_attempts': [attempt, dict(receiver, run_id='other')]})

    def test_not_sent_reconciles_observed_injection_attempts(self):
        trial = self.trial('not-sent', 'notification')
        trial['injection_dispatch'] = 'NOT_SENT'
        self.aux['runs'][trial['run_id']]['http_coverage'] = dict.fromkeys(ACTORS, 'sender_complete')
        sender = self.attempt(trial, 'injection', sender='runner', receiver='controller', request_class='fault_injection')
        receiver = dict(sender, observation='receiver')
        for name, observations, complete, lower_bound, sender_counts, receiver_counts, conflict in (
            ('absent', [], True, 0, {}, {}, False),
            ('sender', [sender], False, 1, {'fault_injection': 1}, {}, True),
            ('receiver', [receiver], False, 1, {}, {'fault_injection': 1}, True),
            ('deduplicated', [sender, receiver, sender], False, 1, {'fault_injection': 1}, {}, True),
            ('receiver-with-other-send', [receiver, dict(sender, attempt_id='other', **{'class': 'other'})],
             False, 2, {'other': 1}, {'fault_injection': 1}, True),
            ('other-run', [dict(sender, run_id='other')], False, None, {}, {}, False),
            ('other-operation', [dict(sender, **{'class': 'other'})], True, 1, {'other': 1}, {}, False),
            ('out-of-window', [dict(sender, started_at_ms=trial['window_end_ms'])], True, 0, {}, {}, False),
        ):
            with self.subTest(case=name):
                self.aux['http_attempts'] = observations
                rows, _ = self.result()
                result = rows[0]['http']
                self.assertEqual((result['complete'], result['count'], result['observed_lower_bound'],
                                  result['sender_by_class'], result['receiver_lower_bound_by_class']),
                                 (complete, lower_bound if complete else None, lower_bound,
                                  sender_counts, receiver_counts))
                self.assertEqual(result['not_sent_dispatch_conflict'], conflict)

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

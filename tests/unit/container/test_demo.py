"""Classroom demo CLI: argument handling, waiting rules and evidence matching (demo v3)."""
from contextlib import redirect_stderr, redirect_stdout
import io
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

from device_agent.clock import iso_ms

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "container"))
import demo  # noqa: E402

T0 = 1_767_225_600_000
GOOD = {"latency_ms": 20, "packet_loss_pct": 0, "status": "UP"}
BAD = {"latency_ms": 200, "packet_loss_pct": 20, "status": "UP"}


def status(control="IDLE", active="A", bad="", at=T0, last=None, run="run-1"):
    paths = {n: {**(BAD if n in bad else GOOD), "measured_at": iso_ms(at)} for n in "AB"}
    return {"run_id": run, "active_path": active, "control_status": control, "last_command_id": last,
            "latest_telemetry": {"timestamp": iso_ms(at), "paths": paths}}


def record(name, **payload):
    return {"resource_name": name, "resource_id": name, "payload": {"run_id": "run-1", **payload}}


def command(cid, source, target, at):
    return record(f"cin-{cid}", command_id=cid, from_path=source, target_path=target, issued_at=iso_ms(T0 + at))


def ack(cid, result, path, at, message=""):
    return record(f"ack-{cid}", command_id=cid, status=result, active_path=path, message=message,
                  timestamp=iso_ms(T0 + at))


def state(path, cid, at):
    return record(f"state-{path}-{at}", active_path=path, last_command_id=cid, timestamp=iso_ms(T0 + at))


def run(*arguments):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = demo.main(list(arguments))
    return code, out.getvalue(), err.getvalue()


class ArgumentTests(unittest.TestCase):
    def test_missing_or_invalid_arguments_print_usage_and_send_nothing(self):
        with patch.object(demo, "request", side_effect=AssertionError("request sent")):
            for arguments in ((), ("fault",), ("recover",), ("fault", "C"), ("fault", "A", "B"),
                              ("recover", ""), ("reset", "now"), ("nonsense",)):
                with self.subTest(arguments=arguments):
                    code, out, err = run(*arguments)
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("Usage:", err)

    def test_paths_are_case_insensitive_and_only_the_test_api_is_used(self):
        for word, scenario in (("a", "FAULT_A"), ("B", "FAULT_B"), ("All", "FAULT_ALL")):
            sent = []

            def request(method, path, body=None, token=""):
                sent.append((method, path, body, token))
                return 200, {"changed": True, "applied_at": iso_ms(T0)}
            with self.subTest(word=word), patch.object(demo, "request", request), \
                    patch.object(demo, "wait_status", return_value=status()), \
                    patch.object(demo, "test_token", return_value="secret-token"):
                code, out, err = run("fault", word)
            self.assertEqual(code, 0)
            self.assertEqual(sent, [("POST", "/api/test/scenario",
                                     {"run_id": "run-1", "scenario": scenario}, "secret-token")])
            self.assertNotIn("secret-token", out + err)

    def test_exit_codes(self):
        cases = ((None, 1), (status("UNKNOWN"), 3), (status("FAILED"), 3), (status("SUCCESS", "B", last="c"), 0))
        for result, expected in cases:
            with self.subTest(result=result), patch.object(demo, "wait_status", return_value=result), \
                    patch.object(demo, "test_token", return_value="t"), \
                    patch.object(demo, "request", return_value=(200, {"changed": False, "applied_at": iso_ms(T0)})):
                self.assertEqual(run("recover", "ALL")[0], expected)
        with patch.object(demo, "wait_status", return_value=status()), \
                patch.object(demo, "test_token", return_value="t"), \
                patch.object(demo, "request", return_value=(409, {"error": {"message": "busy"}})):
            code, _, err = run("fault", "A")
        self.assertEqual(code, 1)
        self.assertIn("busy", err)


class SettledTests(unittest.TestCase):
    def test_waits_for_the_outcome_that_the_path_qualities_call_for(self):
        now = T0 + 1500
        for expected, value in (
                (False, status(at=T0)),                                  # sample older than the change
                (True, status(at=now)), (True, status("SUCCESS", "B", at=now)),
                (True, status("SUCCESS", "B", "A", at=now)),             # alternate bad: nothing to do
                (False, status(bad="A", at=now)), (False, status("SUCCESS", "B", "B", at=now)),
                (False, status("PENDING", bad="A", at=now)), (False, status("PENDING", "B", "A", at=now)),
                (False, status(bad="AB", at=now)), (True, status("BLOCKED", bad="AB", at=now)),
                (False, status("BLOCKED", bad="A", at=now)), (False, status("BLOCKED", at=now)),
                (True, status("FAILED", bad="A", at=now)), (True, status("UNKNOWN", bad="A", at=now))):
            with self.subTest(value=value):
                self.assertEqual(demo.settled(value, T0 + 500, now), expected)


class EvidenceTests(unittest.TestCase):
    FIRST, SECOND = command("c1", "A", "B", 1000), command("c2", "B", "A", 9000)
    ACKS = [ack("c2", "SUCCESS", "A", 9200), ack("c1", "SUCCESS", "B", 1200)]      # newest first
    STATES = [state("A", "c2", 9100), state("B", "c1", 1100), state("A", None, 0)]

    def test_each_command_matches_its_own_evidence(self):
        for cmd, path in ((self.FIRST, "B"), (self.SECOND, "A")):
            result, found, applied = demo.judge(cmd, self.ACKS, self.STATES)
            cid = cmd["payload"]["command_id"]
            self.assertEqual((result, found["payload"]["command_id"]), ("SUCCESS", cid))
            self.assertEqual((applied["payload"]["active_path"], applied["payload"]["last_command_id"]), (path, cid))

    def test_evidence_of_the_first_command_never_verifies_the_second(self):
        self.assertEqual(demo.judge(self.SECOND, self.ACKS[1:], self.STATES), ("UNKNOWN", None, None))
        self.assertEqual(demo.judge(self.SECOND, self.ACKS, self.STATES[1:])[0], "UNKNOWN")

    def test_other_runs_conflicts_and_failures(self):
        other = {**self.ACKS[0], "payload": {**self.ACKS[0]["payload"], "run_id": "old"}}
        self.assertEqual(demo.judge(self.SECOND, [other], self.STATES)[0], "UNKNOWN")
        twice = [ack("c2", "FAILED", "B", 9300), *self.ACKS]
        self.assertEqual(demo.judge(self.SECOND, twice, self.STATES)[0], "CONFLICT")
        self.assertEqual(demo.judge(self.SECOND, [self.ACKS[0], *self.ACKS], self.STATES)[0], "SUCCESS")  # resend
        failed = demo.judge(self.SECOND, [ack("c2", "FAILED", "B", 9200)], [state("B", "c1", 9100), *self.STATES[1:]])
        self.assertEqual((failed[0], failed[2]["payload"]["active_path"]), ("FAILED", "B"))

    def report(self, commands, current):
        class CSE:
            def list_cins(_, container):
                return {"commands": commands, "acknowledgements": self.ACKS, "state": self.STATES}[container]
        platform = type("P", (), {"client": lambda _, role: CSE()})
        with patch.object(demo, "wait_status", return_value=current), patch.object(demo, "platform", platform):
            return run("evidence")

    def test_report_uses_the_latest_command_in_either_direction(self):
        for commands, current, direction in (
                ([self.FIRST], status("SUCCESS", "B", last="c1"), "A -> B"),
                ([self.SECOND, self.FIRST], status("SUCCESS", "A", last="c2"), "B -> A")):
            code, out, _ = self.report(commands, current)
            self.assertEqual(code, 0, out)
            self.assertIn(f"Direction  : {direction}", out)
            self.assertIn("Evidence: CONSISTENT", out)
            self.assertIn(f"Commands in this run: {len(commands)}", out)

    def test_report_without_command_or_with_a_disagreeing_controller_is_not_verified(self):
        code, out, _ = self.report([], status("BLOCKED", bad="AB"))
        self.assertEqual(code, 3)
        self.assertIn("No switch command", out)
        for current in (status("SUCCESS", "B", last="c1"), status("UNKNOWN", "A", last="c2")):
            code, out, _ = self.report([self.SECOND, self.FIRST], current)
            self.assertEqual(code, 3)
            self.assertIn("Evidence: NOT CONFIRMED", out)


if __name__ == "__main__":
    unittest.main()

"""Mock component checks over real loopback HTTP with a manually stepped clock."""

from contextlib import contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from mock_api import MockAPI, MockServer, contract


STATUS = "/api/status"
TELEMETRY = "/api/telemetry"
EVENTS = "/api/events"
RESET = "/api/test/reset"
SCENARIO = "/api/test/scenario"
TOKEN = "mock-component-test"


class MockAPITest(unittest.TestCase):
    @contextmanager
    def running(self, preset="normal", *, test_mode=True, dashboard=None):
        self.now = 0
        api = MockAPI(test_mode=test_mode, token=TOKEN, preset=preset, clock=lambda: self.now)
        kwargs = {} if dashboard is None else {"dashboard": dashboard}
        with MockServer(0, api, **kwargs) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            self.port = server.server_port
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            worker.start()
            try:
                yield api
            finally:
                server.shutdown()
                worker.join()

    def request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            reply = conn.getresponse()
            return reply.status, reply.headers, reply.read()
        finally:
            conn.close()

    def api(self, path, *, method="GET", body=None, headers=None, status=200, code=None):
        actual, response_headers, raw = self.request(method, path, body, headers)
        self.assertEqual(actual, status, raw)
        self.assertEqual(response_headers.get("X-Dashboard-Mock"), "true")
        self.assertEqual(response_headers.get_content_type(), "application/json")
        self.assertNotIn("Access-Control-Allow-Origin", response_headers)
        value = json.loads(raw)
        self.assertNotIn(TOKEN, raw.decode())
        route = path.partition("?")[0]
        if status in (404, 405):
            contract().validate("error", value)
        else:
            contract().validate_response(route, method.lower(), status, value)
        if code:
            self.assertEqual(value["error"]["code"], code)
        return value

    def post(self, path, payload, *, status=200, code=None, token=TOKEN,
             mime="application/json"):
        headers = {"Content-Type": mime}
        if token is not None:
            headers["X-Test-Token"] = token
        body = json.dumps(payload) if not isinstance(payload, bytes) else payload
        return self.api(path, method="POST", body=body, headers=headers, status=status, code=code)

    def inject(self, scenario):
        before = self.api(STATUS)
        body = {"run_id": before["run_id"], "scenario": scenario}
        reply = self.post(SCENARIO, body)
        self.assertEqual(reply, {**body, "applied_at": reply["applied_at"]})
        self.assertEqual(self.api(STATUS), before, "injection is not an observation or a switch")
        return before["run_id"]

    def test_normal_and_transient(self):
        with self.running():
            self.inject("NORMAL")
            self.now = 1000
            self.assertLess(self.api(STATUS)["latest_telemetry"]["paths"]["A"]["latency_ms"], 100)
            self.inject("TRANSIENT")
            self.now = 5000  # No polls between injection and the end of the transient.
            self.assertEqual(self.api(STATUS)["control_status"], "IDLE")
            samples = self.api(TELEMETRY)["items"]
            self.assertEqual([s["sequence"] for s in samples], [1, 2, 3, 4, 5])
            self.assertEqual([s["sequence"] for s in samples if s["paths"]["A"]["latency_ms"] >= 100], [2])
            self.assertEqual(self.api(EVENTS)["items"], [])

    def test_persistent_link_down_and_execution_fail(self):
        for scenario, observed, terminal in [("PERSISTENT", "B", "SUCCESS"),
                                              ("LINK_DOWN", "B", "SUCCESS"),
                                              ("EXECUTION_FAIL", "A", "FAILED")]:
            with self.subTest(scenario=scenario), self.running():
                self.inject(scenario)
                self.now = 2000
                degraded = self.api(STATUS)
                self.assertEqual(degraded["control_status"], "IDLE")
                self.assertGreaterEqual(degraded["latest_telemetry"]["paths"]["A"]["latency_ms"], 100)
                if scenario == "LINK_DOWN":
                    self.assertEqual(degraded["latest_telemetry"]["paths"]["A"]["status"], "DOWN")
                self.now = 3000
                pending = self.api(STATUS)
                command = pending["pending_command_id"]
                self.assertEqual((pending["control_status"], pending["active_path"]), ("PENDING", "A"))
                self.now = 4000
                state = self.api(STATUS)
                self.assertEqual((state["control_status"], state["active_path"]), ("PENDING", observed))
                self.assertGreater(state["state_timestamp"], pending["state_timestamp"])
                self.now = 5000
                result = self.api(STATUS)
                self.assertEqual((result["control_status"], result["active_path"]), (terminal, observed))
                self.assertIsNone(result["pending_command_id"])
                self.assertEqual(result["last_command_id"], command if observed == "B" else None)
                self.inject("RECOVERY" if observed == "B" else "PERSISTENT")
                self.now = 15000
                self.assertEqual(self.api(STATUS)["control_status"], terminal)
                events = self.api(EVENTS)["items"]
                self.assertEqual([e["type"] for e in events], ["COMMAND", "STATE", "ACK"])
                self.assertEqual({e["command_id"] for e in events}, {command})

    def test_timeout_and_late_confirmation(self):
        for scenario in ("ACK_DROP", "ACK_NOTIFY_DROP"):
            with self.subTest(scenario=scenario), self.running():
                self.inject(scenario)
                self.now = 8000  # At exactly COMMAND +5s, the command has not timed out.
                pending = self.api(STATUS)
                self.assertEqual((pending["control_status"], pending["active_path"]), ("PENDING", "B"))
                self.now += 1
                unknown = self.api(STATUS)
                cid = pending["pending_command_id"]
                self.assertEqual((unknown["control_status"], unknown["pending_command_id"], unknown["last_command_id"]),
                                 ("UNKNOWN", cid, cid))
                self.now = 10000
                late = scenario == "ACK_NOTIFY_DROP"
                self.assertEqual(self.api(STATUS)["control_status"], "SUCCESS" if late else "UNKNOWN")
                acks = [e for e in self.api(EVENTS)["items"] if e["type"] == "ACK"]
                self.assertEqual(len(acks), 2 if late else 1)
                self.assertEqual({e["command_id"] for e in acks}, {cid})
                self.assertIn("CONTROL_TIMEOUT", acks[0]["message"])
                if late:
                    self.assertIn("late confirmation", acks[1]["message"])

    def test_both_bad_then_healthy_backup_or_recovery(self):
        for followup, expected in (("PERSISTENT", "PENDING"), ("NORMAL", "IDLE")):
            with self.subTest(followup=followup), self.running():
                self.inject("BOTH_BAD")
                self.now = 5000
                self.assertEqual(self.api(STATUS)["control_status"], "BLOCKED")
                events = self.api(EVENTS)["items"]
                self.assertEqual([e["type"] for e in events], ["ALARM"])
                self.assertIsNone(events[0]["command_id"])
                self.inject(followup)
                self.now += 1000
                self.assertEqual(self.api(STATUS)["control_status"], expected)

    def test_stale_backup_threshold(self):
        with self.running():
            self.now = 1000
            baseline = self.api(STATUS)["latest_telemetry"]["paths"]["B"]["measured_at"]
            self.inject("STALE_BACKUP")
            self.now = 7000
            items = self.api(TELEMETRY)["items"]
            self.assertEqual({s["paths"]["B"]["measured_at"] for s in items}, {baseline})
            self.assertEqual([s["sequence"] for s in items if s["paths"]["A"]["latency_ms"] >= 100], [5, 6, 7])
            self.assertEqual(self.api(STATUS)["control_status"], "BLOCKED")
            self.assertIn("stale", self.api(EVENTS)["items"][0]["message"])

    def test_post_switch_degradation_switches_back_with_a_new_command(self):
        with self.running("post-switch"):
            self.now = 5000
            initial = self.api(STATUS)
            self.assertEqual((initial["active_path"], initial["control_status"]), ("B", "SUCCESS"))
            self.now = 8000
            after = self.api(STATUS)
            self.assertEqual((after["active_path"], after["control_status"]), ("B", "SUCCESS"))
            paths = after["latest_telemetry"]["paths"]
            self.assertLess(paths["A"]["latency_ms"], 100)
            self.assertGreaterEqual(paths["B"]["latency_ms"], 100)
            self.assertEqual(after["last_command_id"], initial["last_command_id"])
            self.now = 12000
            back = self.api(STATUS)
            self.assertEqual((back["active_path"], back["control_status"]), ("A", "SUCCESS"))
            self.assertEqual(back["run_id"], initial["run_id"])
            self.assertNotEqual(back["last_command_id"], initial["last_command_id"])
            self.assertEqual([e["type"] for e in self.api(EVENTS)["items"]], ["COMMAND", "STATE", "ACK"] * 2)

    def test_path_operations_are_independent_idempotent_and_non_revertive(self):
        with self.running():
            run = self.api(STATUS)["run_id"]

            def operate(scenario, changed):
                reply = self.post(SCENARIO, {"run_id": run, "scenario": scenario})
                self.assertEqual(reply["changed"], changed, scenario)

            def after(milliseconds):
                self.now += milliseconds
                status = self.api(STATUS)
                paths = status["latest_telemetry"]["paths"]
                return (status["active_path"], status["control_status"],
                        "".join(name for name in "AB" if paths[name]["latency_ms"] >= 100))

            operate("FAULT_ALL", True)
            self.assertEqual(after(4000), ("A", "BLOCKED", "AB"))
            operate("FAULT_A", False)
            operate("RECOVER_B", True)
            self.assertEqual(after(4000), ("B", "SUCCESS", "A"))
            operate("RECOVER_A", True)
            self.assertEqual(after(6000), ("B", "SUCCESS", ""))
            operate("FAULT_B", True)
            self.assertEqual(after(6000), ("A", "SUCCESS", "B"))
            operate("RECOVER_B", True)
            operate("RECOVER_ALL", False)
            self.assertEqual(after(6000), ("A", "SUCCESS", ""))
            commands = [e for e in self.api(EVENTS)["items"] if e["type"] == "COMMAND"]
            self.assertEqual([e["message"] for e in commands], ["Switch A to B: issued", "Switch B to A: issued"])
            self.assertEqual(len({e["command_id"] for e in commands}), 2)
            self.assertEqual({e["run_id"] for e in commands}, {run})

    def test_reset_discards_scheduled_late_effects_and_old_history(self):
        with self.running():
            old = self.inject("ACK_NOTIFY_DROP")
            self.now = 4000
            self.assertEqual(self.api(STATUS)["control_status"], "PENDING")
            new = self.post(RESET, {})["run_id"]
            self.assertNotEqual(new, old)
            self.assertEqual(self.api(TELEMETRY), {"run_id": new, "items": []})
            self.post(SCENARIO, {"run_id": old, "scenario": "PERSISTENT"}, status=409, code="CONFLICT")
            self.now = 11000
            status = self.api(STATUS)
            self.assertEqual((status["run_id"], status["active_path"], status["control_status"]), (new, "A", "IDLE"))
            self.assertIsNone(status["last_command_id"])
            self.assertEqual(self.api(TELEMETRY)["items"][0]["sequence"], 1)
            self.assertEqual(self.api(EVENTS), {"run_id": new, "items": []})

    def test_ready_empty_and_stale_snapshots(self):
        for preset in ("empty", "stale"):
            with self.subTest(preset=preset), self.running(preset):
                initial = self.api(STATUS)
                self.now = 10000
                self.assertEqual(self.api(STATUS), initial)
                sample = initial["latest_telemetry"]
                self.assertEqual(self.api(TELEMETRY)["items"], [] if sample is None else [sample])
                self.assertEqual(self.api(EVENTS)["items"], [])
                self.assertEqual(sample is None, preset == "empty")

    def test_limits_order_and_sample_budget(self):
        with self.running():
            self.now = 999000
            full = self.api(TELEMETRY + "?limit=600")["items"]
            self.assertEqual([s["sequence"] for s in full], list(range(61, 661)))
            self.assertEqual(self.api(TELEMETRY)["items"], full[-60:])
            self.assertEqual(self.api(TELEMETRY + "?limit=1")["items"], full[-1:])
            for path, maximum in ((TELEMETRY, 600), (EVENTS, 200)):
                self.api(f"{path}?limit={maximum}")
                for limit in ("0", "-1", "1.0", "", "abc", "1&limit=2", "1&%6cimit=2", str(maximum + 1)):
                    with self.subTest(path=path, limit=limit):
                        self.api(f"{path}?limit={limit}", status=400, code="INVALID_REQUEST")
        with self.running() as api:
            # Exercise the ordering rule even when accepted events share a timestamp.
            with api.state_lock:
                for n in range(202):
                    api.timeline.event(0, "SYSTEM", f"Fixture row {n}")
                api.timeline.events.reverse()
            events = self.api(EVENTS + "?limit=200")["items"]
            self.assertEqual(len(events), 200)
            self.assertEqual([e["event_id"] for e in events], sorted(e["event_id"] for e in events))
            self.assertEqual(self.api(EVENTS)["items"], events[-100:])
            self.assertEqual(self.api(EVENTS + "?limit=1")["items"], events[-1:])

    def test_test_operation_validation_precedence(self):
        with self.running(test_mode=False):
            self.api(STATUS)
            for path in (RESET, SCENARIO):
                self.post(path, b"broken", token=None, status=403, code="TEST_DISABLED")
        with self.running() as api:
            initial = self.api(STATUS)
            for path in (RESET, SCENARIO):
                for token in (None, "incorrect"):
                    self.post(path, b"broken", token=token, status=401, code="UNAUTHORIZED")
                for bad in (b"", b"{", b"\xff", b"{" + b" " * 4096, [], None):
                    self.post(path, bad, status=400, code="INVALID_REQUEST")
            self.post(RESET, {}, mime="text/plain", status=400, code="INVALID_REQUEST")
            self.post(RESET, {"run_id": "not-allowed"}, status=400, code="INVALID_REQUEST")
            self.post(SCENARIO, {"run_id": initial["run_id"], "scenario": "pending"}, status=400, code="INVALID_REQUEST")
            self.post(SCENARIO, b'{"run_id":"one","run_id":"two","scenario":"NORMAL"}', status=400, code="INVALID_REQUEST")
            with api.operation:
                self.post(RESET, [], status=400, code="INVALID_REQUEST")
                self.post(RESET, {}, status=409, code="CONFLICT")
            self.assertEqual(self.api(STATUS), initial)

    def test_error_presets_and_route_allowlist(self):
        for preset, code in (("not-ready", "NOT_READY"), ("dependency-unavailable", "DEPENDENCY_UNAVAILABLE")):
            with self.subTest(preset=preset), self.running(preset) as api:
                for path in (STATUS, TELEMETRY, EVENTS):
                    self.api(path, status=503, code=code)
                self.api(EVENTS + "?limit=0", status=400, code="INVALID_REQUEST")
                self.post(RESET, {}, status=503, code=code)
                other_run = {"run_id": "wrong", "scenario": "NORMAL"}
                self.post(SCENARIO, other_run, status=503, code=code)
                with api.operation:
                    self.post(SCENARIO, other_run, status=409, code="CONFLICT")
                self.api("/api/test/preset", status=404, code="NOT_FOUND")
                self.api(STATUS, method="PUT", status=405, code="METHOD_NOT_ALLOWED")
                self.api(RESET, status=405, code="METHOD_NOT_ALLOWED")
                self.assertEqual(self.request("GET", "/healthz")[0], 404)

    def test_asset_allowlist_html_marker_and_mime_types(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            assets = root / "dashboard"
            assets.mkdir()
            source = b"<head><!-- dashboard-mode --></head>"
            (assets / "index.html").write_bytes(source)
            (assets / "dashboard.css").write_bytes(b"body {}")
            (assets / "view.mjs").write_bytes(b"export {}")
            (assets / "private.json").write_bytes(b"{}")
            outside = root / "outside.mjs"
            outside.write_bytes(b"outside asset")
            (assets / "escape.mjs").symlink_to(outside)
            with self.running(dashboard=assets):
                for path in ("/", "/index.html"):
                    status, headers, data = self.request("GET", path)
                    self.assertEqual(status, 200)
                    self.assertEqual(headers.get_content_type(), "text/html")
                    self.assertEqual(data, b'<head><meta name="dashboard-mode" content="mock"></head>')
                self.assertEqual((assets / "index.html").read_bytes(), source)
                for path, mime in (("/dashboard.css", "text/css"), ("/view.mjs?v=1", "text/javascript")):
                    status, headers, _ = self.request("GET", path)
                    self.assertEqual((status, headers.get_content_type()), (200, mime))
                for path in ("/private.json", "/../outside.mjs", "/%2e%2e/outside.mjs", "/escape.mjs", "/missing.mjs"):
                    self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_cli_requires_explicit_development(self):
        script = Path(__file__).with_name("mock_api.py")
        result = subprocess.run([sys.executable, str(script), "--port", "0"], capture_output=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"--development", result.stderr)


if __name__ == "__main__":
    unittest.main()

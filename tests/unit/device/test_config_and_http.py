"""Settings loading, notification classification and the Device HTTP routes."""
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

from device_agent import notifications
from device_agent.agent import DeviceAgent
from device_agent.clock import iso_ms, parse_iso_ms
from device_agent.config import ConfigError, load_settings
from device_agent.measurements import MeasurementLog
from device_agent.peer import ControllerPeer
from device_agent.server import DeviceRuntime, serve
from tests.unit.device.fakes import FakeCSE, FakeClock, FakePeer, settings


class ClockTests(unittest.TestCase):
    def test_round_trip_and_strictness(self):
        self.assertEqual(iso_ms(1_767_225_600_123), "2026-01-01T00:00:00.123Z")
        self.assertEqual(parse_iso_ms("2026-01-01T00:00:00.123Z"), 1_767_225_600_123)
        self.assertEqual(parse_iso_ms("2026-01-01T00:00:01Z"), 1_767_225_601_000)
        for bad in ("2026-01-01T00:00:00+00:00", "2026-13-99T00:00:00Z", "", None, 5):
            with self.assertRaises(ValueError):
                parse_iso_ms(bad)


class ConfigTests(unittest.TestCase):
    env = {"INTERNAL_TOKEN": "i", "TEST_MODE": "false"}

    def test_defaults_load(self):
        s = load_settings({**self.env, "INTERNAL_TOKEN": "s3cr3t-value"})
        self.assertFalse(s.cse_configured)
        self.assertEqual(s.device_port, 8001)
        self.assertNotIn("s3cr3t-value", repr(s))  # tokens are excluded from repr

    def test_missing_token_and_test_token_rules(self):
        with self.assertRaises(ConfigError):
            load_settings({})
        # TEST_TOKEN belongs to Node-RED and the CLI only; the Device starts without it (B-14).
        self.assertTrue(load_settings({"INTERNAL_TOKEN": "x", "TEST_MODE": "true"}).test_mode)
        with self.assertRaises(ConfigError):
            load_settings({"INTERNAL_TOKEN": "x", "TEST_MODE": "yes"})

    def test_override_file_rules(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            for content, ok in (({"cse_base_url": "http://127.0.0.1:8080/~/in-cse/in-name"}, True),
                                ({"unknown": 1}, False), ({"freshness_ms": 5000}, False),
                                ({"device_url": "http://user:pw@127.0.0.1:8001"}, False),
                                ({"mni": {"telemetry": 2000}}, False)):
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(content, fh)
                env = {**self.env, "ONEM2M_SETTINGS_FILE": path}
                if ok:
                    self.assertTrue(load_settings(env).cse_configured)
                else:
                    with self.assertRaises(ConfigError):
                        load_settings(env)

    def test_auth_headers_cannot_override_protocol_headers(self):
        env = {**self.env, "OM2M_DEVICE_AUTH_HEADERS": json.dumps({"X-M2M-Origin": "x"})}
        with self.assertRaises(ConfigError):
            load_settings(env)


class NotificationTests(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(notifications.classify(b'{"m2m:sgn": {"vrq": true}}'), notifications.VERIFICATION)
        self.assertEqual(notifications.classify(b'{"m2m:sgn": {"m2m:vrq": true}}'), notifications.VERIFICATION)
        self.assertEqual(notifications.classify(b'{"m2m:sgn": {"nev": {"net": 3}}}'), notifications.EVENT)
        for bad in (b"not json", b"{}", b'{"m2m:sgn": {}}'):
            with self.assertRaises(ValueError):
                notifications.classify(bad)
        for bad in (b"[" * 60_000, b"9" * 5_000, b"\xff"):
            with self.assertRaises(ValueError):
                notifications.classify(bad)


class PeerTests(unittest.TestCase):
    def test_only_requests_actually_sent_are_reported(self):  # B-02
        sent = []
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
        probe.close()
        with self.assertRaises(OSError):
            ControllerPeer(f"http://127.0.0.1:{closed}", on_request=sent.append).healthz()
        self.assertEqual(sent, [])


class HttpTests(unittest.TestCase):
    def setUp(self):
        clock = FakeClock()
        self.cse = FakeCSE(clock)
        self.agent = DeviceAgent(settings(), self.cse, FakePeer(), clock=clock,
                                 measurements=MeasurementLog(path=None), seed=1)
        self.agent.callback_ready = True
        self.runtime = DeviceRuntime(self.agent)
        self.httpd = serve(self.runtime, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, method, path, body=None, token=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            req.add_header("X-Internal-Token", token)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=5) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            return exc.code, json.loads(raw) if raw else None

    def test_healthz(self):
        self.assertEqual(self.call("GET", "/healthz"),
                         (200, {"callback_ready": True, "run_ready": False, "run_id": None}))

    def test_peer_client_reads_healthz_and_reports_the_request(self):
        sent = []
        body = ControllerPeer(self.base, on_request=sent.append).healthz()
        self.assertEqual(body, {"callback_ready": True, "run_ready": False, "run_id": None})
        self.assertEqual([(a["method"], a["target"]) for a in sent], [("GET", "/healthz")])

    def test_internal_requires_token(self):
        status, body = self.call("POST", "/internal/run/pause", {})
        self.assertEqual((status, body["error"]["code"]), (401, "UNAUTHORIZED"))
        status, body = self.call("POST", "/internal/run/pause", {}, token="wrong")
        self.assertEqual(status, 401)

    def test_lifecycle_over_http(self):
        tok = "internal-secret"
        self.assertEqual(self.call("POST", "/internal/run/pause", {}, tok), (200, {"paused": True}))
        self.assertEqual(self.call("POST", "/internal/run/prepare", {"run_id": "r1"}, tok),
                         (200, {"run_id": "r1", "prepared": True}))
        self.assertEqual(self.call("POST", "/internal/run/resume", {"run_id": "r1"}, tok),
                         (200, {"run_id": "r1", "ready": True}))
        status, body = self.call("POST", "/internal/run/resume", {"run_id": "r1"}, tok)
        self.assertEqual((status, body["error"]["code"]), (409, "CONFLICT"))
        status, _ = self.call("POST", "/internal/run/prepare", {"run": "x"}, tok)
        self.assertEqual(status, 400)

    def test_scenario_test_mode_gate(self):
        self.agent.settings.test_mode = False
        status, body = self.call("POST", "/internal/test/scenario",
                                 {"run_id": "r1", "scenario": "NORMAL"}, "internal-secret")
        self.assertEqual((status, body["error"]["code"]), (403, "TEST_DISABLED"))
        status, _ = self.call("POST", "/internal/test/scenario", {"run_id": "r1", "scenario": "NORMAL"})
        self.assertEqual(status, 401)   # token is checked before test mode

    def test_notification_verification_and_hint(self):
        self.assertEqual(self.call("POST", "/notify/commands", {"m2m:sgn": {"vrq": True}})[0], 200)
        self.assertFalse(self.runtime._hint.is_set())
        self.assertEqual(self.call("POST", "/notify/commands", {"m2m:sgn": {"nev": {}}})[0], 200)
        self.assertTrue(self.runtime._hint.is_set())
        self.assertEqual(self.call("POST", "/notify/commands", {"x": 1})[0], 400)

    def raw(self, data, *, finish=True):
        """Send bytes as they are and return everything the server answers."""
        with socket.create_connection(self.httpd.server_address, timeout=5) as conn:
            conn.sendall(data)
            if finish:
                conn.shutdown(socket.SHUT_WR)
            answer = b""
            while True:
                part = conn.recv(4096)
                if not part:
                    return answer
                answer += part

    def post(self, path, body, length=None, extra=""):
        size = len(body) if length is None else length
        return (f"POST {path} HTTP/1.1\r\nHost: x\r\nX-Internal-Token: internal-secret\r\n{extra}"
                f"Content-Length: {size}\r\n\r\n").encode() + body

    def assert_still_serving(self):
        self.assertEqual(self.call("GET", "/healthz")[0], 200)
        self.assertEqual(self.call("POST", "/internal/run/pause", {}, "internal-secret"),
                         (200, {"paused": True}))

    def test_malformed_requests_are_client_errors(self):
        pause = "/internal/run/pause"
        cases = {"not a number": self.post(pause, b"{}", "abc"), "negative": self.post(pause, b"{}", "-1"),
                 "sign": self.post(pause, b"{}", "+2"), "underscore": self.post(pause, b"{}" + b" " * 8, "1_0"),
                 "empty": self.post(pause, b"{}", ""), "very long": self.post(pause, b"{}", "9" * 5000),
                 "repeated": self.post(pause, b"{}", extra="Content-Length: 2\r\n"),
                 "too large": self.post(pause, b"x" * 65_537),
                 "nested": self.post(pause, b"[" * 60_000), "nested notification": self.post("/notify/commands", b"[" * 60_000),
                 "huge number": self.post("/internal/test/scenario", b"9" * 5_000),
                 "not UTF-8": self.post(pause, b"\xff"),
                 "unhashable scenario": self.post("/internal/test/scenario", b'{"run_id":"r","scenario":["NORMAL"]}')}
        for name, data in cases.items():
            with self.subTest(name), patch("device_agent.server.log.exception") as unhandled:
                self.assertIn(b" 400 ", self.raw(data).split(b"\r\n")[0])
                unhandled.assert_not_called()
        self.assert_still_serving()

    def test_malformed_request_line_is_answered(self):
        for line in (b"garbage", b"GET / HTTP/x", b"GET /a b c HTTP/1.1"):
            with self.subTest(line):
                self.assertIn(b"400", self.raw(line + b"\r\n\r\n"))
        self.assert_still_serving()

    def test_incomplete_request_line_is_closed_without_an_error(self):
        self.httpd.RequestHandlerClass.timeout = 0.3
        for part in (b"", b"GET /hea", b"GET /healthz HTTP/1.1\r\nHost: x\r\n"):
            with self.subTest(part), patch.object(self.httpd, "handle_error") as unhandled:
                self.assertEqual(self.raw(part, finish=False), b"")  # closed after the timeout
                self.assert_still_serving()
                unhandled.assert_not_called()

    def test_truncated_body_is_not_executed(self):
        called = []
        self.agent.pause = lambda: called.append(1) or {"paused": True}
        self.assertIn(b" 400 ", self.raw(self.post("/internal/run/pause", b"{}", 50)))
        self.assertEqual(called, [])

    def test_stalled_body_is_dropped_while_others_are_served(self):
        self.httpd.RequestHandlerClass.timeout = 0.5
        answers = []
        stalled = threading.Thread(target=lambda: answers.append(
            self.raw(self.post("/internal/run/pause", b"{}", 50), finish=False)))
        stalled.start()
        self.assert_still_serving()
        stalled.join(4)
        self.assertIn(b" 400 ", answers[0])


if __name__ == "__main__":
    unittest.main()

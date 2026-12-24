"""Unit tests for A's modules: python -m unittest discover -s om2m/tests -t ."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from om2m.admin import AdminClient, ProvisionError, Provisioner, SUBSCRIPTIONS, load_acp, policy_map
from om2m.client import CONTAINERS, OM2MClient, OM2MError, parse_ct
from om2m.preflight import Receiver, run
from om2m.settings import (ConfigError, ROOT, load_identities, load_limits, load_settings)
from om2m.tests.fake_cse import FakeCSE

ENV = {"OM2M_ADMIN_ORIGINATOR": "root-admin", "OM2M_DEVICE_ORIGINATOR": "CDevice-1",
       "OM2M_CONTROLLER_ORIGINATOR": "CController-1", "OM2M_VIEWER_ORIGINATOR": "Viewer-1"}


def make_settings(url, receiver_url="http://127.0.0.1:1"):
    settings = json.loads((ROOT / "config/settings.example.json").read_text(encoding="utf-8"))
    return {**settings, "cse_base_url": url, "controller_url": receiver_url,
            "device_url": receiver_url}


class Base(unittest.TestCase):
    def setUp(self):
        self.cse = FakeCSE()
        self.addCleanup(self.cse.close)
        self.receiver = Receiver()
        self.addCleanup(self.receiver.close)
        self.platform = Provisioner(
            make_settings(self.cse.url, self.receiver.url.rsplit("/notify", 1)[0]),
            load_identities(ENV), load_limits())

    def fails(self, kind, action, status=None):
        with self.assertRaises(OM2MError) as caught:
            action()
        self.assertEqual(caught.exception.kind, kind)
        if status:
            self.assertEqual(caught.exception.http_status, status)
        return caught.exception


class ClientTests(Base):
    def setUp(self):
        super().setUp()
        self.platform.initialize()
        self.device = self.platform.client("DEVICE")
        self.controller = self.platform.client("CONTROLLER")

    def test_create_read_and_order(self):
        self.assertIsNone(self.controller.get_latest("telemetry"))
        self.assertEqual(self.controller.list_cins("telemetry"), [])
        made = [self.device.create_cin("telemetry", {"n": n, "t": "中文"}) for n in range(5)]
        self.assertEqual(self.controller.get_latest("telemetry"), made[-1])
        records = self.controller.list_cins("telemetry")
        self.assertEqual(sorted(r["payload"]["n"] for r in records), list(range(5)))
        keys = [(r["created_at"], r["resource_id"]) for r in records]
        self.assertEqual(keys, sorted(sorted(keys, key=lambda k: k[1]),
                                      key=lambda k: k[0], reverse=True))
        self.assertEqual(self.controller.list_cins("telemetry", 2), records[:2])

    def test_denied_and_missing_are_errors(self):
        self.assertEqual(self.fails("HTTP", lambda: self.device.get_latest("telemetry"), 403).rsc,
                         4103)
        self.platform.admin.delete("Network_Device/state")
        self.fails("HTTP", lambda: self.controller.get_latest("state"), 404)
        self.fails("HTTP", lambda: self.controller.list_cins("state"), 404)

    def test_truncated_history_is_not_returned(self):
        self.device.create_cin("telemetry", {})
        self.cse.truncate = True
        self.fails("UNSUPPORTED", lambda: self.controller.list_cins("telemetry"))

    def test_mismatched_request_id(self):
        self.cse.wrong_ri = True
        self.fails("RSC", lambda: self.controller.get_latest("telemetry"))

    def test_invalid_input(self):
        for bad in ("../x", "a//b", "/a", "a?b", "a%2fb", "http://x/y", "a#b"):
            with self.assertRaises(ValueError, msg=bad):
                self.controller.get_resource(bad)
        for call in (lambda: self.controller.get_latest("nope"),
                     lambda: self.controller.list_cins("telemetry", 0),
                     lambda: self.controller.list_cins("telemetry", True),
                     lambda: self.device.create_cin("telemetry", []),
                     lambda: self.device.create_cin("telemetry", {"x": float("nan")})):
            with self.assertRaises(ValueError):
                call()
        good = {"base_url": self.cse.url, "originator": "x"}
        for change in ({"originator": " "}, {"timeout_s": 0}, {"timeout_s": float("inf")},
                       {"auth": {"x-m2m-origin": "admin"}}, {"auth": {"X": "a\r\nb"}},
                       {"base_url": "http://u:p@host/cse"}, {"base_url": "http://host"}):
            with self.assertRaises(ValueError, msg=change):
                OM2MClient(**{**good, **change})

    def test_timestamps(self):
        self.assertEqual(parse_ct("20260101T000000").isoformat(), "2026-01-01T00:00:00+00:00")
        self.assertEqual(parse_ct("20260101T000000,123").microsecond, 123000)
        with self.assertRaises(ValueError):
            parse_ct("2026-01-01")

    def test_deadline_covers_a_trickling_response(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def trickle():
            peer, _ = server.accept()
            try:
                peer.recv(4096)
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n")
                for _ in range(100):
                    peer.sendall(b"x")
                    time.sleep(0.1)
            except OSError:
                pass

        threading.Thread(target=trickle, daemon=True).start()
        client = OM2MClient(base_url=f"http://127.0.0.1:{server.getsockname()[1]}/cse",
                            originator="x", timeout_s=0.5)
        started = time.monotonic()
        self.fails("TRANSPORT", lambda: client.get_resource(""))
        self.assertLess(time.monotonic() - started, 1.5)


class ProvisionTests(Base):
    def test_initialize_is_idempotent_and_checked(self):
        self.assertEqual(len(self.platform.initialize()), 14)
        self.assertTrue(all(x.startswith("reused") for x in self.platform.initialize()))
        self.assertEqual(self.platform.check_existing(require_all=True), [])

    def test_differences_stop_without_overwriting(self):
        self.platform.initialize()
        self.platform.admin.update("Network_Device/telemetry", {"m2m:cnt": {"mni": 5}})
        with self.assertRaisesRegex(ProvisionError, "mni"):
            self.platform.initialize()
        with self.assertRaises(ProvisionError):
            self.platform.cleanup()
        self.assertIn("Network_Device/telemetry", self.cse.tree)

    def test_foreign_ae_name_is_refused_before_changes(self):
        other = load_identities({**ENV, "OM2M_DEVICE_ORIGINATOR": "Cintruder"})
        intruder = Provisioner(self.platform.settings, other, load_limits()).client("DEVICE")
        intruder.create("", 2, {"m2m:ae": {"rn": "Network_Device", "api": "N_x", "rr": True}})
        with self.assertRaisesRegex(ProvisionError, "different AE-ID"):
            self.platform.initialize()
        self.assertNotIn("Network_ACP_telemetry", self.cse.tree)

    def test_subscriptions_by_mode(self):
        self.platform.initialize()
        self.platform.subscribe("notification")
        self.assertEqual(len(self.receiver.events), 3)
        self.assertEqual(self.platform.check_subscriptions("notification"), [])
        self.assertTrue(self.platform.check_subscriptions("polling"))
        self.platform.subscribe("polling")
        self.assertEqual(self.platform.check_subscriptions("polling"), [])
        self.assertNotIn("Network_Device/telemetry/sub_controller", self.cse.tree)

    def test_unverified_or_foreign_subscription_blocks(self):
        self.platform.initialize()
        self.receiver.status = 500
        self.fails("HTTP", lambda: self.platform.subscribe("notification"))
        self.receiver.status = 200
        self.platform.subscribe("notification")
        self.platform.client("CONTROLLER").create_subscription(
            "commands", "rogue", self.receiver.url)
        with self.assertRaisesRegex(ProvisionError, "rogue"):
            self.platform.subscribe("notification")

    def test_builtin_policy_is_restricted(self):
        self.platform.initialize()
        path = "Network_Device/commands"
        known = AdminClient(base_url=self.cse.url, originator="/in-cse")
        known.get_resource(path)
        self.assertEqual(self.platform.builtin_extras(), ["/in-cse"])
        self.platform.harden_builtin()
        self.assertEqual(self.platform.builtin_extras(), [])
        self.fails("HTTP", lambda: known.get_resource(path), 403)
        self.assertEqual(self.platform.check_existing(require_all=True), [])

    def test_harden_does_not_pass_while_the_cse_is_starting(self):
        self.cse.tree.clear()  # every path answers 404, as OM2M does before it is ready
        self.fails("HTTP", self.platform.harden_builtin, 404)

    def test_cleanup(self):
        self.platform.initialize()
        self.platform.cleanup()
        self.assertEqual(set(self.cse.tree), {"", "acp_admin"})

    def test_policies_match_the_contract_matrix(self):
        expected = {
            "telemetry": {"CDevice-1": 1, "CController-1": 50, "Viewer-1": 34},
            "commands": {"CController-1": 35, "CDevice-1": 50},
            "acknowledgements": {"CDevice-1": 1, "CController-1": 50},
            "state": {"CDevice-1": 1, "CController-1": 34, "Viewer-1": 34},
            "alarms": {"CController-1": 35, "Viewer-1": 34},
            "audit": {"CController-1": 35}}
        for name in CONTAINERS:
            acp = load_acp(name, self.platform.identities)["m2m:acp"]
            self.assertEqual(policy_map(acp["pv"]), {"root-admin": 63, **expected[name]})
            self.assertEqual(policy_map(acp["pvs"]), {"root-admin": 63})

    def test_preflight_leaves_nothing_behind(self):
        report = run(self.platform)
        self.assertEqual([c for c in report["checks"] if c["status"] == "FAIL"], [])
        for key in ("mbs", "mia", "enc", "exc"):
            self.assertFalse(report["capabilities"][key])
        self.assertEqual(set(self.cse.tree), {"", "acp_admin"})


class SettingsTests(unittest.TestCase):
    def load(self, override):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.json"
            path.write_text(json.dumps(override), encoding="utf-8")
            return load_settings({"ONEM2M_SETTINGS_FILE": str(path)})

    def test_settings(self):
        url = "http://127.0.0.1:8080/~/in-cse/in-name"
        self.assertEqual(self.load({"cse_base_url": url})["cse_base_url"], url)
        with self.assertRaises(ConfigError):
            load_settings({})
        for bad in ({"surprise": 1}, {"freshness_ms": 9}, {"mni": {}},
                    {"controller_url": "http://u:p@h"}, {"device_ae_name": "a/b"}):
            with self.assertRaises(ConfigError, msg=bad):
                self.load({"cse_base_url": url, **bad})

    def test_identities(self):
        load_identities(ENV)
        for bad in ({"OM2M_ADMIN_ORIGINATOR": "admin:admin"}, {"OM2M_VIEWER_ORIGINATOR": ""},
                    {"OM2M_DEVICE_ORIGINATOR": "C.*"}, {"OM2M_DEVICE_ORIGINATOR": "device"},
                    {"OM2M_CONTROLLER_ORIGINATOR": "CDevice-1"}):
            with self.assertRaises(ConfigError, msg=bad):
                load_identities({**ENV, **bad})


class FakeService:
    """Minimal B-side lifecycle endpoint for testing the start and stop order."""

    def __init__(self, log, name, shared):
        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.reply(200, {"callback_ready": True, "run_ready": shared["ready"],
                                 "run_id": "run-1" if shared["ready"] else None})

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                log.append((name, self.path))
                if self.path.startswith("/internal") and self.headers["X-Internal-Token"] != os.environ.get("NF_TOKEN", "tok"):
                    return self.reply(401, {})
                if self.path.endswith("start"):
                    shared["ready"] = True
                    return self.reply(200, {"run_id": "run-1", "ready": True})
                if self.path.endswith("pause"):
                    shared["ready"] = False
                    return self.reply(200, {"paused": True})
                self.reply(200, {})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


class CommandTests(Base):
    def nf(self, *args, **env):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.json"
            path.write_text(json.dumps({"cse_base_url": self.cse.url,
                                        "controller_url": self.controller.url,
                                        "device_url": self.device.url}), encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(ROOT / "scripts/nf.py"), "--env-file", folder + "/none",
                 *args], capture_output=True, text=True, timeout=60,
                env={"PATH": "/usr/bin", **ENV, "INTERNAL_TOKEN": "tok",
                     "ONEM2M_SETTINGS_FILE": str(path), **env})

    def setUp(self):
        super().setUp()
        self.log, shared = [], {"ready": False}
        self.controller = FakeService(self.log, "controller", shared)
        self.device = FakeService(self.log, "device", shared)
        for service in (self.controller, self.device):
            self.addCleanup(service.server.server_close)
            self.addCleanup(service.server.shutdown)

    def test_start_then_stop(self):
        result = self.nf("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ready: run_id=run-1", result.stdout)
        routes = [path for _, path in self.log]
        self.assertEqual(routes[-1], "/internal/run/start")
        self.assertEqual(sorted(routes[:-1]), sorted(r for _, _, r in SUBSCRIPTIONS.values()))
        self.assertIn("already active", self.nf("start").stderr)
        self.log.clear()
        self.assertEqual(self.nf("stop").returncode, 0)
        self.assertEqual(self.log, [("controller", "/internal/run/pause"),
                                    ("device", "/internal/run/pause")])
        self.assertIn("Network_Device", self.cse.tree)

    def test_failed_subscription_never_starts_control(self):
        self.platform.initialize()
        self.platform.admin.create_subscription("commands", "rogue", self.receiver.url)
        self.assertEqual(self.nf("start").returncode, 1)
        self.assertNotIn(("controller", "/internal/run/start"), self.log)

    def test_mode_rules(self):
        self.assertIn("requires TEST_MODE",
                      self.nf("start", TELEMETRY_ACQUISITION_MODE="polling").stderr)
        result = self.nf("start", TELEMETRY_ACQUISITION_MODE="polling", TEST_MODE="true",
                         TEST_TOKEN="other")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(("controller", "/notify/telemetry"), self.log)

    def test_prepare_cse_leaves_the_source_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = Path(folder) / "lab", Path(folder) / "copy"
            for name in ("configuration", "plugins", "database"):
                (source / name).mkdir(parents=True)
            original = "a=b\norg.eclipse.om2m.adminRequestingEntity=admin\\:admin\n"
            (source / "configuration/config.ini").write_text(original)
            env = {"OM2M_ADMIN_ORIGINATOR": "root:secret"}
            result = self.nf("prepare-cse", "--from", str(source), "--to", str(target), **env)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = (target / "configuration/config.ini").read_text()
            self.assertIn("adminRequestingEntity=root\\:secret\n", text)
            self.assertNotIn("admin\\:admin", text)
            self.assertFalse((target / "database").exists())
            self.assertEqual((source / "configuration/config.ini").read_text(), original)


if __name__ == "__main__":
    unittest.main()

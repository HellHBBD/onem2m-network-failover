"""Unit tests for A's modules: python -m unittest discover -s om2m/tests -t ."""
import contextlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from om2m.admin import AdminClient, ProvisionError, Provisioner, SUBSCRIPTIONS, load_acp, policy_map
from om2m.client import CONTAINERS, OM2MClient, OM2MError, parse_ct
from om2m.preflight import Receiver, run
from om2m.settings import (ConfigError, ROOT, load_identities, load_limits, load_settings)
from om2m.tests.fake_cse import FakeCSE

_SPEC = importlib.util.spec_from_file_location("nf", ROOT / "scripts" / "nf.py")
nf = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(nf)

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

    def test_history_survives_lost_cni_updates(self):
        for n in range(3):
            self.device.create_cin("telemetry", {"n": n})
        self.cse.lost_counts = 2  # what overlapping creates leave behind in OM2M
        self.assertEqual(len(self.controller.list_cins("telemetry")), 3)

    def test_one_malformed_cin_does_not_hide_the_others(self):
        self.device.create_cin("telemetry", {"n": 1})
        bad = [self.platform.admin.create("Network_Device/telemetry", 4,
                                          {"m2m:cin": {"con": con}})["m2m:cin"]["ri"]
               for con in ("[1]", "secret text", "", "[" * 200000)]
        self.device.create_cin("telemetry", {"n": 2})
        with self.assertLogs("om2m.client", logging.WARNING) as logs:
            records = self.controller.list_cins("telemetry")
        self.assertEqual({x["payload"]["n"] for x in records}, {1, 2})
        text = "\n".join(logs.output)
        self.assertTrue(all(ri in text for ri in bad))
        self.assertNotIn("secret", text)

    def test_malformed_cin_still_counts_as_present(self):
        self.platform.admin.create("Network_Device/telemetry", 4, {"m2m:cin": {"con": "[]"}})
        self.device.create_cin("telemetry", {})
        self.cse.truncate = True
        with self.assertLogs("om2m.client", logging.WARNING):
            self.fails("UNSUPPORTED", lambda: self.controller.list_cins("telemetry"))

    def test_malformed_latest_is_an_error(self):
        self.device.create_cin("telemetry", {})
        self.platform.admin.create("Network_Device/telemetry", 4, {"m2m:cin": {"con": "[]"}})
        self.fails("DECODE", lambda: self.controller.get_latest("telemetry"))

    def test_same_instant_is_ordered_by_resource_id(self):
        for n in range(3):
            self.device.create_cin("telemetry", {"n": n})
        ids = ["/in-cse/cin-b", "/in-cse/cin-a", "/in-cse/cin-B"]
        nodes = [node for path, node in self.cse.tree.items() if node["kind"] == "cin"]
        for node, ri in zip(nodes, ids):
            node["a"].update(ri=ri, ct="20260101T000000")
        self.assertEqual([x["resource_id"] for x in self.controller.list_cins("telemetry")],
                         sorted(ids))

    def test_unexpected_rsc_is_an_error(self):
        for rsc in ("4000", "", "x"):
            self.cse.rsc = rsc
            self.fails("RSC", lambda: self.controller.get_resource("Network_Device/telemetry"), 200)
            self.fails("RSC", lambda: self.device.create_cin("telemetry", {}), 201)

    def test_on_request_sees_every_attempt_and_nothing_secret(self):
        seen = []
        client = OM2MClient(base_url=self.cse.url, originator="CController-1",
                            auth={"X-Secret": "hidden"}, on_request=seen.append)
        self.assertIsNone(client.get_latest("telemetry"))
        client.create_cin("audit", {"private": 1})
        self.assertEqual([(x["method"], x["operation"], x["target"]) for x in seen],
                         [("GET", "get_latest", "Network_Device/telemetry/la"),
                          ("GET", "get_latest", "Network_Device/telemetry"),
                          ("POST", "create_cin", "Network_Controller/audit")])
        self.assertEqual(len({x["attempt_id"] for x in seen}), 3)
        for item in seen:
            self.assertEqual(set(item), {"attempt_id", "started_at_ms", "method", "operation",
                                         "target"})
            self.assertLess(abs(item["started_at_ms"] - time.time() * 1000), 5000)
        for secret in ("CController-1", "hidden", "private"):
            self.assertNotIn(secret, json.dumps(seen))
        error = self.fails("HTTP", lambda: client.get_resource("nope"), 404)
        self.assertEqual(error.request_id, seen[-1]["attempt_id"])

    def test_on_request_failure_does_not_stop_the_request(self):
        client = OM2MClient(base_url=self.cse.url, originator="CController-1",
                            on_request=lambda attempt: 1 / 0)
        with self.assertLogs("om2m.client", logging.WARNING):
            self.assertIsNone(client.get_latest("telemetry"))

    def test_on_request_is_not_called_when_nothing_is_sent(self):
        seen = []
        client = OM2MClient(base_url="http://127.0.0.1:1/cse", originator="x",
                            on_request=seen.append)
        self.fails("TRANSPORT", lambda: client.get_resource(""))
        self.assertEqual(seen, [])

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

    def test_readers_cannot_learn_a_role_originator(self):
        self.platform.initialize()
        for role, name in self.platform.aes.items():
            self.assertEqual(self.cse.tree[name]["a"]["aei"], self.platform.ae_id(role))
            self.assertNotEqual(self.platform.ae_id(role), self.platform.identities[role].originator)
        public = {self.platform.ae_id(role) for role in self.platform.aes}
        for container in CONTAINERS:  # the public name holds no permission anywhere
            acp = load_acp(container, self.platform.identities)["m2m:acp"]
            self.assertFalse(public & set(policy_map(acp["pv"])) | public & set(policy_map(acp["pvs"])))

    def test_originator_must_differ_from_the_public_ae_id(self):
        same = load_identities({**ENV, "OM2M_DEVICE_ORIGINATOR": "CNetwork_Device"})
        with self.assertRaisesRegex(ConfigError, "public AE-ID"):
            Provisioner(self.platform.settings, same, load_limits())

    def test_ae_registered_by_an_older_version_is_refused(self):
        self.platform.client("DEVICE").create("", 2, {"m2m:ae": {
            "rn": "Network_Device", "api": self.platform.app_id("DEVICE"), "rr": True}})
        with self.assertRaisesRegex(ProvisionError, "different AE-ID"):
            self.platform.initialize()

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

    def test_preflight_rejects_notifications_with_the_administrator_identity(self):
        self.cse.notify_origin = "root-admin"
        failed = [c for c in run(self.platform)["checks"] if c["status"] == "FAIL"]
        self.assertEqual([c["check"] for c in failed], ["notification origin"])
        self.assertNotIn("root-admin", json.dumps(failed))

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

    def __init__(self, log, name, shared, port=0):
        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if shared.get("unhealthy") == name and shared["ready"]:
                    return self.reply(503, {})
                health = {"callback_ready": True, "run_ready": shared["ready"],
                          "run_id": "run-1" if shared["ready"] else None}
                if shared["ready"]:
                    health.update(shared.get("health", {}).get(name, {}))
                self.reply(200, health)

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

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


PAUSES = [("controller", "/internal/run/pause"), ("device", "/internal/run/pause")]
CHILD = """import signal, sys, time
def note(number, frame):
    with open(sys.argv[1], "a") as out:
        out.write(signal.Signals(number).name + "\\n")
    time.sleep(0.5)  # a pause sent only now would come too late
    if number == signal.SIGTERM:
        sys.exit(0)
for name in ("SIGINT", "SIGTERM", "SIGHUP"):
    signal.signal(getattr(signal, name), note)
open(sys.argv[1], "w").close()
while True:
    signal.pause()
"""
LAB_CONFIG = """osgi.bundles=reference\\:file\\:org.eclipse.om2m.binding.coap_1.1.0.jar@2\\:start,\
reference\\:file\\:org.eclipse.om2m.core_1.1.0.jar@3\\:start
org.eclipse.om2m.adminRequestingEntity=admin\\:admin
"""


def running(pid):
    """Whether a process still runs; one that only waits to be reaped does not count."""
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip()[:1] not in ("", "Z")


class CommandTests(Base):
    def command(self, folder, args, env, url=None):
        path = Path(folder) / "s.json"
        path.write_text(json.dumps({"cse_base_url": url or self.cse.url,
                                    "controller_url": self.controller.url,
                                    "device_url": self.device.url}), encoding="utf-8")
        return ([sys.executable, str(ROOT / "scripts/nf.py"), "--env-file", folder + "/none",
                 *args], {"PATH": "/usr/bin:/bin", **ENV, "INTERNAL_TOKEN": "tok",
                          "ONEM2M_SETTINGS_FILE": str(path), **env})

    def nf(self, *args, url=None, **env):
        with tempfile.TemporaryDirectory() as folder:
            command, environment = self.command(folder, args, env, url)
            return subprocess.run(command, capture_output=True, text=True, timeout=60,
                                  env=environment)

    def nf_popen(self, folder, *args, url=None, **env):
        command, environment = self.command(folder, args, env, url)
        return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=environment, start_new_session=True)

    def setUp(self):
        super().setUp()
        self.log, self.shared = [], {"ready": False}
        shared = self.shared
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

    def test_failed_health_check_after_start_pauses_both(self):
        self.shared["unhealthy"] = "device"
        self.assertEqual(self.nf("start").returncode, 1)
        self.assertEqual(self.log[-3:], [("controller", "/internal/run/start"), *PAUSES])
        self.assertFalse(self.shared["ready"])

    def test_a_service_not_on_the_new_run_pauses_both(self):
        for name in ("controller", "device"):
            for wrong in ({"run_ready": False}, {"run_id": "run-0"}, {"run_id": None}):
                with self.subTest(name, **wrong):
                    self.log.clear()
                    self.shared["health"] = {name: wrong}
                    result = self.nf("start")
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(f"{name} is not ready on the new run", result.stderr)
                    self.assertEqual(self.log[-3:],
                                     [("controller", "/internal/run/start"), *PAUSES])

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_every_signal_pauses_before_the_services_stop(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(number), tempfile.TemporaryDirectory() as folder:
                self.log.clear()
                probe = Path(folder) / "child.py"
                # Only the final SIGTERM from start itself may reach the child.
                probe.write_text(CHILD, encoding="utf-8")
                out = Path(folder) / "child.log"
                process = self.nf_popen(folder, "start", "--device-cmd",
                                        f"{sys.executable} {probe} {out}")
                try:
                    while "press Ctrl+C" not in process.stdout.readline():
                        self.assertIsNone(process.poll())
                    while not out.exists():
                        time.sleep(0.02)
                    # As a terminal does: the signal goes to the whole process group.
                    os.killpg(process.pid, number)
                    self.assertEqual(process.wait(30), 0, process.stderr.read())
                finally:
                    process.kill()
                    process.wait()
                    process.stdout.close()
                    process.stderr.close()
                self.assertEqual(self.log[-2:], PAUSES)
                self.assertEqual(out.read_text(), "SIGTERM\n")

    @unittest.skipIf(os.name == "nt", "process groups")
    def test_services_behind_a_wrapper_script_are_stopped(self):
        # (after the service line in the wrapper, service, expected outcome of start)
        cases = (("wait", "", 0),
                 ("exit 3", "", 1),  # the wrapper ends, the service does not
                 ("wait", "signal.signal(signal.SIGTERM, signal.SIG_IGN)", 0))
        for ending, body, code in cases:
            with self.subTest(ending, body=body), tempfile.TemporaryDirectory() as folder:
                self.shared["ready"] = False
                pid_file = Path(folder) / "pid"
                service = Path(folder) / "service.py"
                service.write_text("import os, signal, sys, time\n"
                                   + body + "\n"
                                   "open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid()))\n"
                                   "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
                                   "time.sleep(60)\n", encoding="utf-8")
                wrapper = Path(folder) / "wrapper.sh"
                wrapper.write_text(f'"{sys.executable}" "{service}" "{pid_file}" &\n'
                                   f'while [ ! -e "{pid_file}" ]; do sleep 0.05; done\n'
                                   f"{ending}\n", encoding="utf-8")
                process = self.nf_popen(folder, "start", "--controller-cmd", f"sh {wrapper}")
                deadline = time.monotonic() + 20
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                pid = int(pid_file.read_text())
                if code == 0:
                    while "press Ctrl+C" not in process.stdout.readline():
                        self.assertIsNone(process.poll())
                    process.terminate()
                process.communicate(timeout=30)
                self.assertEqual(process.returncode, code)
                self.assertFalse(running(pid))

    def test_each_process_gets_only_its_own_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "env.py"
            script.write_text("import json, os, sys, time\n"
                              "json.dump(dict(os.environ), open(sys.argv[1] + '.tmp', 'w'))\n"
                              "os.replace(sys.argv[1] + '.tmp', sys.argv[1])\ntime.sleep(60)\n",
                              encoding="utf-8")
            files = {role: Path(folder) / role for role in ("device", "controller")}
            process = self.nf_popen(
                folder, "start", *(x for role, path in files.items() for x in (
                    f"--{role}-cmd", f"{sys.executable} {script} {path}")),
                TEST_MODE="true", TEST_TOKEN="test-secret")
            try:
                while "press Ctrl+C" not in process.stdout.readline():
                    self.assertIsNone(process.poll())
                deadline = time.monotonic() + 10
                while not all(p.exists() for p in files.values()) and time.monotonic() < deadline:
                    time.sleep(0.05)
                got = {role: json.loads(path.read_text()) for role, path in files.items()}
            finally:
                process.terminate()
                process.communicate(timeout=30)
        names = {name for name in [*ENV, "INTERNAL_TOKEN", "TEST_TOKEN"]}
        self.assertEqual(names & set(got["device"]), {"OM2M_DEVICE_ORIGINATOR", "INTERNAL_TOKEN"})
        self.assertEqual(names & set(got["controller"]),
                         {"OM2M_CONTROLLER_ORIGINATOR", "INTERNAL_TOKEN", "TEST_TOKEN"})

    def lab(self, folder):
        """An OM2M folder with the parts that prepare-cse handles."""
        source = Path(folder) / "lab"
        for name in ("configuration/org.eclipse.equinox.simpleconfigurator", "plugins",
                     "database"):
            (source / name).mkdir(parents=True)
        (source / "log.out").write_text("old originators")
        (source / "nf-prepared").write_text(nf.MARKER_TEXT)  # a copy may be the source, too
        (source / "log4j.configuration").write_text("log4j.rootLogger=INFO, file\n")
        (source / "configuration/config.ini").write_text(LAB_CONFIG)
        (source / "configuration/org.eclipse.equinox.simpleconfigurator/bundles.info").write_text(
            "org.eclipse.om2m.binding.coap,1.1.0,plugins/org.eclipse.om2m.binding.coap_1.1.0.jar,"
            "2,true\norg.eclipse.om2m.core,1.1.0,plugins/org.eclipse.om2m.core_1.1.0.jar,3,true\n")
        for name in ("equinox.launcher", "om2m.binding.coap", "om2m.core"):
            (source / f"plugins/org.eclipse.{name}_1.1.0.jar").touch()
        java = Path(folder) / "java"
        java.write_text(f'#!/bin/sh\nPYTHONPATH="{ROOT}" exec "{sys.executable}" '
                        "-m om2m.tests.fake_java\n")
        java.chmod(0o755)
        return source, java

    def files(self, folder):
        return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    @unittest.skipIf(os.name == "nt", "uses a POSIX launcher and file modes")
    def test_prepared_cse_never_sends_the_administrator_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            source, java = self.lab(folder)
            target = Path(folder) / "copy"
            original = self.files(source)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            url = f"http://127.0.0.1:{port}/~/in-cse/in-name"
            env = {"OM2M_JAVA": str(java), "OM2M_ADMIN_ORIGINATOR": "root:secret"}
            result = self.nf("prepare-cse", "--from", str(source), "--to", str(target),
                             "--port", str(port), url=url, **env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.files(source), original)

            text = (target / "configuration/config.ini").read_text()
            self.assertIn("adminRequestingEntity=notifier-", text)
            self.assertEqual(self.failure_limits(text), ["1000000"])  # absent from the source
            for gone in ("admin\\:admin", "root\\:secret", "binding.coap"):
                self.assertNotIn(gone, text)
            self.assertIn("org.eclipse.om2m.core", text)
            self.assertNotIn("coap", (target / "configuration/org.eclipse.equinox"
                                      ".simpleconfigurator/bundles.info").read_text())
            self.assertEqual([p.name for p in (target / "plugins").glob("*coap*")], [])
            self.assertNotIn("old originators", (target / "log.out").read_text())
            self.assertEqual((target / "log4j.configuration").read_text(),
                             "log4j.rootLogger=INFO, file\n"
                             "log4j.logger.org.eclipse.om2m.core.router.Router=WARN\n"
                             "log4j.logger.org.eclipse.om2m.binding.http.RestHttpServlet=WARN\n")
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)
            for private in ("configuration/config.ini", "log.out", "database/tree.json"):
                self.assertEqual((target / private).stat().st_mode & 0o077, 0, private)

            process = self.nf_popen(folder, "start", "--cse-home", str(target), url=url, **env)
            try:
                while "press Ctrl+C" not in process.stdout.readline():
                    self.assertIsNone(process.poll(), "start failed")
                platform = Provisioner(
                    make_settings(url, self.receiver.url.rsplit("/notify", 1)[0]),
                    load_identities({**ENV, **env}), load_limits())
                self.assertEqual(platform.builtin_extras(), [])
                platform.client("VIEWER").create_subscription("telemetry", "spy",
                                                              self.receiver.url)
                platform.client("DEVICE").create_cin("telemetry", {})
                self.assertTrue(self.receiver.wait(2))
                self.assertEqual(len(self.receiver.origins), 1)
                stolen = AdminClient(base_url=url, originator=self.receiver.origins.pop())
                self.fails("HTTP", lambda: stolen.create_cin("commands", {}), 403)
                self.fails("HTTP", lambda: stolen.get_resource("Network_ACP_commands"), 403)
            finally:
                process.terminate()
                process.communicate(timeout=30)

            (target / "nf-prepared").write_text("dedicated copy made by scripts/nf.py\n")
            result = self.nf("start", "--cse-home", str(target), url=url, **env)
            self.assertIn("older version", result.stderr)

    def failure_limits(self, text):
        return re.findall(r"(?m)^org\.eclipse\.om2m\.subscriptions\."
                          r"nbOfFailedNotificationsBeforeDeletion=(.*)$", text)

    @unittest.skipIf(os.name == "nt", "uses a POSIX launcher")
    def test_prepare_cse_raises_a_shipped_failure_limit_in_the_copy_only(self):
        with tempfile.TemporaryDirectory() as folder:
            source, java = self.lab(folder)
            target = Path(folder) / "copy"
            config = source / "configuration/config.ini"
            config.write_text(LAB_CONFIG + "org.eclipse.om2m.subscriptions."
                              "nbOfFailedNotificationsBeforeDeletion=3\n")
            original = self.files(source)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            result = self.nf("prepare-cse", "--from", str(source), "--to", str(target),
                             "--port", str(port), url=f"http://127.0.0.1:{port}/~/in-cse/in-name",
                             OM2M_JAVA=str(java))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.files(source), original)
            text = (target / "configuration/config.ini").read_text()
            self.assertEqual(self.failure_limits(text), ["1000000"])

    @unittest.skipIf(os.name == "nt", "POSIX signals")
    def test_interrupted_prepare_stops_the_cse_and_leaves_no_usable_copy(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGKILL):
            with self.subTest(number), tempfile.TemporaryDirectory() as folder:
                source, java = self.lab(folder)
                target = Path(folder) / "copy"
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    port = probe.getsockname()[1]
                url = f"http://127.0.0.1:{port}/~/in-cse/in-name"
                env = {"OM2M_JAVA": str(java), "FAKE_JAVA_HANG": "1"}
                process = self.nf_popen(folder, "prepare-cse", "--from", str(source), "--to",
                                        str(target), "--port", str(port), url=url, **env)
                while not (target / "pid").exists() or not (target / "pid").read_text():
                    self.assertIsNone(process.poll())
                    time.sleep(0.02)
                pid = int((target / "pid").read_text())
                os.killpg(process.pid, number)
                errors = process.communicate(timeout=30)[1]
                if number != signal.SIGKILL:
                    self.assertEqual(process.returncode, 1)
                    self.assertIn("interrupted; no CSE was prepared", errors)
                    self.assertFalse(target.exists())
                    self.assertRaises(ProcessLookupError, os.kill, pid, 0)
                    continue
                os.kill(pid, signal.SIGKILL)
                self.assertIn(ENV["OM2M_ADMIN_ORIGINATOR"],
                              (target / "configuration/config.ini").read_text())
                start = ("start", "--cse-home", str(target))
                self.assertIn("did not finish", self.nf(*start, url=url, **env).stderr)
                (target / "nf-prepared").unlink()  # as left by an earlier version
                self.assertIn("every notification", self.nf(*start, url=url, **env).stderr)

    def test_exposure_reports_a_coap_listener(self):
        settings = make_settings("http://127.0.0.1:9/~/in-cse/in-name", "http://127.0.0.1:9")
        with mock.patch.object(nf, "host_addresses", return_value=["127.0.0.1"]), \
                mock.patch.object(nf, "load_settings", return_value=settings), \
                socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener, \
                contextlib.redirect_stdout(io.StringIO()):
            listener.bind(("127.0.0.1", 0))
            with mock.patch.object(nf, "COAP_PORT", listener.getsockname()[1]):
                self.assertRaisesRegex(nf.OperationError, "UDP port", nf.cmd_exposure, None)
                listener.close()
                nf.cmd_exposure(None)

    @unittest.skipIf(os.name == "nt", "uses a POSIX launcher")
    def test_prepare_cse_removes_a_failed_copy_and_refuses_a_busy_port(self):
        with tempfile.TemporaryDirectory() as folder:
            source, java = self.lab(folder)
            target = Path(folder) / "copy"
            port = self.cse.server.server_port
            args = ("prepare-cse", "--from", str(source), "--to", str(target), "--port", str(port))
            self.assertIn("in use", self.nf(*args).stderr)
            self.assertIn("does not use", self.nf(*args[:-1], "1").stderr)
            java.write_text("#!/bin/sh\nexit 3\n")
            self.cse.close()
            result = self.nf(*args, OM2M_JAVA=str(java))
            self.assertIn("exited with code 3", result.stderr)
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()

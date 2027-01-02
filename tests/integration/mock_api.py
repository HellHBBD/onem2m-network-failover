"""Development-only Dashboard mock. Times below are seconds on a monotonic clock.

Samples arrive once per second, for at most 660 samples per boot/reset/injection.
An injection takes effect on the next sample (within one second). TRANSIENT
affects just that sample. PERSISTENT, LINK_DOWN, ACK_DROP, ACK_NOTIFY_DROP and
EXECUTION_FAIL enter PENDING on the third consecutive bad A sample. State is
observed one second after COMMAND; SUCCESS or FAILED follows at COMMAND +2s.
ACK_DROP stays UNKNOWN after COMMAND +5s; ACK_NOTIFY_DROP goes UNKNOWN then
SUCCESS at COMMAND +7s. BOTH_BAD blocks on the third bad A sample. STALE_BACKUP
holds B's last measurement (or the first sample's B) and degrades A only once
B's age exceeds 3s. NORMAL and RECOVERY restore quality without failback.
FAULT_A/B/ALL and RECOVER_A/B/ALL change only the paths they name. The third
consecutive bad sample of the active path switches to the other path if that is
usable, in either direction, and blocks otherwise. A failed command is repeated
only after the path conditions change.

Boot presets: normal (default), empty (no samples), stale (one sample that ages
out after 3s),
not-ready (cold start), dependency-unavailable, and post-switch (PERSISTENT at
boot, then at boot +8s A recovers and B degrades, which switches back to A).
Error presets hold until restart. A successful reset always starts a normal run.

From the repository root, with requirements-dev.txt available:
  python tests/integration/mock_api.py --development --port 8765
  curl -i http://127.0.0.1:8765/api/status
  python -m unittest discover -s tests/integration -p test_mock_api.py

To enable reset and scenario POSTs, launch with TEST_MODE=true and a nonempty
local TEST_TOKEN. Send that token in X-Test-Token and use application/json.
"""

import argparse
from collections import deque
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
from threading import Lock
from time import monotonic_ns
from urllib.parse import parse_qs, urljoin
from uuid import uuid4


LOOPBACK = "127.0.0.1"
DASHBOARD = Path(__file__).resolve().parents[2] / "dashboard"
PRESETS = ("normal", "empty", "stale", "not-ready", "dependency-unavailable", "post-switch")
HISTORIES = {"/api/telemetry": "telemetry", "/api/events": "events"}
WRITES = ("/api/test/reset", "/api/test/scenario")
SAMPLE_BUDGET = 660
PATH_OPERATIONS = {f"{verb}_{name}": (verb == "FAULT", set(paths)) for verb in ("FAULT", "RECOVER")
                   for name, paths in (("A", "A"), ("B", "B"), ("ALL", "AB"))}
MAX_BODY = 4096


def _load_checker():
    # Local import by path works for both direct script and unittest discovery.
    path = Path(__file__).resolve().parents[1] / "contract" / "validate_fixtures.py"
    spec = spec_from_file_location("mock_fixture_checker", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Contract:
    def __init__(self):
        self.checker = c = _load_checker()
        self.api = c.load(c.CONTRACTS / "openapi.yaml")
        schemas = {urljoin(c.BASE, path.name): c.load(path) for path in c.SCHEMAS.glob("*.json")}
        registry = c.Registry().with_resources(
            (uri, c.Resource.from_contents(schema)) for uri, schema in schemas.items()
        )
        formats = c.FormatChecker()
        c.require("date-time" in formats.checkers, "date-time validator dependency missing")
        self.validators = {
            uri.rsplit("/", 1)[-1].removesuffix(".schema.json"): c.Draft202012Validator(
                {**schema, "$id": uri}, registry=registry, format_checker=formats
            )
            for uri, schema in schemas.items()
        }
        self.telemetry = c.load(c.FIXTURES / "telemetry.json")
        self.validate("telemetry", self.telemetry)
        reset = self.api["paths"][WRITES[0]]["post"]["requestBody"]
        self.reset_body = c.Draft202012Validator(reset["content"]["application/json"]["schema"])

    def validate(self, name, value):
        self.validators[name].validate(value)
        self.checker.semantics(name, value)

    def validate_response(self, path, method, status, value):
        response = self.api["paths"][path][method]["responses"][str(status)]
        if "$ref" in response:
            response = self.api["components"]["responses"][response["$ref"].rsplit("/", 1)[-1]]
        ref = response["content"]["application/json"]["schema"]["$ref"]
        self.validate(Path(ref).name.removesuffix(".schema.json"), value)

    def limit(self, path, query):
        schema = self.api["paths"][path]["get"]["parameters"][0]["schema"]
        values = parse_qs(query, keep_blank_values=True, max_num_fields=64).get("limit")
        if values is None:
            return schema["default"]
        if len(values) != 1 or re.fullmatch(r"[0-9]+", values[0]) is None:
            raise ValueError("expected one integer limit")
        digits = values[0].lstrip("0") or "0"
        if len(digits) > len(str(schema["maximum"])):
            raise ValueError("limit out of range")
        limit = int(digits)
        if not schema["minimum"] <= limit <= schema["maximum"]:
            raise ValueError("limit out of range")
        return limit


@lru_cache(maxsize=1)
def contract():
    return Contract()


class Timeline:
    """A bounded trace advanced on demand, independent of the number of polls."""

    def __init__(self, start, stamp, preset):
        self.stamp = stamp
        self.run_id = f"mock-{uuid4().hex}"
        self.telemetry = deque(maxlen=600)
        self.events = deque(maxlen=200)
        self.sequence = self.event_sequence = self.bad_samples = self.commands = 0
        self.bad = set()          # paths with abnormal quality
        self.command_id = self.frozen_b = self.hook = None
        self.retry_allowed = True
        self.blocked = False
        self.outcome = "IDLE"     # latest command's outcome, shown whenever not blocked
        self.actions = deque()
        self.status = {
            "run_id": self.run_id, "active_path": "A", "control_status": "IDLE",
            "last_command_id": None, "pending_command_id": None, "latest_telemetry": None,
            "state_timestamp": stamp(start), "updated_at": stamp(start),
        }
        self.next_sample = None
        self.post_switch_fault = start + 8000 if preset == "post-switch" else None
        self.apply("PERSISTENT" if preset == "post-switch" else "NORMAL", start)
        if preset == "empty":
            self.next_sample = None
        elif preset == "stale":
            self.sample(start)
            self.next_sample = None

    def apply(self, scenario, at):
        """Return whether a path operation changed anything; None for a scenario."""
        self.remaining = SAMPLE_BUDGET
        if self.next_sample is None:
            self.next_sample = at + 1000
        if scenario in PATH_OPERATIONS:
            faulty, paths = PATH_OPERATIONS[scenario]
            stale = "B" in paths and self.frozen_b is not None
            changed = stale or (paths - self.bad if faulty else paths & self.bad)
            self.bad = self.bad | paths if faulty else self.bad - paths
            if stale:
                self.frozen_b = None
            return bool(changed)
        self.scenario = scenario
        self.hook = scenario if scenario in {"EXECUTION_FAIL", "ACK_DROP", "ACK_NOTIFY_DROP"} else None
        self.bad = {"NORMAL": set(), "RECOVERY": set(), "STALE_BACKUP": set(),
                    "BOTH_BAD": {"A", "B"}}.get(scenario, {"A"})
        self.frozen_b = self.last_b if scenario == "STALE_BACKUP" and self.telemetry else None

    def event(self, at, kind, message, command_id=None):
        self.event_sequence += 1
        self.events.append({
            "run_id": self.run_id, "event_id": f"{self.run_id}-event-{self.event_sequence:06d}",
            "timestamp": self.stamp(at), "type": kind, "message": message, "command_id": command_id,
        })

    def start_command(self, at):
        active = self.status["active_path"]
        target = "B" if active == "A" else "A"
        self.commands += 1
        self.command_id = f"{self.run_id}-command" + (f"-{self.commands}" if self.commands > 1 else "")
        self.outcome, self.retry_allowed = "PENDING", False
        self.status.update(pending_command_id=self.command_id)
        self.event(at, "COMMAND", f"Switch {active} to {target}: issued", self.command_id)
        hook, self.hook = self.hook, None
        failed = hook == "EXECUTION_FAIL"
        self.actions.append((at + 1000, "state", active if failed else target))
        if hook in {"ACK_DROP", "ACK_NOTIFY_DROP"}:
            # Evidence at exactly 5s would still be on time.
            self.actions.append((at + 5001, "ack", "UNKNOWN"))
            if hook == "ACK_NOTIFY_DROP":
                self.actions.append((at + 7000, "ack", "SUCCESS"))
        else:
            self.actions.append((at + 2000, "ack", "FAILED" if failed else "SUCCESS"))

    def resolve(self, at, action, value):
        if action == "state":
            if value != self.status["active_path"]:
                self.status.update(active_path=value, last_command_id=self.command_id)
                self.bad_samples = 0
            self.status["state_timestamp"] = self.stamp(at)
            self.event(at, "STATE", f"Observed path {value}", self.command_id)
        else:
            late = self.outcome == "UNKNOWN" and value == "SUCCESS"
            message = {
                "UNKNOWN": "CONTROL_TIMEOUT: confirmation evidence missing",
                "SUCCESS": "SUCCESS: late confirmation via retained ACK and state" if late else "SUCCESS: ACK and state confirmed",
                "FAILED": f"FAILED: ACK and {self.status['active_path']} state confirmed",
            }[value]
            self.outcome = value
            self.status.update(control_status=value, pending_command_id=self.command_id if value == "UNKNOWN" else None)
            self.event(at, "ACK", message, self.command_id)
        self.status["updated_at"] = self.stamp(at)

    def sample(self, at):
        shape = contract().telemetry["paths"]
        self.last_sample_at = at
        if self.post_switch_fault is not None and at >= self.post_switch_fault:
            self.bad, self.post_switch_fault = {"B"}, None
        if self.scenario == "STALE_BACKUP" and self.frozen_b is None and not self.telemetry:
            self.frozen_b = at
        self.last_b = self.frozen_b if self.frozen_b is not None else at
        stale_b = at - self.last_b > 3000
        if stale_b:
            self.bad.add("A")
        active = self.status["active_path"]
        alternate = "B" if active == "A" else "A"

        def path(name, measured):
            is_bad = name in self.bad
            down = is_bad and name == "A" and self.scenario == "LINK_DOWN"
            return {**shape["A" if is_bad else "B"], "measured_at": self.stamp(measured),
                    "status": "DOWN" if down else "UP"}

        self.sequence += 1
        item = {
            "run_id": self.run_id, "event_id": f"{self.run_id}-sample-{self.sequence}",
            "sequence": self.sequence, "timestamp": self.stamp(at), "active_path": active,
            "paths": {"A": path("A", at), "B": path("B", self.last_b)},
        }
        self.telemetry.append(item)
        self.status.update(latest_telemetry=item, updated_at=item["timestamp"])
        self.bad_samples = 0 if active not in self.bad or (active == "B" and stale_b) else self.bad_samples + 1
        usable = alternate not in self.bad and not (alternate == "B" and stale_b)
        if not usable or active not in self.bad:
            self.retry_allowed = True
        if self.outcome not in {"PENDING", "UNKNOWN"}:
            confirmed = self.bad_samples >= 3
            if confirmed and not usable and not self.blocked:
                reason = "stale" if alternate == "B" and stale_b else "degraded"
                self.event(at, "ALARM", f"Switch blocked: path {alternate} is {reason}")
            self.blocked = confirmed and not usable
            if confirmed and usable and (self.outcome != "FAILED" or self.retry_allowed):
                self.start_command(at)
            self.status["control_status"] = "BLOCKED" if self.blocked else self.outcome
        if self.scenario == "TRANSIENT":
            self.scenario = "NORMAL"
            self.bad.discard("A")

    def advance(self, now):
        while True:
            if self.actions and (self.next_sample is None or self.actions[0][0] <= self.next_sample):
                if self.actions[0][0] > now:
                    break
                self.resolve(*self.actions.popleft())
            elif self.next_sample is not None and self.next_sample <= now:
                self.sample(self.next_sample)
                self.remaining -= 1
                self.next_sample = self.next_sample + 1000 if self.remaining else None
            else:
                break
        if self.next_sample is None and self.telemetry and now - self.last_sample_at > 3000:
            self.bad_samples = 0
            if self.blocked:
                self.blocked = False
                self.status.update(control_status=self.outcome, updated_at=self.stamp(self.last_sample_at + 3001))


class MockAPI:
    def __init__(self, *, test_mode=False, token=None, preset="normal", clock=None):
        self.test_mode = test_mode
        self.token = token.encode() if token else None
        self.clock = clock if clock is not None else lambda: monotonic_ns() // 1_000_000
        start = self.clock()
        origin = datetime.now(timezone.utc)

        def stamp(at):
            return (origin + timedelta(milliseconds=at - start)).isoformat(timespec="milliseconds").replace("+00:00", "Z")

        self.stamp = stamp
        self.unavailable = {"not-ready": "NOT_READY", "dependency-unavailable": "DEPENDENCY_UNAVAILABLE"}.get(preset)
        self.timeline = Timeline(start, stamp, preset)
        self.state_lock = Lock()
        self.operation = Lock()

    def read(self, path, limit):
        with self.state_lock:
            self.timeline.advance(self.clock())
            if path == "/api/status":
                return dict(self.timeline.status)
            items = list(getattr(self.timeline, HISTORIES[path]))
            if path == "/api/events":
                items.sort(key=lambda item: (item["timestamp"], item["event_id"]))
            return {"run_id": self.timeline.run_id, "items": items[-limit:]}

    def write(self, path, body):
        with self.state_lock:
            now = self.clock()
            if path == WRITES[0]:
                self.timeline = Timeline(now, self.stamp, "normal")
                return {"run_id": self.timeline.run_id, "ready": True}
            if body["run_id"] != self.timeline.run_id:
                return None
            self.timeline.advance(now)
            self.timeline.post_switch_fault = None
            changed = self.timeline.apply(body["scenario"], now)
            extra = {} if changed is None else {"changed": changed}
            return {**body, "applied_at": self.stamp(now), **extra}


class MockServer(ThreadingHTTPServer):
    def __init__(self, port, api, dashboard=DASHBOARD):
        contract()  # Check local contract dependencies before opening the socket.
        self.api = api
        self.dashboard = dashboard.resolve()
        super().__init__((LOOPBACK, port), Handler)


def strict_json(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON field")
    return obj


def invalid_constant(_):
    raise ValueError("non-JSON numeric constant")


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass  # Do not log request contents, headers, or arbitrary request targets.

    def send_payload(self, status, data, content_type, *, api=False, allow=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if api:
            self.send_header("X-Dashboard-Mock", "true")
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def reply(self, status, value, *, operation=None, allow=None):
        if operation:
            contract().validate_response(*operation, status, value)
        else:
            contract().validate("error", value)
        self.send_payload(status, json.dumps(value, allow_nan=False).encode(), "application/json", api=True, allow=allow)

    def error(self, status, code, message, **kwargs):
        self.reply(status, {"error": {"code": code, "message": message}}, **kwargs)

    def unavailable(self, operation):
        code = self.server.api.unavailable
        if code:
            self.error(503, code, "Mock dependency unavailable" if code == "DEPENDENCY_UNAVAILABLE"
                       else "Mock run is not ready", operation=operation)
        return bool(code)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path != "/api/status" and path not in HISTORIES:
            if path == "/api" or path.startswith("/api/"):
                return self.unsupported_method(path)
            return self.asset(path)
        operation = (path, "get")
        try:
            limit = contract().limit(path, query) if path in HISTORIES else None
        except ValueError:
            return self.error(400, "INVALID_REQUEST", "Invalid history limit", operation=operation)
        if not self.unavailable(operation):
            self.reply(200, self.server.api.read(path, limit), operation=operation)

    def read_body(self, path):
        lengths = self.headers.get_all("Content-Length", [])
        types = self.headers.get_all("Content-Type", [])
        if (len(types) != 1 or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding") is not None
                or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
                or not 1 <= int(lengths[0]) <= MAX_BODY):
            raise ValueError("expected a bounded application/json body")
        length = int(lengths[0])
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("incomplete body")
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=strict_json, parse_constant=invalid_constant)
        if path == WRITES[0]:
            contract().reset_body.validate(body)
        else:
            contract().validate("scenario-request", body)
        return body

    def do_POST(self):
        path = self.path.partition("?")[0]
        if path not in WRITES:
            return self.unsupported_method(path)
        operation = (path, "post")
        api = self.server.api
        if not api.test_mode:
            return self.error(403, "TEST_DISABLED", "Mock test mode is disabled", operation=operation)
        tokens = self.headers.get_all("X-Test-Token", [])
        if len(tokens) != 1 or not api.token or not hmac.compare_digest(tokens[0].encode(), api.token):
            return self.error(401, "UNAUTHORIZED", "Missing or invalid test token", operation=operation)
        try:
            body = self.read_body(path)
        except (ValueError, RecursionError, TimeoutError, contract().checker.ValidationError):
            return self.error(400, "INVALID_REQUEST", "Invalid JSON request body", operation=operation)
        if not api.operation.acquire(blocking=False):
            return self.error(409, "CONFLICT", "Another test operation is in progress", operation=operation)
        try:
            if self.unavailable(operation):
                return
            value = api.write(path, body)
        finally:
            api.operation.release()
        if value is None:
            return self.error(409, "CONFLICT", "Run ID does not match current run", operation=operation)
        self.reply(200, value, operation=operation)

    def unsupported_method(self, path):
        if path in contract().api["paths"]:
            allow = next(iter(contract().api["paths"][path])).upper()
            self.error(405, "METHOD_NOT_ALLOWED", f"Use {allow}", allow=allow)
        elif path == "/api" or path.startswith("/api/"):
            self.error(404, "NOT_FOUND", "Unknown API route")
        else:
            super().send_error(404)

    def send_error(self, code, message=None, explain=None):
        # Keep the mock marker on API protocol errors as well as routed replies.
        path = getattr(self, "path", "").partition("?")[0]
        if path == "/api" or path.startswith("/api/"):
            if code == 501:
                return self.unsupported_method(path)
            return self.error(code, "INVALID_REQUEST", "Invalid HTTP request")
        super().send_error(code, message, explain)

    def asset(self, path):
        if path in {"/", "/index.html"}:
            name, mime = "index.html", "text/html; charset=utf-8"
        elif path == "/dashboard.css":
            name, mime = "dashboard.css", "text/css; charset=utf-8"
        elif re.fullmatch(r"/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.mjs", path):
            name, mime = path[1:], "text/javascript; charset=utf-8"
        else:
            return self.send_error(404)
        try:
            file = (self.server.dashboard / name).resolve()
            if file.parent != self.server.dashboard or file.name != name or not file.is_file():
                return self.send_error(404)
            data = file.read_bytes()
        except (OSError, RuntimeError):
            return self.send_error(404)
        if name == "index.html":
            data = data.replace(b"<!-- dashboard-mode -->", b'<meta name="dashboard-mode" content="mock">')
        self.send_payload(200, data, mime)


def main(argv=None):
    description, timings = __doc__.split("\n\n", 1)
    parser = argparse.ArgumentParser(description=description, epilog=timings, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--development", required=True, action="store_true", help="explicitly enable this local mock")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--preset", choices=PRESETS, default="normal")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    enabled = os.environ.get("TEST_MODE") == "true"
    token = os.environ.get("TEST_TOKEN")
    if enabled and not token:
        parser.error("TEST_MODE=true requires a nonempty TEST_TOKEN")
    try:
        contract()
    except ModuleNotFoundError as exc:
        parser.error(f"install requirements-dev.txt ({exc})")
    with MockServer(args.port, MockAPI(test_mode=enabled, token=token, preset=args.preset)) as server:
        print(f"Dashboard mock: http://{LOOPBACK}:{server.server_port}/ (preset: {args.preset})", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

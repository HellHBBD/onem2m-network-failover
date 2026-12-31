"""Device HTTP interface and background loops (CONTRACT §8).

Routes
  GET  /healthz                    local status only
  POST /notify/commands            CSE notification callback (hint only)
  POST /internal/run/prepare       X-Internal-Token
  POST /internal/run/resume        X-Internal-Token
  POST /internal/run/pause         X-Internal-Token
  POST /internal/test/scenario     X-Internal-Token, TEST_MODE=true
"""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
import threading

from . import errors, notifications

log = logging.getLogger("device_agent.server")
MAX_BODY = 64 * 1024


def _token_ok(expected, supplied) -> bool:
    return bool(expected) and supplied is not None and hmac.compare_digest(
        expected.encode("utf-8"), supplied.encode("utf-8"))


class DeviceRuntime:
    """Owns the background threads: telemetry timer, peer probe and command-hint worker."""

    def __init__(self, agent):
        self.agent = agent
        self._stop = threading.Event()
        self._hint = threading.Event()
        self._threads = []

    def hint_commands(self) -> None:
        self._hint.set()   # coalesces duplicate hints

    def start(self) -> None:
        for target, name in ((self._telemetry_loop, "telemetry"), (self._peer_loop, "peer"),
                             (self._command_loop, "commands")):
            t = threading.Thread(target=target, name=f"device-{name}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        self._hint.set()

    def _every(self, interval_ms: int, fn) -> None:
        clock = self.agent.clock
        next_at = clock.mono_ms()
        while not self._stop.is_set():
            try:
                fn()
            except Exception:
                log.exception("%s failed", fn.__name__)
            next_at += interval_ms
            delay = next_at - clock.mono_ms()
            if delay < 0:                       # overran: skip missed ticks, keep cadence
                next_at = clock.mono_ms()
                delay = 0
            self._stop.wait(delay / 1000)

    def _telemetry_loop(self):
        self._every(self.agent.settings.telemetry_interval_ms, self.agent.telemetry_tick)

    def _peer_loop(self):
        self._every(1000, self.agent.peer_tick)

    def _command_loop(self):
        while not self._stop.is_set():
            self._hint.wait()
            self._hint.clear()
            if self._stop.is_set():
                break
            try:
                self.agent.process_commands()
            except Exception:
                log.exception("command processing failed")


def make_handler(runtime: DeviceRuntime):
    agent = runtime.agent
    settings = agent.settings

    class Handler(BaseHTTPRequestHandler):
        server_version = "DeviceAgent"
        sys_version = ""
        timeout = 10  # seconds without data before a stalled client is dropped

        def log_message(self, fmt, *args):  # route through logging, never log headers
            # Also called before command or path exists: for a request line that is malformed or never completed.
            log.debug("%s %s", getattr(self, "command", None), getattr(self, "path", "(malformed request)"))

        def _send(self, status: int, body=None):
            data = b"" if body is None else json.dumps(body).encode("utf-8")
            self.send_response(status)
            if body is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _raw_body(self) -> bytes:
            values = self.headers.get_all("Content-Length") or ["0"]
            if len(values) != 1 or not re.fullmatch(r"[0-9]{1,18}", values[0]):
                raise errors.invalid("invalid Content-Length")
            length = int(values[0])
            if length > MAX_BODY:
                raise errors.invalid("body too large")
            try:
                raw = self.rfile.read(length)
            except OSError:  # stalled or reset
                raw = b""
            if len(raw) != length:  # never act on part of a request
                raise errors.invalid("incomplete body")
            return raw

        def _json_body(self, raw: bytes):
            try:
                return json.loads(raw.decode("utf-8")) if raw else None
            except (ValueError, RecursionError):  # not UTF-8 or JSON, a huge number, or nested too deeply
                raise errors.invalid("body must be JSON")

        def do_GET(self):
            if self.path == "/healthz":
                self._send(200, agent.healthz())
            else:
                self._send(404, {"error": {"code": "NOT_FOUND", "message": "unknown route"}})

        def do_POST(self):
            try:
                raw = self._raw_body()
                if self.path == "/notify/commands":
                    self._notify(raw)
                    return
                if self.path.startswith("/internal/"):
                    self._internal(raw)
                    return
                self._send(404, {"error": {"code": "NOT_FOUND", "message": "unknown route"}})
            except errors.ApiError as exc:
                self._send(exc.status, exc.body())
            except Exception:
                log.exception("unhandled error on %s", self.path)
                self._send(500, {"error": {"code": "INTERNAL", "message": "internal error"}})

        def _notify(self, raw: bytes):
            try:
                kind = notifications.classify(raw)
            except ValueError as exc:
                log.warning("rejected callback %s: %s", self.path, exc)
                self._send(400)
                return
            if kind == notifications.EVENT:
                runtime.hint_commands()
            self._send(200)

        def _internal(self, raw: bytes):
            if not _token_ok(settings.internal_token, self.headers.get("X-Internal-Token")):
                log.warning("rejected %s: missing or invalid X-Internal-Token", self.path)
                raise errors.unauthorized()
            body = self._json_body(raw)
            if self.path == "/internal/test/scenario":
                if not settings.test_mode:
                    raise errors.test_disabled()
                self._send(200, agent.apply_scenario(body))
                return
            if self.path == "/internal/run/pause":
                if body != {}:
                    raise errors.invalid("body must be {}")
                self._send(200, agent.pause())
                return
            if self.path in ("/internal/run/prepare", "/internal/run/resume"):
                run_id = body.get("run_id") if isinstance(body, dict) and set(body) == {"run_id"} else None
                if not isinstance(run_id, str) or not 1 <= len(run_id) <= 128:
                    raise errors.invalid("body must be {\"run_id\": \"...\"}")
                fn = agent.prepare if self.path.endswith("prepare") else agent.resume
                self._send(200, fn(run_id))
                return
            self._send(404, {"error": {"code": "NOT_FOUND", "message": "unknown route"}})

    return Handler


def serve(runtime: DeviceRuntime, host: str, port: int) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), make_handler(runtime))
    httpd.daemon_threads = True
    return httpd

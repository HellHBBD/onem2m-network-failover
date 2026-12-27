#!/usr/bin/env python3
"""Classroom demo: container entry point and helpers. Usage: demo serve|ready|fault|reset"""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]

import nf  # noqa: E402

CONTROLLER = ("127.0.0.1", 1880)  # the defaults in config/settings.example.json
FORWARD_PORT = 8000
# Everything the Dashboard requests. The Controller's port also serves the unauthenticated CSE
# callbacks, the Test API and the lifecycle API, so no other path or method is passed on.
ALLOWED = {"/", "/index.html", "/dashboard.css", "/dashboard.mjs", "/api.mjs",
           "/api/status", "/api/telemetry", "/api/events"}


class Forwarder(BaseHTTPRequestHandler):
    server_version = "DemoForwarder"
    sys_version = ""
    timeout = 10  # drop idle or slow clients

    def log_message(self, *args):
        pass

    def do_GET(self):
        # Only local names, so that a web page cannot reach the port through DNS rebinding.
        host = self.headers.get("Host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost") or self.path.split("?", 1)[0] not in ALLOWED:
            self.send_error(404)
            return
        upstream = http.client.HTTPConnection(*CONTROLLER, timeout=5)
        try:
            upstream.request("GET", self.path)
            response = upstream.getresponse()
            body = response.read()
        except (OSError, http.client.HTTPException, ValueError):
            self.send_error(502)
            return
        finally:
            upstream.close()
        self.send_response(response.status)
        for name in ("Content-Type", "Cache-Control"):
            if response.getheader(name):
                self.send_header(name, response.getheader(name))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve() -> int:
    # nf.py handles signals while it runs; this covers the moments in between.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    os.chdir(ROOT)
    # A restarted container starts clean as well: new identities, tokens and CSE database.
    for path in (ROOT / "runtime" / "om2m", ROOT / "runtime" / "platform",
                 ROOT / "runtime" / "measurements", ROOT / "runtime" / "logs"):
        shutil.rmtree(path, ignore_errors=True)
    nf.DEFAULT_ENV.unlink(missing_ok=True)
    os.environ["TEST_MODE"] = "true"  # the demo fault and reset use the Test API
    steps = (["env"],
             ["prepare-cse", "--from", "/opt/om2m/in-cse"],
             ["start", "--cse-home", "runtime/om2m", "--device-cmd", "python -m device_agent",
              "--controller-cmd", "node-red --settings controller/settings.js",
              "--timeout", "180"])
    server = ThreadingHTTPServer(("0.0.0.0", FORWARD_PORT), Forwarder)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for step in steps:
        code = nf.main(step)
        if code:
            return code
    return 0


def request(method: str, path: str, body=None, token: str = ""):
    """Return (status, JSON body) from the Controller, or (0, {}) while it is not there."""
    connection = http.client.HTTPConnection(*CONTROLLER, timeout=30)
    headers = {"Content-Type": "application/json", "X-Test-Token": token} if token else {}
    try:
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b"{}")
    except (OSError, http.client.HTTPException, ValueError):
        return 0, {}
    finally:
        connection.close()


def wait_status(accept, timeout: float):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        status, body = request("GET", "/api/status")
        if status == 200 and accept(body):
            return body
        time.sleep(0.5)
    return None


def show(status: dict) -> None:
    print(f"run={status['run_id']} active_path={status['active_path']} "
          f"control={status['control_status']}")


def test_token() -> str:
    values = {}
    nf.load_env_file(nf.DEFAULT_ENV, values)
    return values["TEST_TOKEN"]  # stays inside the container and is never printed


def ready() -> int:
    status = wait_status(lambda s: s["active_path"] and s["latest_telemetry"], 180)
    if not status:
        print("not ready after 180 s; see the container log: logs om2m-demo", file=sys.stderr)
        return 1
    print("READY")
    show(status)
    return 0


def fault() -> int:
    status = wait_status(lambda s: True, 1)
    if not status or status["active_path"] != "A" or status["control_status"] != "IDLE":
        print("not in the normal state; run: demo ready, or demo reset", file=sys.stderr)
        return 1
    code, body = request("POST", "/api/test/scenario",
                         {"run_id": status["run_id"], "scenario": "PERSISTENT"}, test_token())
    if code != 200:
        print(f"fault was not accepted (HTTP {code} {body})", file=sys.stderr)
        return 1
    print("fault injected on path A")
    status = wait_status(lambda s: s["control_status"] in ("SUCCESS", "FAILED", "UNKNOWN"), 30)
    if not status:
        print("no result after 30 s", file=sys.stderr)
        return 1
    show(status)
    return 0 if status["control_status"] == "SUCCESS" else 1


def reset() -> int:
    code, body = request("POST", "/api/test/reset", {}, test_token())
    if code != 200:
        print(f"reset failed (HTTP {code} {body}); stop the demo and start it again",
              file=sys.stderr)
        return 1
    return ready()


if __name__ == "__main__":
    commands = {"serve": serve, "ready": ready, "fault": fault, "reset": reset}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    sys.exit(commands[sys.argv[1]]())

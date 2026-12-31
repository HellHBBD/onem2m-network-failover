"""Run the release launcher against test-only Podman output and a real Windows listener."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest


START = Path(__file__).resolve().parents[3] / "container/release/windows/start.ps1"
RUN = "run-01234567-1234-1234-1234-0123456789ab"
CONTAINER_ID = "a" * 64
PORT = 1880

# Starts no real containers. The marker lets the HTTP fixture bind only after
# the launcher's second port check, simulating a competing Windows endpoint.
PODMAN = """\
from pathlib import Path
import sys

args = sys.argv[1:]
with Path("calls").open("a") as log:
    print(" ".join(args), file=log)
if args[:2] == ["image", "exists"]:
    sys.exit(int(not Path("image-present").exists()))
if args[:2] == ["container", "exists"]:
    sys.exit(1)
if args[:2] == ["container", "inspect"]:
    if args[3] == "{{.State.StartedAt}}":
        print("generation")
    elif args[3] == "{{.State.Status}}|{{.State.StartedAt}}":
        print("running|generation")
    else:
        sys.exit(2)
if args[0] == "run":
    print("a" * 64)
if args[0] == "exec":
    import time
    for _ in range(100):
        if Path("http-ready").exists():
            break
        time.sleep(0.05)
    else:
        sys.exit(4)
    print("READY")
    print("Run     : run-01234567-1234-1234-1234-0123456789ab")
"""


class ExclusiveServer(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


@contextmanager
def listener(code, content_type, body, paths):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # A browser left open by a preceding live run may still poll this port.
            if self.headers.get("User-Agent"):
                try:
                    self.send_error(503)
                except ConnectionError:
                    pass
                return
            paths.append((self.path, self.headers.get("Authorization"), self.headers.get("X-Test-Token")))
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if code == 302:
                self.send_header("Location", "/unexpected-redirect-target")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ExclusiveServer(("127.0.0.1", PORT), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


@unittest.skipUnless(os.name == "nt", "requires the Windows TCP stack and PowerShell")
class WindowsLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shells = [path for name in ("powershell.exe", "pwsh.exe") if (path := shutil.which(name))]
        if not cls.shells:
            raise unittest.SkipTest("no PowerShell executable")

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory(prefix="demo launcher "))
        self.root = Path(scratch)
        windows = self.root / "windows"
        windows.mkdir()
        self.starter = windows / START.name
        shutil.copyfile(START, self.starter)
        (self.root / "podman.py").write_text(PODMAN, encoding="ascii")
        executable = sys.executable.replace("'", "''")
        (self.root / "podman.ps1").write_text(
            f"& '{executable}' (Join-Path $PSScriptRoot 'podman.py') @args\n", encoding="utf-8-sig"
        )
        self.env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]

    @contextmanager
    def launch(self, shell):
        with subprocess.Popen([shell, "-NoProfile", "-File", str(self.starter)], cwd=self.root,
                              env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace") as process:
            try:
                yield process
            finally:
                if process.poll() is None:
                    process.kill()

    def assert_failed(self, process, message):
        stdout, stderr = process.communicate(timeout=25)
        self.assertEqual(process.returncode, 1, stdout + stderr)
        self.assertIn(message, stderr)
        self.assertNotIn("Demo ready.", stdout)
        return (self.root / "calls").read_text().splitlines()

    def test_occupied_port_leaves_listener_and_containers_untouched(self):
        for shell in self.shells:
            with self.subTest(shell=shell), listener(200, "text/plain", b"occupied", []), self.launch(shell) as proc:
                calls = self.assert_failed(proc, "1880 cannot be bound")
                self.assertFalse(any(call.startswith(("run ", "start ", "stop ")) for call in calls))

    def test_missing_or_corrupt_archive_exits_nonzero_before_loading(self):
        for shell in self.shells:
            for message in ("Could not checksum", "SHA-256 mismatch"):
                with self.subTest(shell=shell, error=message), self.launch(shell) as proc:
                    calls = self.assert_failed(proc, message)
                    self.assertFalse(any(call.startswith(("load ", "run ", "stop ")) for call in calls))
                archive = self.root / "om2m-failover-demo-v5-amd64.tar.gz"
                if archive.exists():
                    archive.unlink()
                else:
                    archive.write_bytes(b"invalid archive")

    def test_rejects_unexpected_dashboard_and_stops_only_owned_container(self):
        wrong = "run-abcdefab-1234-1234-1234-0123456789ab"
        for shell in self.shells:
            for code, media, body, expected in (
                (200, "text/plain", b"unrelated process", "unexpected content type"),
                (200, "application/json", b"{ broken", "invalid JSON"),
                (200, "application/json",
                 json.dumps({"run_id": wrong, "active_path": "A", "latest_telemetry": {"run_id": wrong}}).encode(),
                 "ready container's Run ID"),
                (200, "application/json",
                 json.dumps({"run_id": RUN, "active_path": "A", "latest_telemetry": {"run_id": wrong}}).encode(),
                 "ready container's Run ID"),
                (302, "text/plain", b"", "unexpected HTTP 302"),
            ):
                with self.subTest(shell=shell, code=code, body=body):
                    (self.root / "image-present").touch()
                    (self.root / "calls").unlink(missing_ok=True)
                    ready = self.root / "http-ready"
                    ready.unlink(missing_ok=True)
                    paths = []
                    with self.launch(shell) as proc:
                        deadline = time.monotonic() + 12
                        while time.monotonic() < deadline and proc.poll() is None:
                            trace = self.root / "calls"
                            if trace.exists() and "\nexec " in trace.read_text():
                                break
                            time.sleep(0.05)
                        else:
                            self.fail("launcher did not reach container-side readiness")
                        with listener(code, media, body, paths):
                            ready.touch()
                            calls = self.assert_failed(proc, expected)
                    self.assertEqual(paths, [("/api/status", None, None)])
                    self.assertEqual([call for call in calls if call.startswith("stop ")],
                                     [f"stop --time 60 {CONTAINER_ID}"])

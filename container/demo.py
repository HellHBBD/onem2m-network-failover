#!/usr/bin/env python3
"""Classroom demo v5: container entry point and helpers.

Usage: demo serve | ready | status | resources | evidence | reset
       demo fault A|B|ALL
       demo recover A|B|ALL

Exit codes: 0 done, 1 not possible, 2 wrong usage, 3 the expected result was not reached.
"""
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
from device_agent.clock import parse_iso_ms  # noqa: E402
from device_agent.payloads import OTHER_PATH, path_healthy  # noqa: E402
from om2m.admin import Provisioner  # noqa: E402
from om2m.client import CONTAINERS, OM2MError, children, unwrap  # noqa: E402
from om2m.settings import load_identities, load_limits, load_settings  # noqa: E402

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


def error(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


def environment() -> dict:
    values = {}
    nf.load_env_file(nf.DEFAULT_ENV, values)
    return values  # stays inside the container and is never printed


def test_token() -> str:
    return environment()["TEST_TOKEN"]


def platform() -> Provisioner:
    env = environment()
    return Provisioner(load_settings(env), load_identities(env), load_limits())


def usable(sample: dict, now_ms: int) -> dict:
    """Which paths of a sample are healthy and fresh, by the thresholds of the contract."""
    s = json.loads((ROOT / "config" / "settings.example.json").read_text(encoding="utf-8"))
    return {name: path_healthy(path, now_ms, latency_ms=s["latency_threshold_ms"],
                               loss_pct=s["packet_loss_threshold_pct"], freshness_ms=s["freshness_ms"])
            for name, path in sample["paths"].items()}


def show(status: dict) -> None:
    sample = status["latest_telemetry"]
    good = usable(sample, int(time.time() * 1000)) if sample else {}
    for name in "AB":
        quality = "no data" if not sample else "healthy" if good[name] else "ABNORMAL"
        print(f"Path {name}  : {quality}{'  <- active' if name == status['active_path'] else ''}")
    print(f"Control : {status['control_status']}")
    print(f"Run     : {status['run_id']}")
    print(f"Command : {status['last_command_id'] or 'none applied'}")


def ready() -> int:
    status = wait_status(lambda s: s["active_path"] and s["latest_telemetry"], 180)
    if not status:
        return error("not ready after 180 s; see the container log")
    print("READY")
    show(status)
    return 0


def show_status() -> int:
    status = wait_status(lambda s: s["active_path"] and s["latest_telemetry"], 3)
    if not status:
        return error("the demo is not ready")
    show(status)
    return 0


def settled(status: dict, applied_ms: int, now_ms: int) -> bool:
    """Whether the Controller has finished reacting to a quality change made at applied_ms."""
    sample = status["latest_telemetry"]
    if not sample or parse_iso_ms(sample["timestamp"]) <= applied_ms:
        return False
    control, active = status["control_status"], status["active_path"]
    if control == "UNKNOWN":
        return True
    good = usable(sample, now_ms)
    if good[active]:
        return control not in ("PENDING", "BLOCKED")
    if good[OTHER_PATH[active]]:  # a switch is still to come, unless it failed for good
        return control == "FAILED" and failure_is_final(status["run_id"])
    return control == "BLOCKED"


def failure_is_final(run_id: str) -> bool:
    """Whether the newest command failed and the Controller will not send another one as things are.

    FAILED stays visible until the next command. After a failure the Controller sends one only if a
    sample since then had a healthy active path or an unusable other path (CONTRACT section 4.3).
    """
    answers = [request("GET", path) for path in ("/api/events?limit=200", "/api/telemetry?limit=600")]
    if any(code != 200 or body["run_id"] != run_id for code, body in answers):
        return False
    events, samples = (body["items"] for _, body in answers)
    commands = [e for e in events if e["type"] == "COMMAND"]
    if not commands or not any(e["type"] == "ACK" and e["command_id"] == commands[-1]["command_id"]
                               and e["message"].startswith("CONTROL_RESULT: FAILED") for e in events):
        return False
    sent = parse_iso_ms(commands[-1]["timestamp"])
    for sample in samples:
        at = parse_iso_ms(sample["timestamp"])
        if at > sent:
            good, active = usable(sample, at), sample["active_path"]
            if good[active] or not good[OTHER_PATH[active]]:
                return False
    return True


def change_quality(verb: str, target: str) -> int:
    before = wait_status(lambda s: s["active_path"], 3)
    if not before:
        return error("the demo is not ready")
    code, body = request("POST", "/api/test/scenario",
                         {"run_id": before["run_id"], "scenario": f"{verb}_{target}"}, test_token())
    if code != 200:
        detail = body.get("error", {}).get("message", "no answer")
        return error(f"the request was not accepted (HTTP {code}: {detail})")
    where = "both paths" if target == "ALL" else f"path {target}"
    done = "Fault injected on" if verb == "FAULT" else "Recovered"
    if not body["changed"]:
        quality = "abnormal" if verb == "FAULT" else "healthy"
        print(f"No change: {where} already {quality}.")
    else:
        print(f"{done} {where}. Waiting for the reaction...")
    applied = parse_iso_ms(body["applied_at"])
    status = wait_status(lambda s: s["run_id"] != before["run_id"]
                         or settled(s, applied, int(time.time() * 1000)), 30)
    if not status:
        print("The system did not settle within 30 s. Current status:", file=sys.stderr)
        show_status()
        return 3
    show(status)
    if status["run_id"] != before["run_id"]:
        return error("the run was replaced by another reset")
    if (status["control_status"] == "FAILED"
            and usable(status["latest_telemetry"], int(time.time() * 1000))[status["active_path"]]):
        print("No switch is needed. FAILED is the result of an earlier command.")
        return 0
    if status["control_status"] in ("UNKNOWN", "FAILED"):
        print({"UNKNOWN": "A command is unresolved, so no further switch is allowed. Use reset.",
               "FAILED": "The latest switch command failed."}[status["control_status"]], file=sys.stderr)
        return 3
    return 0


def reset() -> int:
    code, body = request("POST", "/api/test/reset", {}, test_token())
    if code != 200:
        detail = body.get("error", {}).get("message", "no answer")
        return error(f"reset failed (HTTP {code}: {detail}); stop the demo and start it again")
    return ready()


def heading(title: str) -> None:
    print("=" * 64)
    print(title)
    print("=" * 64)


def resources() -> int:
    """Read the oneM2M Resource Tree from the CSE. Nothing is written."""
    p = platform()
    counts = {"AE": 0, "CNT": 0, "SUB": 0, "ACP": 0}
    heading("Eclipse OM2M - Live Resource Tree")
    print("[CSE] " + unwrap(p.admin.get_resource(""), "cb")["rn"])
    for name in p.aes.values():
        print("  [AE] " + unwrap(p.admin.get_resource(name), "ae")["rn"])
        counts["AE"] += 1
        for path in (p.path(c) for c in CONTAINERS if p.path(c).startswith(name + "/")):
            cnt = unwrap(p.admin.tree(path), "cnt")
            print(f"    [CNT] {cnt['rn']}  (CIN={len(children(cnt, 'cin'))}, mni={cnt.get('mni', 'N/A')})")
            counts["CNT"] += 1
            for sub in children(cnt, "sub"):
                print("      [SUB] " + sub["rn"])
                counts["SUB"] += 1
    print("Access Control Policies")
    for container in CONTAINERS:
        print("  [ACP] " + unwrap(p.admin.get_resource("Network_ACP_" + container), "acp")["rn"])
        counts["ACP"] += 1
    print("-" * 64)
    print("Project resources: " + ", ".join(f"{kind}={n}" for kind, n in counts.items()))
    print("Source: live CSE RETRIEVE operations")
    return 0


def judge(command: dict, acks: list, states: list) -> tuple:
    """Return (result, ACK record, State record) for one command from the CSE's own records.

    The rules are those of CONTRACT section 9: same Run ID and Command ID, and a State between
    the command and its ACK that agrees with the reported outcome.
    """
    cmd = command["payload"]
    mine = [r for r in acks if (r["payload"].get("run_id"), r["payload"].get("command_id"))
            == (cmd["run_id"], cmd["command_id"])]
    if not mine:
        return "UNKNOWN", None, None
    ack = mine[-1]  # the oldest; a resend repeats the same payload
    if any(r["payload"] != ack["payload"] for r in mine):
        return "CONFLICT", ack, None
    success = ack["payload"]["status"] == "SUCCESS"
    path = cmd["target_path"] if success else cmd["from_path"]
    first, last = parse_iso_ms(cmd["issued_at"]), parse_iso_ms(ack["payload"]["timestamp"])
    for record in states:
        s = record["payload"]
        if (s["run_id"] == cmd["run_id"] and s["active_path"] == path == ack["payload"]["active_path"]
                and (s["last_command_id"] == cmd["command_id"]) == success
                and first <= parse_iso_ms(s["timestamp"]) <= last):
            return ack["payload"]["status"], ack, record
    return "UNKNOWN", ack, None


def check(label: str, passed) -> bool:
    print(f"{label:<34}{'PASS' if passed else 'FAIL'}")
    return bool(passed)


def evidence() -> int:
    """Match the latest command of this run, in either direction, with its ACK and State in the CSE."""
    status = wait_status(lambda s: s["active_path"] and s["control_status"] != "PENDING", 8)
    if not status:
        return error("the demo is not ready, or a command is still pending")
    cse = platform().client("CONTROLLER")  # the least privileged role that may read all three
    acks, states = cse.list_cins("acknowledgements"), cse.list_cins("state")
    commands = [r for r in cse.list_cins("commands") if r["payload"].get("run_id") == status["run_id"]]
    commands.sort(key=lambda r: parse_iso_ms(r["payload"]["issued_at"]))
    heading("oneM2M - Live Control Evidence")
    print(f"Run ID     : {status['run_id']}")
    if not commands:
        print("No switch command was issued in this run.")
        return 3
    results = [judge(r, acks, states) for r in commands]
    command, (result, ack, state) = commands[-1], results[-1]
    cmd = command["payload"]
    print(f"\n[COMMAND]  {command['resource_name']}")
    print(f"Command ID : {cmd['command_id']}")
    print(f"Direction  : {cmd['from_path']} -> {cmd['target_path']}")
    print(f"Issued at  : {cmd['issued_at']}")
    print(f"\n[STATE]    {state['resource_name'] if state else 'no matching State'}")
    if state:
        print(f"Command ID : {state['payload']['last_command_id']}")
        print(f"Path       : {state['payload']['active_path']}")
        print(f"Timestamp  : {state['payload']['timestamp']}")
    print(f"\n[ACK]      {ack['resource_name'] if ack else 'no matching ACK'}")
    if ack:
        print(f"Command ID : {ack['payload']['command_id']}")
        print(f"Result     : {ack['payload']['status']}")
        print(f"Timestamp  : {ack['payload']['timestamp']}")
    print("\n" + "-" * 64)
    # judge() accepts only an ACK and a State of this run and command, in time order.
    verified = all([
        check("ACK of this run and command", ack),
        check("ACK SUCCESS", result == "SUCCESS"),
        check("State matches command, path, time", result == "SUCCESS" and state),
        check("Controller agrees", status["control_status"] != "UNKNOWN" and cmd["command_id"]
              == status["last_command_id"] and cmd["target_path"] == status["active_path"]),
    ])
    print(f"Evidence: {'CONSISTENT' if verified else 'NOT CONFIRMED'}")
    print(f"\nCommands in this run: {len(commands)}")
    for number, (record, row) in enumerate(zip(commands, results), 1):
        p = record["payload"]
        print(f"  {number}. {p['from_path']} -> {p['target_path']}  {row[0]}  {p['command_id']}")
    return 0 if verified else 3


def main(arguments: list) -> int:
    plain = {"serve": serve, "ready": ready, "status": show_status, "resources": resources,
             "evidence": evidence, "reset": reset}
    if len(arguments) == 1 and arguments[0] in plain:
        try:
            return plain[arguments[0]]()
        except OM2MError as exc:
            return error(f"the CSE could not be read ({exc.kind})")
    if len(arguments) == 2 and arguments[0] in ("fault", "recover") and arguments[1].upper() in ("A", "B", "ALL"):
        return change_quality(arguments[0].upper(), arguments[1].upper())
    if arguments[:1] in (["fault"], ["recover"]):
        print(f"Usage: demo {arguments[0]} A|B|ALL", file=sys.stderr)
    else:
        print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

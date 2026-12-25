"""Measure what the selected CSE really supports, using temporary resources only."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from typing import Callable, List
import uuid

from om2m.admin import AdminClient, Provisioner
from om2m.client import OM2MError, TY_AE, TY_CNT, parse_ct, unwrap

PASS, FAIL, UNSUPPORTED, INFO = "PASS", "FAIL", "UNSUPPORTED", "INFO"


class Receiver:
    """Loopback callback endpoint that records only notification structure."""

    def __init__(self, host: str = "127.0.0.1"):
        self.events: List[dict] = []
        self.origins = set()  # X-M2M-Origin values; compared only, never reported
        self.status = 200
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    body = json.loads(raw)
                except ValueError:
                    body = None
                receiver.origins.add(self.headers.get("X-M2M-Origin"))
                receiver.events.append(body)
                self.send_response(receiver.status)
                self.send_header("X-M2M-RSC", "2000" if receiver.status == 200 else "5000")
                if self.headers.get("X-M2M-RI"):
                    self.send_header("X-M2M-RI", self.headers["X-M2M-RI"])
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer((host, 0), Handler)
        self.url = f"http://{host}:{self.server.server_port}/notify/preflight"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait(self, count: int, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        while len(self.events) < count and time.monotonic() < end:
            time.sleep(0.02)
        return len(self.events) >= count

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def key_shape(value, depth: int = 0):
    """Reduce a notification to its key structure so that no content is stored."""
    if isinstance(value, dict) and depth < 6:
        return {key: key_shape(item, depth + 1) for key, item in value.items()}
    return type(value).__name__


def run(provisioner: Provisioner, *, callback_host: str = "127.0.0.1") -> dict:
    admin = provisioner.admin
    settings = provisioner.settings
    scratch = "Preflight_" + uuid.uuid4().hex[:12]
    # A scratch AE hosts containers with the contract names, so the shared helper is
    # exercised unchanged without touching the project's resources.
    helper = AdminClient(base_url=settings["cse_base_url"],
                         originator=provisioner.identities["ADMIN"].originator,
                         auth=provisioner.identities["ADMIN"].auth, device_ae_name=scratch)
    checks: List[dict] = []
    capabilities = {}

    def record(name: str, status: str, detail) -> None:
        checks.append({"check": name, "status": status, "detail": detail})

    def attempt(name: str, action: Callable[[], object]) -> bool:
        try:
            record(name, PASS, action())
            return True
        except (OM2MError, ValueError, AssertionError, KeyError) as exc:
            record(name, FAIL, f"{type(exc).__name__}: {exc}")
            return False

    def expect(condition, message):
        if not condition:
            raise AssertionError(message)

    def container(name: str, **attributes):
        admin.create(scratch, TY_CNT, {"m2m:cnt": {"rn": name, **attributes}})

    receiver = Receiver(callback_host)
    created_ae = False
    try:
        def base():
            cse = unwrap(admin.get_resource(""), "cb")
            return {"csi": cse.get("csi"), "rn": cse.get("rn"), "srv": cse.get("srv")}

        if not attempt("CSEBase RETRIEVE", base):
            return {"capabilities": capabilities, "checks": checks}

        aei = "CPreflight" + uuid.uuid4().hex[:12]

        def register():
            nonlocal created_ae
            owner = AdminClient(base_url=settings["cse_base_url"], originator=aei)
            owner.create("", TY_AE, {"m2m:ae": {"rn": scratch, "api": "N_preflight", "rr": True}})
            created_ae = True
            ae = unwrap(admin.get_resource(scratch), "ae")
            expect(ae.get("aei") == aei, f"AE-ID was assigned as {ae.get('aei')!r}")
            return "AE-ID follows the C-prefixed originator and is independent of the name"

        if not attempt("AE registration", register):
            return {"capabilities": capabilities, "checks": checks}
        record("AE registration is open", INFO,
               "an originator unknown to the CSE registered an AE without credentials")

        def empty():
            container("telemetry", mni=1000)
            expect(helper.get_latest("telemetry") is None, "empty container was not reported")
            expect(helper.list_cins("telemetry") == [], "empty list expected")
            try:
                helper.get_latest("commands")
            except OM2MError as exc:
                expect(exc.http_status == 404, "missing container must be 404")
            else:
                raise AssertionError("missing container was reported as empty")
            return "empty and missing containers are distinguishable"

        attempt("empty container", empty)

        def history():
            before = datetime.now(timezone.utc)
            ids = [helper.create_cin("telemetry", {"n": n, "text": "測試"})["resource_id"]
                   for n in range(12)]
            records = helper.list_cins("telemetry")
            expect({r["resource_id"] for r in records} == set(ids), "history is incomplete")
            expect(helper.get_latest("telemetry")["payload"]["n"] == 11, "/la is not the newest: ct needs "
                   "millisecond resolution (see nf.py prepare-cse)")
            raw = unwrap(helper.get_resource(f"{scratch}/telemetry/la"), "cin")["ct"]
            skew = abs((parse_ct(raw) - before).total_seconds())
            expect(skew < 60, f"CSE time differs from UTC by {skew:.0f} s; run the CSE in UTC")
            expect(len(helper.list_cins("telemetry", 5)) == 5, "limit was not honoured")
            return {"instances": len(records), "ct_example_format": raw,
                    "distinct_ct": len({r["created_at"] for r in records})}

        capabilities["history"] = attempt("retained history", history)

        def full_range():
            for n in range(12, 1001):
                helper.create_cin("telemetry", {"n": n})
            started = time.monotonic()
            records = helper.list_cins("telemetry")
            elapsed = time.monotonic() - started
            expect(len(records) == 1000, f"expected 1000 instances, got {len(records)}")
            expect(min(r["payload"]["n"] for r in records) == 1, "wrong instance was evicted")
            return {"instances": 1000, "list_seconds": round(elapsed, 3), "mni_evicts_oldest": True}

        attempt("mni=1000 full range", full_range)

        def echoed():
            status, rsc, _, _ = helper._send("wire_status", "GET", scratch, helper._deadline())
            return {"http": status, "rsc": rsc, "request_id": "matched whenever echoed"}

        attempt("wire status", echoed)

        # mbs / mia: accepted and read back, then observed.
        def limits():
            container("commands", mni=100, mbs=200)
            container("state", mni=100, mia=1)
            readback = {"mbs": unwrap(admin.get_resource(f"{scratch}/commands"), "cnt").get("mbs"),
                        "mia": unwrap(admin.get_resource(f"{scratch}/state"), "cnt").get("mia")}
            for n in range(5):
                helper.create_cin("commands", {"pad": "x" * 100, "n": n})
            capabilities["mbs"] = len(helper.list_cins("commands")) < 5
            helper.create_cin("state", {"n": 0})
            time.sleep(3)
            capabilities["mia"] = not helper.list_cins("state")
            return readback

        if attempt("mbs/mia accepted and read back", limits):
            for key in ("mbs", "mia"):
                record(f"{key} enforced", PASS if capabilities[key] else UNSUPPORTED,
                       "limit was applied" if capabilities[key]
                       else "value is stored but instances beyond it are kept; mni still applies")

        # Subscriptions
        def notification():
            container("acknowledgements", mni=10)
            helper.create_subscription("acknowledgements", "sub_probe", receiver.url)
            verified = len(receiver.events)
            helper.create_cin("acknowledgements", {"probe": 1})
            expect(receiver.wait(verified + 1), "no notification arrived")
            capabilities["vrq"] = verified > 0
            return {"verification_requests": verified,
                    "verification_shape": key_shape(receiver.events[0]) if verified else None,
                    "event_shape": key_shape(receiver.events[verified])}

        capabilities["notification"] = attempt("subscription and notification", notification)

        def origin():
            leaked = [role for role, identity in provisioner.identities.items()
                      if identity.originator in receiver.origins]
            expect(not leaked, "notifications carry the identity of " + ", ".join(leaked)
                   + "; prepare the CSE with nf.py prepare-cse")
            return "notifications carry no project identity"

        if capabilities["notification"]:
            attempt("notification origin", origin)

        def unreachable():
            port = receiver.server.server_port
            try:
                helper.create_subscription("acknowledgements", "sub_dead",
                                           f"http://{callback_host}:{port + 1 if port < 65535 else 1}/none")
            except OM2MError as exc:
                return f"rejected (http={exc.http_status}, rsc={exc.rsc})"
            admin.delete(f"{scratch}/acknowledgements/sub_dead")
            raise AssertionError("a subscription to an unreachable callback was accepted")

        attempt("unreachable callback refused", unreachable)

        def option(key: str, value, effective: Callable[[str], bool]) -> None:
            name = "sub_" + key
            capabilities[key] = False
            try:
                helper.create_subscription("acknowledgements", name, receiver.url, **{key: value})
            except OM2MError as exc:
                record(f"{key} support", UNSUPPORTED,
                       f"rejected (http={exc.http_status}, rsc={exc.rsc})")
                return
            path = f"{scratch}/acknowledgements/{name}"
            stored = unwrap(admin.get_resource(path), "sub").get(key)
            works = effective(path)
            capabilities[key] = stored is not None and works
            record(f"{key} support", PASS if capabilities[key] else UNSUPPORTED,
                   {"read_back": stored, "effect_observed": works})

        if capabilities["notification"]:
            admin.delete(f"{scratch}/acknowledgements/sub_probe")

            def enc_filters(path: str) -> bool:
                # net=[4] (child deleted) must stay silent when a child is created.
                count = len(receiver.events)
                helper.create_cin("acknowledgements", {"probe": 2})
                silent = not receiver.wait(count + 1, 2)
                admin.delete(path)
                return silent

            def exc_expires(path: str) -> bool:
                count = len(receiver.events)
                for n in range(4):
                    helper.create_cin("acknowledgements", {"probe": n})
                    time.sleep(0.1)
                receiver.wait(count + 3, 2)
                limited = len(receiver.events) - count == 2
                if admin.find(path) is not None:
                    admin.delete(path)
                return limited

            option("enc", {"net": [4]}, enc_filters)
            option("exc", 2, exc_expires)

            def failures():
                helper.create_subscription("acknowledgements", "sub_fail", receiver.url)
                receiver.status = 500
                sent = 0
                while sent < 12 and admin.find(f"{scratch}/acknowledgements/sub_fail"):
                    helper.create_cin("acknowledgements", {"probe": sent})
                    sent += 1
                    time.sleep(0.2)
                receiver.status = 200
                gone = admin.find(f"{scratch}/acknowledgements/sub_fail") is None
                return {"subscription_deleted": gone,
                        "after_failed_notifications": sent if gone else None}

            attempt("failed notification handling", failures)
    finally:
        receiver.close()
        if created_ae:
            try:
                admin.delete(scratch)
                record("scratch cleanup", PASS, "temporary AE removed")
            except OM2MError as exc:
                record("scratch cleanup", FAIL, f"{scratch}: {exc}")
    return {"capabilities": capabilities, "checks": checks}

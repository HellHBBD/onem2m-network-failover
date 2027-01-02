#!/usr/bin/env python3
"""Live W13 authorization checks (S01-S05, S07) against the initialised project CSE.

Run after ``nf.py init`` and while no run is active: valid writes add clearly marked
CINs (run_id "security-check-..."), which consumers ignore as another run.
Results go to runtime/platform/security.json without originators or credentials.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from om2m.admin import AdminClient, Provisioner, acp_name  # noqa: E402
from om2m.client import CONTAINERS, OM2MError, unwrap  # noqa: E402
from om2m.settings import (ConfigError, load_env_file, load_identities, load_limits,  # noqa: E402
                           load_settings)

MATRIX = {
    "telemetry": {"DEVICE": 1, "CONTROLLER": 50, "VIEWER": 34},
    "commands": {"DEVICE": 50, "CONTROLLER": 35, "VIEWER": 0},
    "acknowledgements": {"DEVICE": 1, "CONTROLLER": 50, "VIEWER": 0},
    "state": {"DEVICE": 1, "CONTROLLER": 34, "VIEWER": 34},
    "alarms": {"DEVICE": 0, "CONTROLLER": 35, "VIEWER": 34},
    "audit": {"DEVICE": 0, "CONTROLLER": 35, "VIEWER": 0},
}
CREATE, RETRIEVE = 1, 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path,
                        default=ROOT / "config" / "secrets" / "platform.env")
    parser.add_argument("--allow-default-admin", action="store_true")
    args = parser.parse_args()
    try:
        env = dict(os.environ)
        if args.env_file.exists():
            load_env_file(args.env_file, env)
        platform = Provisioner(load_settings(env), load_identities(
            env, allow_default=args.allow_default_admin), load_limits())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    clients = {role: platform.client(role) for role in ("ADMIN", "DEVICE", "CONTROLLER", "VIEWER")}
    admin = clients["ADMIN"]

    def outsider(originator):
        return AdminClient(base_url=platform.settings["cse_base_url"], originator=originator,
                           device_ae_name=platform.aes["DEVICE"],
                           controller_ae_name=platform.aes["CONTROLLER"])

    outsiders = {"UNKNOWN": outsider("Unknown-" + uuid.uuid4().hex),
                 "PUBLIC CSE-ID": outsider("/" + str(unwrap(admin.get_resource(""), "cb")["csi"])
                                           .strip("/"))}
    run_id = "security-check-" + uuid.uuid4().hex[:12]
    rows = []

    def check(identifier, role, operation, target, allowed, action):
        status = rsc = None
        request_id = ""
        try:
            action()
            outcome = "ALLOWED"
        except OM2MError as exc:
            status, rsc, request_id = exc.http_status, exc.rsc, exc.request_id
            # Only an explicit access refusal counts; other errors prove nothing.
            outcome = "DENIED" if status in (403, 405) else "ERROR"
        passed = outcome == ("ALLOWED" if allowed else "DENIED")
        rows.append({"id": identifier, "timestamp": datetime.now(timezone.utc).isoformat(),
                     "actor": role, "identity": "claimed (X-M2M-Origin)",
                     "operation": operation, "target": target,
                     "expected": "ALLOWED" if allowed else "DENIED", "outcome": outcome,
                     "http_status": status, "rsc": rsc, "request_id": request_id,
                     "result": "PASS" if passed else "FAIL"})

    def note(identifier, target, result, detail):
        rows.append({"id": identifier, "target": target, "result": result, "detail": detail})

    problems = platform.check_existing(require_all=True)
    note("S04", "resource tree, acpi, pv and pvs", "FAIL" if problems else "PASS",
         problems or "all six containers reference only their own policy")

    for container in CONTAINERS:
        path = platform.path(container)
        payload = {"run_id": run_id, "security_check": True}
        admin.create_cin(container, payload)
        for role, mask in MATRIX[container].items():
            client = clients[role]
            identifier = "S01" if mask & CREATE else "S02" if container == "commands" else "S03"
            check(identifier, role, "CREATE CIN", path, bool(mask & CREATE),
                  lambda: client.create_cin(container, payload))
            check("S03", role, "RETRIEVE history", path, bool(mask & RETRIEVE),
                  lambda: client.list_cins(container))
            check("S03", role, "UPDATE CNT", path, False,
                  lambda: client.update(path, {"m2m:cnt": {"lbl": ["denied"]}}))
            check("S03", role, "DELETE newest CIN", path + "/la", False,
                  lambda: client.delete(f"{path}/{admin.get_latest(container)['resource_name']}"))
            check("S04", role, "RETRIEVE ACP", acp_name(container), False,
                  lambda: client.get_resource(acp_name(container)))
            check("S04", role, "UPDATE ACP", acp_name(container), False,
                  lambda: client.update(acp_name(container), {"m2m:acp": {"lbl": ["denied"]}}))
        for name, client in outsiders.items():
            check("S03", name, "RETRIEVE", path, False, lambda: client.get_resource(path))
            check("S03", name, "CREATE CIN", path, False,
                  lambda: client.create_cin(container, payload))

    # OM2M checks RETRIEVE, not CREATE, before it accepts a subscription, so every reader
    # can add one. This records the real behaviour instead of assuming it is denied.
    for role, container in (("DEVICE", "telemetry"), ("CONTROLLER", "commands"),
                            ("CONTROLLER", "telemetry"), ("VIEWER", "telemetry")):
        name = "sec_" + uuid.uuid4().hex[:8]
        path = platform.path(container)
        try:
            # The target is the project's own callback; without it no SUB is accepted.
            clients[role].create_subscription(container, name, platform.callback(container))
            admin.delete(f"{path}/{name}")
            note("S03", f"{role} CREATE SUB on {path}", "GAP",
                 "allowed; mitigated by nf.py check, which rejects unexpected subscriptions")
        except OM2MError as exc:
            denied = exc.http_status == 403 and exc.rsc == 4103
            note("S03", f"{role} CREATE SUB on {path}", "PASS" if denied else "INCONCLUSIVE",
                 f"http={exc.http_status} rsc={exc.rsc}"
                 + ("" if denied else "; the callback must be running to decide"))

    # The originator header is only a claim: show whether the CSE asks for proof.
    imposter = AdminClient(base_url=platform.settings["cse_base_url"],
                           originator=platform.identities["VIEWER"].originator)
    try:
        imposter.get_resource(platform.path("telemetry"))
        note("S04", "identity binding", "GAP",
             "a request with only a copied originator header was accepted; ACP results do not "
             "prove who sent a request, so the CSE must stay loopback-only")
    except OM2MError as exc:
        note("S04", "identity binding", "PASS" if exc.http_status in (401, 403) else "INCONCLUSIVE",
             f"http={exc.http_status} rsc={exc.rsc}")
    # A resource's pi is its parent's ID, for an AE's containers the AE-ID. Search everything a
    # reader can see of a container and its children, not only pi, for the originator of a role.
    for owner, container in (("DEVICE", "telemetry"), ("DEVICE", "state"),
                             ("CONTROLLER", "alarms")):
        path = platform.path(container)
        try:
            seen = json.dumps(clients["VIEWER"].tree(path))
        except OM2MError as exc:
            note("S04", f"VIEWER reads the {owner} identity from {path}", "INCONCLUSIVE",
                 f"http={exc.http_status} rsc={exc.rsc}")
            continue
        found = [role for role, identity in platform.identities.items()
                 if role != "VIEWER" and identity.originator in seen]
        note("S04", f"VIEWER reads the {owner} identity from {path}", "GAP" if found else "PASS",
             f"a reader sees the originator of {', '.join(found)} and can act as it; only the "
             "loopback restriction prevents this" if found else
             "neither the container nor its children contain the originator of another role")
    for owner in ("DEVICE", "CONTROLLER"):
        public = outsider(platform.ae_id(owner))
        for container in CONTAINERS:
            path = platform.path(container)
            check("S04", f"public AE-ID of {owner}", "RETRIEVE", path, False,
                  lambda: public.get_resource(path))
            check("S04", f"public AE-ID of {owner}", "CREATE CIN", path, False,
                  lambda: public.create_cin(container, payload))
        name = platform.aes[owner]
        check("S04", f"public AE-ID of {owner}", "DELETE its AE", name, False, lambda: public.delete(name))
    if platform.settings["cse_base_url"].startswith("https://"):
        note("S04", "CSE transport", "PASS", "TLS with certificate verification")
    else:
        note("S04", "CSE transport", "GAP", "plaintext HTTP; see the inventory in om2m/README.md")

    try:
        capabilities = json.loads((ROOT / "runtime/platform/capabilities.json").read_text())
    except (OSError, ValueError):
        capabilities = {}
        note("S05", "limits", "INCONCLUSIVE", "run nf.py preflight first")
    for key in ("mbs", "mia", "enc", "exc"):
        if key in capabilities:
            note("S05", key, "PASS" if capabilities[key] else "UNSUPPORTED",
                 "effect observed by preflight" if capabilities[key]
                 else "no effect observed by preflight")
    for container in CONTAINERS:
        actual = unwrap(admin.get_resource(platform.path(container)), "cnt")
        note("S05", f"{container} read-back", "INFO",
             {key: actual.get(key) for key in ("mni", "mbs", "mia", "cni")})

    output = ROOT / "runtime" / "platform" / "security.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"run_id": run_id, "results": rows}, indent=2,
                                 ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {}
    for row in rows:
        counts[row["result"]] = counts.get(row["result"], 0) + 1
        if row["result"] not in ("PASS", "INFO"):
            print(json.dumps(row, ensure_ascii=False))
    print(counts, "-> runtime/platform/security.json")
    return 1 if counts.get("FAIL") else 0


if __name__ == "__main__":
    sys.exit(main())

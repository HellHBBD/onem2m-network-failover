"""Offline structural and selected semantic contract checks; no service implementation."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
from urllib.parse import urljoin

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "docs" / "development" / "contracts"
SCHEMAS = CONTRACTS / "schemas"
FIXTURES = CONTRACTS / "fixtures"
BASE = "https://contracts.invalid/onem2m/"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def dt(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def telemetry_semantics(value):
    require(all(dt(path["measured_at"]) <= dt(value["timestamp"])
                for path in value["paths"].values()), "future path measurement")


def semantics(name, value):
    if name == "telemetry":
        telemetry_semantics(value)
    elif name == "status":
        if value["latest_telemetry"] is not None:
            t = value["latest_telemetry"]
            require(t["run_id"] == value["run_id"], "status telemetry run mismatch")
            telemetry_semantics(t)
            require(dt(t["timestamp"]) <= dt(value["updated_at"]), "future telemetry in status")
        if value["state_timestamp"] is not None:
            require(dt(value["state_timestamp"]) <= dt(value["updated_at"]), "future state in status")
    elif name in ("telemetry-response", "events-response"):
        items = value["items"]
        require(all(x["run_id"] == value["run_id"] for x in items), "history run mismatch")
        require(len({x["event_id"] for x in items}) == len(items), "duplicate event ID")
        if name == "telemetry-response":
            for x in items:
                telemetry_semantics(x)
            require(all(a["sequence"] < b["sequence"] for a, b in zip(items, items[1:])),
                    "duplicate or unordered sequence")
        else:
            keys = [(dt(x["timestamp"]), x["event_id"]) for x in items]
            require(all(a < b for a, b in zip(keys, keys[1:])),
                    "unordered events")


def trace(data):
    t, c, a, s, status, m = (data[k] for k in ("telemetry", "command", "ack", "state", "status", "measurement"))
    require(len({v["run_id"] for v in (t, c, a, s, status, m)}) == 1, "trace run mismatch")
    require(c["trigger_event_id"] == t["event_id"] == m["event_id"], "trace trigger mismatch")
    require(c["command_id"] == a["command_id"] == s["last_command_id"] == status["last_command_id"] == m["command_id"], "trace command mismatch")
    require(c["from_path"] != c["target_path"], "trace switches to the same path")
    require(a["status"] == "SUCCESS" and c["target_path"] == a["active_path"] == s["active_path"] == status["active_path"], "trace path mismatch")
    require(status["latest_telemetry"] == t and status["control_status"] == "SUCCESS", "trace status mismatch")
    require(status["state_timestamp"] == s["timestamp"], "trace state timestamp mismatch")
    require(dt(t["timestamp"]) <= dt(c["issued_at"]) <= dt(s["timestamp"]) <= dt(a["timestamp"]) <= dt(status["updated_at"]), "trace time mismatch")
    require(m["stage"] == "COMMAND_SENT" and m["timestamp_ms"] == int(dt(c["issued_at"]).timestamp()*1000), "example measurement mismatch")


def main():
    require("date-time" in FormatChecker().checkers, "date-time validator dependency missing")
    schemas = {path.name: load(path) for path in sorted(SCHEMAS.glob("*.schema.json"))}
    registry = Registry().with_resources((urljoin(BASE, name), Resource.from_contents(schema)) for name, schema in schemas.items())
    validators = {}
    data = {}
    for filename, schema in schemas.items():
        name = filename.removesuffix(".schema.json")
        Draft202012Validator.check_schema(schema)
        # Assign a local synthetic base URI only for offline reference resolution.
        validators[name] = Draft202012Validator({**schema, "$id": urljoin(BASE, filename)}, registry=registry, format_checker=FormatChecker())
        value = load(FIXTURES / f"{name}.json")
        validators[name].validate(value)
        semantics(name, value)
        data[name] = value
        print(f"PASS: {name}")
    require(set(data) == {p.stem for p in FIXTURES.glob("*.json")}, "schema/fixture set mismatch")
    trace(data)
    reverse = deepcopy(data)
    reverse["command"].update(from_path="B", target_path="A")
    for name in ("ack", "state", "status"):
        reverse[name]["active_path"] = "A"
    for name in ("command", "ack", "state", "status"):
        validators[name].validate(reverse[name])
    trace(reverse)
    print("PASS: example trace consistency in both directions")

    variants = [
        ("state", {"active_path": "A", "last_command_id": None}),
        ("ack", {"status": "FAILED", "active_path": "A"}),
        ("ack", {"status": "FAILED", "active_path": "B"}),
        ("state", {"active_path": "A"}),
        ("status", {"active_path": "A"}),
        ("status", {"control_status": "BLOCKED"}),
        ("scenario-request", {"scenario": "FAULT_B"}),
        ("scenario-response", {"scenario": "RECOVER_ALL", "changed": False}),
        ("status", {"active_path": "A", "control_status": "IDLE", "last_command_id": None, "latest_telemetry": None}),
        ("status", {"control_status": "UNKNOWN", "pending_command_id": data["command"]["command_id"]}),
        ("measurement", {"source": "device", "stage": "COMMAND_EXECUTED", "outcome": "FAILED"}),
        ("measurement", {"stage": "CONTROL_TIMEOUT", "outcome": "TIMEOUT"}),
        ("measurement", {"stage": "TELEMETRY_ACQUIRED", "command_id": None}),
        ("measurement", {"stage": "FAULT_DETECTED", "command_id": None}),
        ("telemetry-response", {"items": []}),
        ("events-response", {"items": []}),
    ]
    for name, amendments in variants:
        value = {**data[name], **amendments}
        validators[name].validate(value)
        semantics(name, value)
    print(f"PASS: {len(variants)} positive boundary variants")

    def reject(name, label, mutate):
        v = deepcopy(data[name])
        mutate(v)
        try:
            validators[name].validate(v)
            semantics(name, v)
        except (ValidationError, ValueError):
            print(f"PASS negative: {label}")
        else:
            raise ValueError(f"Unexpected acceptance: {label}")

    cases = [
        ("ack", "unknown path", lambda v: v.update(active_path="C")),
        ("ack", "unknown status", lambda v: v.update(status="UNKNOWN")),
        ("state", "B state without applied command", lambda v: v.update(last_command_id=None)),
        ("status", "SUCCESS missing applied command", lambda v: v.update(last_command_id=None)),
        ("status", "SUCCESS missing path", lambda v: v.update(active_path=None, state_timestamp=None)),
        ("status", "UNKNOWN observes B without applied command", lambda v: v.update(control_status="UNKNOWN", pending_command_id="cmd", last_command_id=None)),
        ("status", "IDLE after an applied command", lambda v: v.update(control_status="IDLE", active_path="A")),
        ("status", "SUCCESS on A without applied command", lambda v: v.update(active_path="A", last_command_id=None)),
        ("status", "PENDING missing command", lambda v: v.update(control_status="PENDING")),
        ("status", "terminal state with pending command", lambda v: v.update(pending_command_id="unexpected")),
        ("status", "wrong telemetry run", lambda v: v["latest_telemetry"].update(run_id="other")),
        ("telemetry", "measurement after sample", lambda v: v["paths"]["B"].update(measured_at="2026-01-01T00:00:04Z")),
        ("telemetry", "invalid UTC timestamp", lambda v: v.update(timestamp="2026-13-99T00:00:00Z")),
        ("telemetry", "invalid packet loss", lambda v: v["paths"]["B"].update(packet_loss_pct=101)),
        ("telemetry-response", "history wrong run", lambda v: v["items"][0].update(run_id="other")),
        ("telemetry-response", "history duplicate", lambda v: v["items"].append(deepcopy(v["items"][0]))),
        ("telemetry-response", "history duplicate sequence different ID", lambda v: v["items"].append({**v["items"][0], "event_id":"other"})),
        ("events-response", "event wrong run", lambda v: v["items"][0].update(run_id="other")),
        ("events-response", "equal event timestamps in wrong ID order", lambda v: v["items"].append({**v["items"][0], "event_id": "aaa"})),
        ("command", "switch from A to A", lambda v: v.update(target_path="A")),
        ("command", "switch from B to B", lambda v: v.update(from_path="B")),
        ("scenario-response", "path operation without changed", lambda v: v.update(scenario="FAULT_A")),
        ("scenario-response", "scenario with changed", lambda v: v.update(changed=True)),
        ("measurement", "missing command correlation", lambda v: v.update(command_id=None)),
        ("measurement", "incorrect stage source", lambda v: v.update(source="device")),
        ("measurement", "incorrect timeout outcome", lambda v: v.update(stage="CONTROL_TIMEOUT")),
        ("measurement", "execution marked as timeout", lambda v: v.update(source="device", stage="COMMAND_EXECUTED", outcome="TIMEOUT")),
        ("measurement", "acquisition without event correlation", lambda v: v.update(stage="TELEMETRY_ACQUIRED", event_id=None, command_id=None)),
        ("measurement", "acquisition recorded by device", lambda v: v.update(stage="TELEMETRY_ACQUIRED", source="device", command_id=None)),
        ("measurement", "detection with command ID", lambda v: v.update(stage="FAULT_DETECTED")),
        ("measurement", "detection marked as failed", lambda v: v.update(stage="FAULT_DETECTED", command_id=None, outcome="FAILED")),
    ]
    for case in cases:
        reject(*case)
    # The path an ACK must report depends on its command, so these are cross-record rules.
    traces = [("mismatched ACK", {"command_id": "different"}), ("SUCCESS reporting the old path", {"active_path": "A"}),
              ("FAILED reporting the new path", {"status": "FAILED"})]
    for label, amendments in traces:
        mismatched = {**data, "ack": {**data["ack"], **amendments}}
        try:
            trace(mismatched)
        except ValueError:
            print(f"PASS negative: trace with {label}")
        else:
            raise ValueError(f"Unexpected acceptance of trace with {label}")

    # File uses JSON-compatible YAML; validate local refs without network.
    api = load(CONTRACTS / "openapi.yaml")
    expected = {
        "/api/status": ("get", {"200", "503"}),
        "/api/telemetry": ("get", {"200", "400", "503"}),
        "/api/events": ("get", {"200", "400", "503"}),
        "/api/test/reset": ("post", {"200", "400", "401", "403", "409", "503"}),
        "/api/test/scenario": ("post", {"200", "400", "401", "403", "409", "503"}),
    }
    require(api["openapi"] == "3.1.0" and set(api["paths"]) == set(expected), "API path mismatch")
    def check_refs(obj):
        if isinstance(obj, dict):
            if "$ref" in obj:
                ref = obj["$ref"]
                schema_prefix = "./schemas/"
                response_prefix = "#/components/responses/"
                require(
                    (ref.startswith(schema_prefix) and ref[len(schema_prefix):] in schemas)
                    or (ref.startswith(response_prefix) and ref[len(response_prefix):] in api["components"]["responses"]),
                    f"unresolved API ref {ref}",
                )
            for val in obj.values():
                check_refs(val)
        elif isinstance(obj, list):
            for val in obj:
                check_refs(val)
    check_refs(api)
    for path, (method, responses) in expected.items():
        operation = api["paths"][path][method]
        require(set(operation["responses"]) == responses, f"response mismatch: {path}")
        require(operation["security"] == ([{"TestToken": []}] if method == "post" else []), "test token mismatch")
    print("PASS: OpenAPI local references, paths, response codes and token declarations")
    print(f"{len(data)} schema/fixture pairs, {len(cases)+len(traces)} negative cases passed; no runtime tests executed.")


if __name__ == "__main__":
    main()

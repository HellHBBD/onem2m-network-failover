"""Payload validation and path-health rules shared by the Device Agent (CONTRACT §3, §4)."""
import json
from typing import Dict, Optional

from .clock import parse_iso_ms

_ID_MAX = 128
OTHER_PATH = {"A": "B", "B": "A"}


def canonical(payload) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _is_id(value) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= _ID_MAX


def _is_ts(value) -> bool:
    try:
        parse_iso_ms(value)
        return True
    except ValueError:
        return False


def command_errors(payload) -> Optional[str]:
    """Return None when payload matches command.schema.json, otherwise a short reason."""
    keys = {"run_id", "command_id", "action", "from_path", "target_path", "trigger_event_id", "issued_at"}
    if not isinstance(payload, dict):
        return "not an object"
    if set(payload) != keys:
        return "unexpected or missing fields"
    if not all(_is_id(payload[k]) for k in ("run_id", "command_id", "trigger_event_id")):
        return "invalid identifier"
    source, target = payload["from_path"], payload["target_path"]
    if (payload["action"] != "SWITCH_PATH" or source not in ("A", "B") or target not in ("A", "B")
            or source == target):
        return "unsupported action or path"
    if not _is_ts(payload["issued_at"]):
        return "invalid issued_at"
    return None


def scenario_request_errors(body, scenarios) -> Optional[str]:
    if not isinstance(body, dict) or set(body) != {"run_id", "scenario"}:
        return "body must contain exactly run_id and scenario"
    if not _is_id(body["run_id"]):
        return "invalid run_id"
    if body["scenario"] not in scenarios:
        return "unknown scenario"
    return None


def path_fresh(path: Optional[Dict], now_ms: int, freshness_ms: int, sample_ts_ms: Optional[int] = None) -> bool:
    """§4.1: 0 <= now - measured_at <= freshness and measured_at <= timestamp <= now."""
    if not isinstance(path, dict):
        return False
    try:
        measured = parse_iso_ms(path.get("measured_at"))
    except ValueError:
        return False
    if sample_ts_ms is not None and not measured <= sample_ts_ms <= now_ms:
        return False
    return 0 <= now_ms - measured <= freshness_ms


def path_healthy(path: Optional[Dict], now_ms: int, *, latency_ms: float, loss_pct: float,
                 freshness_ms: int) -> bool:
    """Switch target eligibility: UP, latency < threshold, loss < threshold, and fresh."""
    if not path_fresh(path, now_ms, freshness_ms):
        return False
    lat, loss = path.get("latency_ms"), path.get("packet_loss_pct")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (lat, loss)):
        return False
    return path.get("status") == "UP" and 0 <= lat < latency_ms and 0 <= loss < loss_pct

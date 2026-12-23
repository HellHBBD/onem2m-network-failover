"""Settings loader for the Device Agent (docs/development/security-config.md).

Non-secret values come from config/settings.example.json, optionally overridden key-by-key by
ONEM2M_SETTINGS_FILE. Identities and secrets come only from the process environment.
"""
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
from typing import Dict, Mapping, Optional
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_SETTINGS = ROOT / "config" / "settings.example.json"
PLACEHOLDER = "EXAMPLE_CSE_BASE_REPLACE"
CONTAINERS = ("telemetry", "commands", "acknowledgements", "state", "alarms", "audit")
# Contract control values (CONTRACT §4). Acceptance must not change them.
CONTRACT_VALUES = {
    "telemetry_interval_ms": 1000,
    "latency_threshold_ms": 100,
    "packet_loss_threshold_pct": 10,
    "consecutive_abnormal_samples": 3,
    "freshness_ms": 3000,
    "ack_timeout_ms": 5000,
}
_PROTOCOL_HEADERS = {"x-m2m-origin", "x-m2m-ri", "content-type", "accept"}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    cse_base_url: str
    bind_host: str
    controller_url: str
    device_url: str
    device_ae_name: str
    controller_ae_name: str
    telemetry_interval_ms: int
    latency_threshold_ms: float
    packet_loss_threshold_pct: float
    consecutive_abnormal_samples: int
    freshness_ms: int
    ack_timeout_ms: int
    mni: Dict[str, int]
    test_mode: bool = False
    internal_token: str = field(default="", repr=False)
    test_token: Optional[str] = field(default=None, repr=False)
    originator: Optional[str] = None
    auth_headers: Optional[Dict[str, str]] = field(default=None, repr=False)

    @property
    def cse_configured(self) -> bool:
        return PLACEHOLDER not in self.cse_base_url

    @property
    def device_port(self) -> int:
        return urlsplit(self.device_url).port or 80


def _check_origin(name: str, value: str) -> None:
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username
            or parts.password or parts.query or parts.fragment or parts.path not in ("", "/")):
        raise ConfigError(f"{name} must be a plain http(s) origin")


def _parse_bool(name: str, raw: Optional[str]) -> bool:
    if raw is None or raw == "":
        return False
    if raw not in ("true", "false"):
        raise ConfigError(f"{name} must be 'true' or 'false'")
    return raw == "true"


def _parse_auth(name: str, raw: Optional[str]) -> Optional[Dict[str, str]]:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{name} must be a JSON object") from exc
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ConfigError(f"{name} must map strings to strings")
    if any(k.lower() in _PROTOCOL_HEADERS for k in value):
        raise ConfigError(f"{name} must not override protocol headers")
    return value


def load_settings(env: Mapping[str, str] = os.environ, role: str = "DEVICE",
                  example_path: Path = EXAMPLE_SETTINGS) -> Settings:
    data = json.loads(example_path.read_text(encoding="utf-8"))
    override_path = env.get("ONEM2M_SETTINGS_FILE")
    if override_path:
        override = json.loads(Path(override_path).read_text(encoding="utf-8"))
        if not isinstance(override, dict):
            raise ConfigError("settings file must be a JSON object")
        unknown = set(override) - set(data)
        if unknown:
            raise ConfigError(f"unknown settings keys: {sorted(unknown)}")
        data.update(override)

    for key, expected in CONTRACT_VALUES.items():
        if data.get(key) != expected:
            raise ConfigError(f"{key} is a contract value and must be {expected}")
    for key in ("controller_url", "device_url"):
        _check_origin(key, data[key])
    for key in ("device_ae_name", "controller_ae_name", "bind_host", "cse_base_url"):
        if not isinstance(data.get(key), str) or not data[key]:
            raise ConfigError(f"{key} must be a non-empty string")
    mni = data.get("mni")
    if not isinstance(mni, dict) or set(mni) != set(CONTAINERS):
        raise ConfigError("mni must define every application container")
    for key, value in mni.items():
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 1000:
            raise ConfigError(f"mni.{key} must be an integer in 1..1000")
    for key in ("latency_threshold_ms", "packet_loss_threshold_pct"):
        if not math.isfinite(data[key]):
            raise ConfigError(f"{key} must be finite")

    test_mode = _parse_bool("TEST_MODE", env.get("TEST_MODE"))
    internal_token = env.get("INTERNAL_TOKEN", "")
    if not internal_token:
        raise ConfigError("INTERNAL_TOKEN must be set and non-empty")
    test_token = env.get("TEST_TOKEN") or None
    if test_mode and (not test_token or test_token == internal_token):
        raise ConfigError("TEST_TOKEN must be set and differ from INTERNAL_TOKEN when TEST_MODE=true")

    return Settings(
        **{k: data[k] for k in ("cse_base_url", "bind_host", "controller_url", "device_url",
                                "device_ae_name", "controller_ae_name", *CONTRACT_VALUES)},
        mni=dict(mni),
        test_mode=test_mode,
        internal_token=internal_token,
        test_token=test_token,
        originator=env.get(f"OM2M_{role}_ORIGINATOR") or None,
        auth_headers=_parse_auth(f"OM2M_{role}_AUTH_HEADERS", env.get(f"OM2M_{role}_AUTH_HEADERS")),
    )

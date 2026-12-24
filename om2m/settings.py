"""Validated settings and role credentials (docs/development/security-config.md)."""
import json
import os
from pathlib import Path
import re
from typing import Dict, Mapping, NamedTuple, Optional
from urllib.parse import urlsplit

from om2m.client import CONTAINERS, OM2MClient

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config" / "settings.example.json"
LIMITS = ROOT / "config" / "acp" / "limits.json"
ROLES = ("ADMIN", "DEVICE", "CONTROLLER", "VIEWER")
DEFAULT_IDENTITIES = {"admin:admin", "guest:guest", "admin", "guest"}
FIXED = ("telemetry_interval_ms", "latency_threshold_ms", "packet_loss_threshold_pct",
         "consecutive_abnormal_samples", "freshness_ms", "ack_timeout_ms")


class ConfigError(Exception):
    pass


class Identity(NamedTuple):
    role: str
    originator: str
    auth: Dict[str, str]


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"cannot read {path.name}: {type(exc).__name__}") from None
    if not isinstance(value, dict):
        raise ConfigError(f"{path.name} must contain a JSON object")
    return value


def _origin(name: str, value) -> str:
    parts = urlsplit(value) if isinstance(value, str) else None
    if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment
            or parts.path not in ("", "/")):
        raise ConfigError(f"{name} must be an http(s) origin without path or credentials")
    return value.rstrip("/")


def load_settings(env: Optional[Mapping[str, str]] = None) -> dict:
    env = os.environ if env is None else env
    defaults = _read(EXAMPLE)
    settings = dict(defaults)
    local = env.get("ONEM2M_SETTINGS_FILE")
    if local:
        path = Path(local)
        override = _read(path if path.is_absolute() else ROOT / path)
        unknown = sorted(set(override) - set(defaults))
        if unknown:
            raise ConfigError("unknown settings: " + ", ".join(unknown))
        settings.update(override)
    for key in FIXED:
        if settings[key] != defaults[key]:
            raise ConfigError(f"{key} is fixed by the contract")
    url = settings["cse_base_url"]
    if not isinstance(url, str) or "EXAMPLE" in url:
        raise ConfigError("set cse_base_url to the verified CSEBase URL in ONEM2M_SETTINGS_FILE")
    settings["controller_url"] = _origin("controller_url", settings["controller_url"])
    settings["device_url"] = _origin("device_url", settings["device_url"])
    mni = settings["mni"]
    if not isinstance(mni, dict) or set(mni) != set(CONTAINERS):
        raise ConfigError("mni must list exactly the six containers")
    for name, value in mni.items():
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 1000:
            raise ConfigError(f"mni.{name} must be from 1 to 1000")
    try:
        OM2MClient(base_url=url, originator="check", device_ae_name=settings["device_ae_name"],
                   controller_ae_name=settings["controller_ae_name"])
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    if settings["device_ae_name"] == settings["controller_ae_name"]:
        raise ConfigError("the two AE names must differ")
    return settings


def load_limits() -> dict:
    return _read(LIMITS)


def load_identities(env: Optional[Mapping[str, str]] = None, *,
                    allow_default: bool = False) -> Dict[str, Identity]:
    """Read the four role identities; they must be distinct and non-default."""
    env = os.environ if env is None else env
    result = {}
    for role in ROLES:
        originator = env.get(f"OM2M_{role}_ORIGINATOR", "")
        # OM2M matches ACP originators as regular expressions, so only literals are safe.
        if not re.fullmatch(r"[A-Za-z0-9:_-]+", originator):
            raise ConfigError(f"OM2M_{role}_ORIGINATOR is missing or has unsafe characters")
        if originator.lower() in DEFAULT_IDENTITIES and not (allow_default and role == "ADMIN"):
            raise ConfigError(f"OM2M_{role}_ORIGINATOR uses a default identity")
        if role in ("DEVICE", "CONTROLLER") and not originator.startswith("C"):
            raise ConfigError(f"OM2M_{role}_ORIGINATOR must start with 'C' to become the AE-ID")
        raw = env.get(f"OM2M_{role}_AUTH_HEADERS", "")
        try:
            auth = json.loads(raw) if raw else {}
        except ValueError:
            auth = None
        if not isinstance(auth, dict) or not all(isinstance(v, str) for v in auth.values()):
            raise ConfigError(f"OM2M_{role}_AUTH_HEADERS must be a JSON object of strings")
        result[role] = Identity(role, originator, auth)
    if len({x.originator for x in result.values()}) != len(ROLES):
        raise ConfigError("every role needs its own originator")
    return result


def load_env_file(path: Path, env: Dict[str, str]) -> None:
    """Add KEY=VALUE lines to env without overriding values that are already set."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read environment file: {type(exc).__name__}") from None
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key.strip()):
            raise ConfigError(f"environment file line {number} is not KEY=VALUE")
        env.setdefault(key.strip(), value.strip())

"""Validate produced payloads against the shared contract schemas (offline)."""
import json
from pathlib import Path
from urllib.parse import urljoin

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[3]
SCHEMAS = ROOT / "docs" / "development" / "contracts" / "schemas"
BASE = "https://contracts.invalid/onem2m/"
if "date-time" not in FormatChecker().checkers:
    raise ImportError("date-time format checking needs requirements-dev.txt (rfc3339-validator)")

_schemas = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in SCHEMAS.glob("*.schema.json")}
_registry = Registry().with_resources(
    (urljoin(BASE, name), Resource.from_contents(s)) for name, s in _schemas.items())
_validators = {
    name.removesuffix(".schema.json"): Draft202012Validator(
        {**s, "$id": urljoin(BASE, name)}, registry=_registry, format_checker=FormatChecker())
    for name, s in _schemas.items()
}


def assert_valid(name: str, value) -> None:
    _validators[name].validate(value)

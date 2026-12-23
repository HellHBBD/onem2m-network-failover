"""Classify inbound oneM2M notifications (callback trust, security-config.md).

PENDING PLATFORM VERIFICATION (A + B, platform-preflight.md): the exact m2m:sgn shape of the
selected OM2M build. Lab 4 (OM2M 1.4.1) uses namespaced fields such as "m2m:vrq"; the
standard uses "vrq". Both are accepted here. The body is never used as control data: an
event notification only triggers re-retrieval from the configured CSE.
"""
import json

VERIFICATION = "verification"
EVENT = "event"


def classify(raw: bytes) -> str:
    """Return VERIFICATION or EVENT; raise ValueError for a body that is not a notification."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("notification is not JSON") from exc
    sgn = body.get("m2m:sgn") if isinstance(body, dict) else None
    if not isinstance(sgn, dict):
        raise ValueError("missing m2m:sgn")
    if sgn.get("vrq") is True or sgn.get("m2m:vrq") is True:
        return VERIFICATION
    if "nev" in sgn or "m2m:nev" in sgn:
        return EVENT
    raise ValueError("m2m:sgn is neither a verification request nor an event")

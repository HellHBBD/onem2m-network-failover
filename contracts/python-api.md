# Python API helper contract (A provides; B/C consume)

A owns `om2m/client.py`. Python 3.9+; constructor accepts keyword-only `base_url: str`, `originator: str`, `timeout_s: float = 5.0`, `auth: Optional[dict] = None` (auth representation below). Use resolved CSEBase resource URL, verified originator, and A-documented authentication configuration. `auth` is a dictionary of HTTP authentication headers (e.g. Authorization), supplied at runtime; A documents any required TLS certificate/CA configuration separately; never disable certificate verification to work around authentication errors. Never override generated X-M2M-Origin, X-M2M-RI, Content-Type or log credentials. A documents actual identity/authentication mechanisms and any additional verified requirements; never equate a header with authentication.

All resource paths are relative to resolved CSEBase URL, e.g. `Network_Device/telemetry`; container arguments are logical keys `telemetry`, `commands`, `acknowledgements`, `state`, `alarms`, `audit`, mapped to CONTRACT §2. No callers hardcode CSEBase-specific prefixes. Payloads are plain decoded JSON objects; helper serializes into CIN `con` and decodes on read.

| Method | Return / behavior |
|---|---|
| `create_cin(container, payload)` | `CINRecord` on success (RSC 2001). |
| `get_latest(container)` | `CINRecord` or `None` only for an actually empty accessible CNT; verify missing parent/permission separately, do not hide errors. |
| `list_cins(container, limit=200)` | List of at most limit `CINRecord`, newest first, `limit` 1–1000. Enumerate retained CIN resources (not subscriptions or virtual resources); if CSE API cannot enumerate, raise `OM2MError` rather than silently substituting `/la`. |
| `get_resource(path)` | Decoded oneM2M response dictionary on successful retrieve (RSC 2000). |
| `create_subscription(container, name, callback_url, *, enc=None, exc=None)` | Decoded oneM2M response dictionary on RSC 2001. Initialization/admin only; A handles existing resources and validates actual CSE options. |

`CINRecord` is a plain dict with keys `resource_id: str`, `resource_name: str`, `payload: dict`, `created_at: str` (UTC RFC3339). Sort list by CSE creation time descending, then resource ID for tie-breaking; caller must use run/command IDs and payload times for correlation. `OM2MError(Exception)` exposes `http_status: int or None`, `rsc: int or None`, `request_id: str`, `kind: str` (`TRANSPORT`, `HTTP`, `RSC`, `DECODE`, `UNSUPPORTED`) and sanitized message. Success requires both HTTP and oneM2M RSC, not just HTTP. Requests bounded by timeout, no implicit retries on CREATE, caller controls retry/dedup. Caller validation failures (unknown logical key/invalid limit) use ValueError. No real secrets in repo.

For reconciliation, B may request all retained ACK/state CINs (limit configured mni); match by run_id/command_id, not simply latest. Node-RED uses equivalent direct HTTP behavior rather than importing Python. A owns initialization and cleanup commands; B may use a mock implementing the above methods until A verifies CSE behavior.

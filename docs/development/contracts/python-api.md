# Python API helper contract (A provides; B/C consume)

A owns `om2m/client.py` (Python 3.9+). Public imports: `from om2m.client import OM2MClient, OM2MError`. Constructor: `OM2MClient(*, base_url: str, originator: str, timeout_s: float = 5.0, auth: Optional[Dict[str, str]] = None, device_ae_name: str = "Network_Device", controller_ae_name: str = "Network_Controller", on_request: Optional[Callable[[Dict[str, Any]], None]] = None)`. Use the verified CSEBase URL, a nonempty originator, and a positive finite timeout. `auth` is a runtime mapping of HTTP authentication headers. Reject case-insensitive overrides of `X-M2M-Origin`, `X-M2M-RI`, `Content-Type`, and `Accept`. Authentication and TLS configuration follow the [deployment contract](../security-config.md); never log credentials or equate an originator header with authentication.

Resource paths are relative to resolved CSEBase URL, e.g. `Network_Device/telemetry`. Container arguments are logical keys `telemetry`, `commands`, `acknowledgements`, `state`, `alarms`, `audit`, with parents in [Contract §2](../CONTRACT.md#2-resource-contract). The caller passes the AE resource names from settings explicitly when changed; they are not AE IDs. `get_resource` accepts the empty string for CSEBase or a structured relative path without empty segments, `.`/`..`, query, fragment, escape sequences or an absolute URI. The helper owns encoding; it does not follow redirects. Caller-supplied payloads are JSON objects; the helper serializes and decodes the CIN `con` string.

| Method | Return / behavior |
|---|---|
| `create_cin(container: str, payload: dict) -> CINRecord` | CIN created (RSC 2001); does not imply delivery or execution. |
| `get_latest(container: str) -> Optional[CINRecord]` | `None` only for a verified empty, accessible container. Missing parent or lack of authorization raises `OM2MError`. |
| `list_cins(container: str, limit: int = 1000) -> List[CINRecord]` | Between 0 and limit retained CINs, newest first. Accept 1–1000; empty accessible container returns `[]`. Exclude subscriptions/virtual resources; do not substitute `/la`. An unsupported or truncated enumeration that cannot honor the result raises `OM2MError`. Malformed CINs are skipped as described below. |
| `get_resource(path: str) -> dict` | Decoded oneM2M response dictionary on successful retrieve (RSC 2000). Missing or denied is an error. |
| `create_subscription(container: str, name: str, callback_url: str, *, enc: Optional[dict] = None, exc: Optional[int] = None) -> dict` | Decoded response on RSC 2001. Initialization/admin only; use verified options. |

`CINRecord` is a plain dict with keys `resource_id: str`, `resource_name: str`, `payload: dict`, `created_at: str` (UTC RFC 3339). Sort by CSE creation instant descending, then resource ID ascending by Unicode code point; deduplicate resource IDs before applying limit. A verifies the CSE’s enumeration, paging, timestamp conversion and full-range capability up to configured retention. Concurrent eviction does not establish nonexecution. `mni` must be ≤1000 per container, so reconciliation uses the default full retained range and filters by run/command as in §9.

A malformed CIN is one whose `con` does not decode to a JSON object. `list_cins` skips it, logs its resource ID without its content, and returns the valid CINs. A skipped CIN still counts toward the completeness check, and a malformed command is never executed. The Controller's own CSE adapter follows the same rule. A JSON object that violates its payload schema is not skipped: it is returned and handled under [Contract §4](../CONTRACT.md#4-control-semantics-b), whose rules for malformed telemetry are unchanged.

`on_request` supports the HTTP attempt records required by [Contract §7](../CONTRACT.md#7-timing-and-measurements-b-instruments-c-evaluates). If set, the helper calls it once immediately before each HTTP request is actually sent, including retries and child requests, synchronously on the calling thread. Its only argument is a new dict with exactly these keys:

| Key | Value |
|---|---|
| `attempt_id: str` | Unique per request sent; equal to its `X-M2M-RI`. |
| `started_at_ms: int` | Start time in UTC Unix epoch milliseconds. |
| `method: str` | HTTP method, e.g. `GET`. |
| `operation: str` | Public helper method that caused the request, e.g. `list_cins`. |
| `target: str` | Resource path relative to CSEBase, without host or query, e.g. `Network_Device/telemetry/la`. |

The caller adds the Run ID, sender, receiver and class. The callback never receives credentials, originator values, headers or payloads. The helper suppresses any `Exception` it raises, and the request proceeds unchanged.

`OM2MError(Exception)` exposes `http_status: Optional[int]`, `rsc: Optional[int]`, `request_id: str` (outbound ID of the failing request), `kind: str`, and a sanitized message. Use `TRANSPORT` for timeout/I/O, `HTTP` for unexpected HTTP status (retain any parseable RSC), `RSC` for missing, invalid or unexpected RSC on an otherwise successful HTTP response, `DECODE` for invalid bodies after wire success, and `UNSUPPORTED` for an unverified/unsupported operation or incomplete historical query. Success requires the operation's verified HTTP code and expected RSC; generate a distinct `X-M2M-RI` per request, reject a mismatched echoed ID, and require echo only if verified for the build. A records exact wire behavior in the [platform preflight](../platform-preflight.md). `timeout_s` bounds each public call end-to-end, including all pages/child requests. No implicit retries; a caller may retry reads within its deadline. Invalid caller input raises `ValueError`; no real secrets in the repository.

Node-RED implements the equivalent direct HTTP behavior. Consumers can substitute a fake without subclassing; for example:

```python
def latest_payload(client):
    record = client.get_latest("telemetry")
    return None if record is None else record["payload"]


class EmptyClient:
    def get_latest(self, container):
        assert container == "telemetry"
        return None


assert latest_payload(EmptyClient()) is None
```

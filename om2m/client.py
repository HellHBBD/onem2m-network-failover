"""Shared oneM2M HTTP/JSON helper (docs/development/contracts/python-api.md).

Wire behaviour follows Eclipse OM2M 1.4.1: ``X-M2M-RSC`` carries the oneM2M
status, ``ct`` carries no zone (the CSE must run in UTC), and ``rcn=4`` returns a container together with its retained children.
"""
from datetime import datetime, timezone
import http.client
import json
import logging
import math
import re
import ssl
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit
import uuid

CINRecord = Dict[str, Any]

_LOG = logging.getLogger(__name__)

RSC_OK = 2000
RSC_CREATED = 2001
RSC_DELETED = 2002
RSC_UPDATED = 2004

TY_ACP, TY_AE, TY_CNT, TY_CIN, TY_SUB = 1, 2, 3, 4, 23

DEVICE_CONTAINERS = ("telemetry", "commands", "acknowledgements", "state")
CONTROLLER_CONTAINERS = ("alarms", "audit")
CONTAINERS = DEVICE_CONTAINERS + CONTROLLER_CONTAINERS

_RESERVED_HEADERS = {"x-m2m-origin", "x-m2m-ri", "content-type", "accept"}
_MAX_BODY = 64 * 1024 * 1024


class OM2MError(Exception):
    """A failed CSE operation. ``kind`` is TRANSPORT, HTTP, RSC, DECODE or UNSUPPORTED."""

    def __init__(self, kind: str, message: str, *, request_id: str = "",
                 http_status: Optional[int] = None, rsc: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.request_id = request_id
        self.http_status = http_status
        self.rsc = rsc

    def __str__(self):
        return (f"{self.kind}: {self.args[0]} (http={self.http_status}, "
                f"rsc={self.rsc}, ri={self.request_id})")


class MalformedContent(ValueError):
    """A contentInstance whose ``con`` does not decode to a JSON object."""


def parse_ct(value: Any) -> datetime:
    """Convert a CSE timestamp to UTC. Zone-less values are UTC by deployment rule."""
    if not isinstance(value, str):
        raise ValueError("timestamp is not a string")
    match = re.fullmatch(r"(\d{8}T\d{6})(?:[.,](\d{1,9}))?Z?", value)
    if not match:
        raise ValueError("unrecognised CSE timestamp")
    parsed = datetime.strptime(match.group(1), "%Y%m%dT%H%M%S")
    micros = int((match.group(2) or "0").ljust(6, "0")[:6])
    return parsed.replace(microsecond=micros, tzinfo=timezone.utc)


def unwrap(document: Any, name: str) -> dict:
    """Return the attributes under ``m2m:<name>``."""
    if isinstance(document, dict):
        value = document.get("m2m:" + name)
        if isinstance(value, dict):
            return value
    raise ValueError(f"response has no m2m:{name} object")


def children(attributes: dict, name: str) -> List[dict]:
    """Return child resources of one type from an ``rcn=4`` representation."""
    found = attributes.get("m2m:" + name, [])
    if isinstance(found, dict):
        found = [found]
    if not isinstance(found, list) or not all(isinstance(x, dict) for x in found):
        raise ValueError(f"invalid m2m:{name} children")
    return found


class OM2MClient:
    def __init__(self, *, base_url: str, originator: str, timeout_s: float = 5.0,
                 auth: Optional[Dict[str, str]] = None,
                 device_ae_name: str = "Network_Device",
                 controller_ae_name: str = "Network_Controller",
                 on_request: Optional[Callable[[Dict[str, Any]], None]] = None):
        parts = urlsplit(base_url) if isinstance(base_url, str) else None
        if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or not parts.path.strip("/")):
            raise ValueError("base_url must be an http(s) CSEBase URL without credentials or query")
        if not isinstance(originator, str) or not originator.strip():
            raise ValueError("originator must be nonempty")
        if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
                or not math.isfinite(timeout_s) or timeout_s <= 0):
            raise ValueError("timeout_s must be positive and finite")
        auth = dict(auth or {})
        for key, value in auth.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("auth must map strings to strings")
            if key.strip().lower() in _RESERVED_HEADERS:
                raise ValueError("auth must not override oneM2M protocol headers")
        for value in [originator, *auth, *auth.values()]:
            if "\r" in value or "\n" in value:
                raise ValueError("header values must not contain line breaks")
        if on_request is not None and not callable(on_request):
            raise ValueError("on_request must be callable")
        self._on_request = on_request
        self._scheme, self._host, self._port = parts.scheme, parts.hostname, parts.port
        self._base_path = parts.path.rstrip("/")
        self._originator = originator
        self._auth = auth
        self._timeout_s = float(timeout_s)
        self._parents = {name: self._segment(device_ae_name) for name in DEVICE_CONTAINERS}
        self._parents.update(
            {name: self._segment(controller_ae_name) for name in CONTROLLER_CONTAINERS})

    # Public contract -----------------------------------------------------

    def create_cin(self, container: str, payload: dict) -> CINRecord:
        path = self._container_path(container)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a JSON object")
        try:
            # OM2M decodes request bodies with the JVM's default charset, so only
            # ASCII (with JSON escapes) survives on every host.
            content = json.dumps(payload, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("payload is not JSON serialisable") from exc
        document, ri = self._call("create_cin", "POST", path, self._deadline(),
                                  resource_type=TY_CIN,
                                  body={"m2m:cin": {"cnf": "application/json:0", "con": content}})
        try:
            attributes = dict(unwrap(document, "cin"))
            attributes.setdefault("con", content)
            record = self._record(attributes)
        except ValueError as exc:
            raise self._decode_error(exc, ri, 201, RSC_CREATED)
        if record["payload"] != json.loads(content):
            raise OM2MError("DECODE", "CSE returned different content than was sent",
                            request_id=ri, http_status=201, rsc=RSC_CREATED)
        return record

    def get_latest(self, container: str) -> Optional[CINRecord]:
        path = self._container_path(container)
        deadline = self._deadline()
        for attempt in range(2):
            try:
                document, ri = self._call("get_latest", "GET", path + "/la", deadline)
                break
            except OM2MError as exc:
                # OM2M answers 404 both for an empty container and a missing one.
                if exc.http_status != 404:
                    raise
                parent, parent_ri = self._call("get_latest", "GET", path, deadline)
                try:
                    count = self._count(unwrap(parent, "cnt"))
                except ValueError as bad:
                    raise self._decode_error(bad, parent_ri)
                if count == 0:
                    return None
                # A CIN may have arrived between the two reads: look once more.
                if attempt:
                    raise
        try:
            return self._record(unwrap(document, "cin"))
        except ValueError as exc:
            raise self._decode_error(exc, ri)

    def list_cins(self, container: str, limit: int = 1000) -> List[CINRecord]:
        path = self._container_path(container)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer from 1 to 1000")
        document, ri = self._call("list_cins", "GET", path, self._deadline(),
                                  query="rcn=4")
        try:
            attributes = unwrap(document, "cnt")
            count = self._count(attributes)
            items = children(attributes, "cin")
            seen, unique = set(), {}
            for item in items:
                try:
                    record = self._record(item)
                except MalformedContent:
                    # One bad CIN must not hide the valid ones; its content stays out of the log.
                    if item["ri"] not in seen:
                        _LOG.warning("skipped malformed CIN %s in %s", item["ri"], container)
                    seen.add(item["ri"])
                    continue
                seen.add(record["resource_id"])
                unique[record["resource_id"]] = (parse_ct(item["ct"]), record)
        except ValueError as exc:
            raise self._decode_error(exc, ri)
        # Fewer instances than cni means a truncated list. More is not an error: overlapping
        # creates make OM2M lose cni updates for good, so cni can be too low.
        if len(seen) < count:
            raise OM2MError("UNSUPPORTED",
                            f"incomplete enumeration: {len(seen)} of {count} instances",
                            request_id=ri, http_status=200, rsc=RSC_OK)
        ordered = sorted(unique.values(), key=lambda x: x[1]["resource_id"])
        ordered.sort(key=lambda x: x[0], reverse=True)
        return [record for _, record in ordered[:limit]]

    def get_resource(self, path: str) -> dict:
        return self._call("get_resource", "GET", self._check_path(path), self._deadline())[0]

    def create_subscription(self, container: str, name: str, callback_url: str, *,
                            enc: Optional[dict] = None, exc: Optional[int] = None) -> dict:
        path = self._container_path(container)
        name = self._segment(name)
        parts = urlsplit(callback_url) if isinstance(callback_url, str) else None
        if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username or parts.password or parts.fragment):
            raise ValueError("callback_url must be an http(s) URL without credentials")
        body: Dict[str, Any] = {"rn": name, "nu": [callback_url], "nct": 2}
        if enc is not None:
            if not isinstance(enc, dict) or not enc:
                raise ValueError("enc must be a nonempty object")
            body["enc"] = enc
        if exc is not None:
            if isinstance(exc, bool) or not isinstance(exc, int) or exc < 1:
                raise ValueError("exc must be a positive integer")
            body["exc"] = exc
        return self._call("create_subscription", "POST", path, self._deadline(),
                          resource_type=TY_SUB, body={"m2m:sub": body})[0]

    # Shared internals (also used by om2m.admin) ---------------------------

    def _deadline(self) -> float:
        return time.monotonic() + self._timeout_s

    @staticmethod
    def _segment(value: Any) -> str:
        if not isinstance(value, str) or value in ("", ".", ".."):
            raise ValueError("invalid resource name")
        if re.search(r"[/\\?#%\s\x00-\x1f\x7f]", value):
            raise ValueError("resource names must not contain separators or escapes")
        return value

    @classmethod
    def _check_path(cls, path: Any) -> str:
        if not isinstance(path, str):
            raise ValueError("path must be a string")
        return "/".join(cls._segment(part) for part in path.split("/")) if path else ""

    def _container_path(self, container: Any) -> str:
        if not isinstance(container, str) or container not in self._parents:
            raise ValueError("unknown container")
        return f"{self._parents[container]}/{container}"

    @staticmethod
    def _count(attributes: dict) -> int:
        try:
            return int(attributes["cni"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("container does not report cni")

    @staticmethod
    def _record(attributes: dict) -> CINRecord:
        for key in ("ri", "rn"):
            if not isinstance(attributes.get(key), str) or not attributes[key]:
                raise ValueError(f"contentInstance has no usable {key}")
        created = parse_ct(attributes.get("ct"))
        try:
            payload = json.loads(attributes.get("con"))
        except (TypeError, ValueError, RecursionError):  # the last: nested too deeply
            payload = None
        if not isinstance(payload, dict):
            raise MalformedContent("contentInstance content is not a JSON object")
        return {"resource_id": attributes["ri"], "resource_name": attributes["rn"],
                "payload": payload,
                "created_at": created.isoformat(timespec="milliseconds").replace("+00:00", "Z")}

    @staticmethod
    def _decode_error(cause: Exception, ri: str, status: int = 200, rsc: int = RSC_OK):
        # No cause raised while decoding quotes payload text.
        return OM2MError("DECODE", str(cause), request_id=ri, http_status=status, rsc=rsc)

    def _call(self, operation: str, method: str, path: str, deadline: float, *,
              query: str = "", resource_type: Optional[int] = None, body: Optional[dict] = None
              ) -> Tuple[dict, str]:
        """Perform one request, validate its result, and return (document, request ID).

        ``operation`` is the public method that caused the request.
        """
        status, rsc, raw, ri = self._send(operation, method, path, deadline, query=query,
                                          resource_type=resource_type, body=body)
        want = {"POST": (201, RSC_CREATED), "GET": (200, RSC_OK),
                "PUT": (200, RSC_UPDATED), "DELETE": (200, RSC_DELETED)}[method]
        if status != want[0]:
            raise OM2MError("HTTP", f"{method} was not successful", request_id=ri,
                            http_status=status, rsc=rsc)
        if rsc != want[1]:
            raise OM2MError("RSC", "missing or unexpected oneM2M status", request_id=ri,
                            http_status=status, rsc=rsc)
        if method == "DELETE":
            return {}, ri
        try:
            document = json.loads(raw.decode("utf-8"))
            if not isinstance(document, dict):
                raise ValueError("response body is not a JSON object")
        except ValueError as exc:
            reason = ("response body is not valid UTF-8 JSON"
                      if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)) else str(exc))
            raise OM2MError("DECODE", reason, request_id=ri, http_status=status, rsc=rsc)
        return document, ri

    def _report(self, ri: str, method: str, operation: str, path: str) -> None:
        """Tell the caller about one attempt. No identity, header or payload is passed on."""
        if self._on_request is None:
            return
        try:
            self._on_request({"attempt_id": ri, "started_at_ms": time.time_ns() // 1_000_000,
                              "method": method, "operation": operation, "target": path})
        except Exception:  # noqa: BLE001 - measurement must never stop the request
            _LOG.warning("on_request callback failed for %s", ri)

    def _send(self, operation: str, method: str, path: str, deadline: float, *,
              query: str = "", resource_type: Optional[int] = None, body: Optional[dict] = None
              ) -> Tuple[int, Optional[int], bytes, str]:
        ri = uuid.uuid4().hex
        target = self._base_path + ("/" + quote(path, safe="/~-_.") if path else "")
        if query:
            target += "?" + query
        content_type = "application/json"
        if resource_type is not None:
            content_type += f";ty={resource_type}"
        headers = {**self._auth, "X-M2M-Origin": self._originator, "X-M2M-RI": ri,
                   "Accept": "application/json", "Connection": "close"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("ascii")
            headers["Content-Type"] = content_type
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise OM2MError("TRANSPORT", "deadline exceeded", request_id=ri)
        if self._scheme == "https":
            conn = http.client.HTTPSConnection(self._host, self._port, timeout=remaining,
                                               context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(self._host, self._port, timeout=remaining)
        timer = None
        try:
            conn.connect()
            sock = conn.sock
            # Socket timeouts are per read; the timer bounds the whole exchange.
            timer = threading.Timer(max(0.0, deadline - time.monotonic()),
                                    lambda: _abort(sock))
            timer.daemon = True
            timer.start()
            # OM2M ignores a body that has not arrived when it handles the headers,
            # so both must leave in one write.
            chunks = []
            conn.send = chunks.append
            conn.request(method, target, body=data, headers=headers)
            self._report(ri, method, operation, path)
            sock.sendall(b"".join(chunks))
            response = conn.getresponse()
            raw = response.read(_MAX_BODY + 1)
            if time.monotonic() > deadline:
                raise TimeoutError
        except (OSError, http.client.HTTPException) as exc:
            if time.monotonic() >= deadline or isinstance(exc, TimeoutError):
                message = "deadline exceeded"
            else:
                message = f"connection failed ({type(exc).__name__})"
            raise OM2MError("TRANSPORT", message, request_id=ri) from None
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()
        try:
            rsc = int(response.headers.get("X-M2M-RSC", ""))
        except ValueError:
            rsc = None
        if len(raw) > _MAX_BODY:
            raise OM2MError("DECODE", "response body too large", request_id=ri,
                            http_status=response.status, rsc=rsc)
        echoed = response.headers.get("X-M2M-RI")
        if echoed is not None and echoed.strip() != ri:
            raise OM2MError("RSC", "response belongs to a different request", request_id=ri,
                            http_status=response.status, rsc=rsc)
        return response.status, rsc, raw, ri


def _abort(sock) -> None:
    try:
        sock.shutdown(2)
    except OSError:
        pass

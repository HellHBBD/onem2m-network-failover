"""Controller /healthz probe (CONTRACT §8: probe timeout <= 1 s, no recursive peer queries)."""
import http.client
import json
import time
from typing import Callable, Optional
from urllib.parse import urlsplit
import uuid

PROBE_TIMEOUT_S = 1.0


class ControllerPeer:
    """on_request is called once the connection is open, just before the request is sent."""

    def __init__(self, controller_url: str, timeout_s: float = PROBE_TIMEOUT_S,
                 on_request: Optional[Callable[[dict], None]] = None):
        parts = urlsplit(controller_url)
        self._connection = (http.client.HTTPSConnection if parts.scheme == "https"
                            else http.client.HTTPConnection)
        self._host, self._port = parts.hostname, parts.port
        self._timeout = timeout_s
        self._on_request = on_request

    def healthz(self) -> dict:
        # http.client uses no proxies and follows no redirects: the peer is a fixed local origin.
        conn = self._connection(self._host, self._port, timeout=self._timeout)
        try:
            conn.connect()
            if self._on_request is not None:
                self._on_request({"attempt_id": uuid.uuid4().hex,
                                  "started_at_ms": time.time_ns() // 1_000_000,
                                  "method": "GET", "target": "/healthz"})
            conn.request("GET", "/healthz", headers={"Accept": "application/json"})
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()
        if resp.status != 200:
            raise RuntimeError(f"controller healthz returned {resp.status}")
        body = json.loads(raw.decode("utf-8"))
        if not isinstance(body, dict):
            raise RuntimeError("controller healthz body is not an object")
        return body

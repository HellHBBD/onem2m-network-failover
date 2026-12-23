"""Controller /healthz probe (CONTRACT §8: probe timeout <= 1 s, no recursive peer queries)."""
import json
import urllib.request

PROBE_TIMEOUT_S = 1.0


class ControllerPeer:
    def __init__(self, controller_url: str, timeout_s: float = PROBE_TIMEOUT_S):
        self._url = controller_url.rstrip("/") + "/healthz"
        self._timeout = timeout_s
        # No proxies and no redirects: the peer is a fixed local origin.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def healthz(self) -> dict:
        with self._opener.open(self._url, timeout=self._timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"controller healthz returned {resp.status}")
            body = json.loads(resp.read().decode("utf-8"))
        if not isinstance(body, dict):
            raise RuntimeError("controller healthz body is not an object")
        return body

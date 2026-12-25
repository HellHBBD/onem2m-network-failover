"""HTTP attempt records (CONTRACT §7): one row per request the Device actually sent.

Rows use the format of tests/integration/analysis_evidence.py. The caller labels its requests
with context(); the senders (om2m.client's on_request hook and ControllerPeer) report each send
on the calling thread.
"""
from contextlib import contextmanager
import json
import logging
from pathlib import Path
import threading
from typing import Optional

from .config import ROOT

log = logging.getLogger("device_agent")
DEFAULT_PATH = ROOT / "runtime" / "measurements" / "attempts-device.jsonl"


class AttemptLog:
    def __init__(self, path: Optional[Path] = DEFAULT_PATH):
        self._path = path
        self._lock = threading.Lock()
        self._local = threading.local()
        self.records = []           # kept only without a file (tests)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def context(self, cls: str, run_id: Optional[str], scope: str = "trial"):
        previous = getattr(self._local, "labels", None)
        self._local.labels = (cls, run_id, scope)
        try:
            yield
        finally:
            self._local.labels = previous

    def record(self, attempt: dict, receiver: str) -> None:
        cls, run_id, scope = getattr(self._local, "labels", None) or ("other", None, "trial")
        row = {"attempt_id": attempt["attempt_id"], "run_id": run_id,
               "started_at_ms": attempt["started_at_ms"], "sender": "device", "receiver": receiver,
               "observation": "sender", "class": cls, "scope": scope,
               "method": attempt["method"], "target": attempt["target"]}
        try:
            with self._lock:
                if self._path is None:
                    self.records.append(row)
                else:
                    with open(self._path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(row, separators=(",", ":")) + "\n")
        except OSError as exc:      # recording must never stop the request
            log.error("HTTP attempt not recorded: %s", type(exc).__name__)

    def on_cse_request(self, attempt: dict) -> None:
        """Pass as OM2MClient(on_request=...)."""
        self.record(attempt, "cse")

    def on_peer_request(self, attempt: dict) -> None:
        self.record(attempt, "controller")

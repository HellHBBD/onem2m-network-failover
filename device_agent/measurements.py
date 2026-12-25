"""JSON Lines measurement writer (CONTRACT §7, measurement.schema.json)."""
import json
import logging
from pathlib import Path
import threading
from typing import Optional

from .config import ROOT

log = logging.getLogger("device_agent")
DEFAULT_PATH = ROOT / "runtime" / "measurements" / "device.jsonl"
DEVICE_STAGES = frozenset({"FAULT_INJECTED", "TELEMETRY_SENT", "COMMAND_EXECUTED"})


class MeasurementLog:
    """Append-only, flushed per line, never truncated on reset."""

    def __init__(self, path: Optional[Path] = DEFAULT_PATH):
        self._path = path
        self._lock = threading.Lock()
        self.records = []  # kept only without a file (tests)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, *, run_id: str, stage: str, timestamp_ms: int, outcome: str = "OK",
               event_id: Optional[str] = None, command_id: Optional[str] = None) -> dict:
        if stage not in DEVICE_STAGES:
            raise ValueError(f"stage {stage} is not recorded by the device")
        rec = {
            "run_id": run_id,
            "event_id": event_id,
            "command_id": command_id,
            "source": "device",
            "stage": stage,
            "timestamp_ms": int(timestamp_ms),
            "outcome": outcome,
        }
        line = json.dumps(rec, separators=(",", ":"), ensure_ascii=False)
        with self._lock:
            if self._path is None:
                self.records.append(rec)
            else:
                try:
                    with open(self._path, "a", encoding="utf-8") as fh:
                        fh.write(line + "\n")
                except OSError as exc:  # recording must never interrupt a command
                    log.error("measurement %s not written: %s", stage, type(exc).__name__)
        return rec

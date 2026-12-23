"""JSON Lines measurement writer (CONTRACT §7, measurement.schema.json)."""
import json
from pathlib import Path
import threading
from typing import Optional

from .config import ROOT

DEFAULT_PATH = ROOT / "runtime" / "measurements" / "device.jsonl"
DEVICE_STAGES = frozenset({"FAULT_INJECTED", "TELEMETRY_SENT", "COMMAND_EXECUTED"})


class MeasurementLog:
    """Append-only, flushed per line, never truncated on reset."""

    def __init__(self, path: Optional[Path] = DEFAULT_PATH):
        self._path = path
        self._lock = threading.Lock()
        self.records = []  # in-memory copy, used by tests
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
            self.records.append(rec)
            if self._path is not None:
                with open(self._path, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                    fh.flush()
        return rec

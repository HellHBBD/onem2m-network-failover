"""Simulated A/B path quality and test scenarios (CONTRACT §6).

The simulator only produces measurements. It never changes the active path: that is the
command handler's job. "From the next sample" means the next call to sample() after apply().

A scenario sets both paths at once. A path operation (demo v3) changes only the paths it names.
"""
from dataclasses import dataclass
import random
from typing import Dict, Optional, Tuple

from .clock import iso_ms

SCENARIOS = ("NORMAL", "TRANSIENT", "PERSISTENT", "BOTH_BAD", "STALE_BACKUP", "LINK_DOWN",
             "RECOVERY", "ACK_DROP", "EXECUTION_FAIL", "ACK_NOTIFY_DROP")
# Scenarios that inject a fault; FAULT_INJECTED is recorded at the first affected sample.
FAULT_SCENARIOS = frozenset(SCENARIOS) - {"NORMAL", "RECOVERY"}
# Path operations: name -> (paths, whether they become abnormal).
PATH_OPERATIONS = {
    "FAULT_A": (("A",), True), "FAULT_B": (("B",), True), "FAULT_ALL": (("A", "B"), True),
    "RECOVER_A": (("A",), False), "RECOVER_B": (("B",), False), "RECOVER_ALL": (("A", "B"), False),
}
# Scenarios that behave like PERSISTENT on the measurement side.
PERSISTENT_LIKE = frozenset({"PERSISTENT", "ACK_DROP", "EXECUTION_FAIL", "ACK_NOTIFY_DROP"})


@dataclass
class _Measurement:
    latency_ms: float
    packet_loss_pct: float
    status: str
    measured_at_ms: int

    def as_payload(self) -> Dict:
        return {
            "latency_ms": self.latency_ms,
            "packet_loss_pct": self.packet_loss_pct,
            "status": self.status,
            "measured_at": iso_ms(self.measured_at_ms),
        }


class PathSimulator:
    """Deterministic for a given seed. Not thread-safe: the agent serializes access."""

    def __init__(self, seed: Optional[int] = None, freshness_ms: int = 3000):
        self._rng = random.Random(seed)
        self._freshness_ms = freshness_ms
        self.reset()

    def reset(self) -> None:
        self.scenario = "NORMAL"
        self._a_mode = "normal"          # normal | abnormal | down
        self._b_mode = "normal"          # normal | abnormal | stale
        self._transient_left = 0
        self._stale_pending_a = False    # STALE_BACKUP: A turns abnormal once B age > freshness
        self._awaiting_onset = False
        self._last: Dict[str, Optional[_Measurement]] = {"A": None, "B": None}

    # --- scenario control -------------------------------------------------
    def apply(self, scenario: str) -> None:
        if scenario not in SCENARIOS:
            raise ValueError(f"unknown scenario {scenario!r}")
        self.scenario = scenario
        self._transient_left = 0
        self._stale_pending_a = False
        if scenario in ("NORMAL", "RECOVERY"):
            self._a_mode, self._b_mode = "normal", "normal"
        elif scenario == "TRANSIENT":
            self._a_mode, self._b_mode = "normal", "normal"
            self._transient_left = 1
        elif scenario in PERSISTENT_LIKE:
            self._a_mode, self._b_mode = "abnormal", "normal"
        elif scenario == "BOTH_BAD":
            self._a_mode, self._b_mode = "abnormal", "abnormal"
        elif scenario == "LINK_DOWN":
            self._a_mode, self._b_mode = "down", "normal"
        elif scenario == "STALE_BACKUP":
            self._a_mode, self._b_mode = "normal", "stale"
            self._stale_pending_a = True
        self._awaiting_onset = scenario in FAULT_SCENARIOS

    def apply_path_operation(self, operation: str) -> bool:
        """Change only the named paths. Return False when they already have that quality."""
        paths, faulty = PATH_OPERATIONS[operation]
        changed = False
        if "A" in paths:
            # Any abnormal kind counts as faulted; pending scenario effects on A are superseded.
            is_faulty = self._a_mode != "normal"
            if is_faulty != faulty or self._transient_left or self._stale_pending_a:
                self._a_mode = "abnormal" if faulty else "normal"
                self._transient_left = 0
                self._stale_pending_a = False
                changed = True
        if "B" in paths:
            wanted = "abnormal" if faulty else "normal"
            if self._b_mode != wanted:
                self._b_mode = wanted
                self._stale_pending_a = False      # its trigger, a stale B, no longer exists
                changed = True
        if changed:
            self.scenario = operation
            still_faulty = self._a_mode != "normal" or self._b_mode == "abnormal"
            self._awaiting_onset = faulty or (self._awaiting_onset and still_faulty)
        return changed

    # --- sampling ---------------------------------------------------------
    def _healthy(self, now_ms: int) -> _Measurement:
        return _Measurement(round(self._rng.uniform(15, 40), 1), round(self._rng.uniform(0, 1), 2), "UP", now_ms)

    def _abnormal(self, now_ms: int) -> _Measurement:
        return _Measurement(round(self._rng.uniform(180, 260), 1), round(self._rng.uniform(12, 25), 2), "UP", now_ms)

    def _down(self, now_ms: int) -> _Measurement:
        return _Measurement(round(self._rng.uniform(15, 40), 1), 100.0, "DOWN", now_ms)

    def sample(self, now_ms: int) -> Tuple[Dict, bool]:
        """Return (paths payload, fault_onset). fault_onset is True on the first affected sample."""
        affected = False

        # B first: STALE_BACKUP needs B's age to decide whether A's anomaly starts.
        if self._b_mode == "stale" and self._last["B"] is not None:
            b = self._last["B"]                    # values and measured_at frozen
        elif self._b_mode == "abnormal":
            b = self._abnormal(now_ms)
            affected = True
        else:
            b = self._healthy(now_ms)

        if self._stale_pending_a and now_ms - b.measured_at_ms > self._freshness_ms:
            self._stale_pending_a = False
            self._a_mode = "abnormal"

        if self._transient_left > 0:
            self._transient_left -= 1
            a = self._abnormal(now_ms)
            affected = True
        elif self._a_mode == "abnormal":
            a = self._abnormal(now_ms)
            affected = True
        elif self._a_mode == "down":
            a = self._down(now_ms)
            affected = True
        else:
            a = self._healthy(now_ms)
        self._last = {"A": a, "B": b}

        onset = False
        if self._awaiting_onset and affected:
            self._awaiting_onset = False
            onset = True
        return {"A": a.as_payload(), "B": b.as_payload()}, onset

    def latest(self, path: str) -> Optional[Dict]:
        measurement = self._last[path]
        return None if measurement is None else measurement.as_payload()

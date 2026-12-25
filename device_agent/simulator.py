"""Simulated A/B path quality and test scenarios (CONTRACT §6).

The simulator only produces measurements. It never changes the active path: that is the
command handler's job. "From the next sample" means the next call to sample() after apply().
"""
from dataclasses import dataclass
import random
from typing import Dict, Optional, Tuple

from .clock import iso_ms

SCENARIOS = ("NORMAL", "TRANSIENT", "PERSISTENT", "BOTH_BAD", "STALE_BACKUP", "LINK_DOWN",
             "RECOVERY", "ACK_DROP", "EXECUTION_FAIL", "ACK_NOTIFY_DROP")
# Scenarios that inject a fault; FAULT_INJECTED is recorded at the first affected sample.
FAULT_SCENARIOS = frozenset(SCENARIOS) - {"NORMAL", "RECOVERY"}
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
        self._last_b: Optional[_Measurement] = None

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
        if self._b_mode == "stale" and self._last_b is not None:
            b = self._last_b                       # values and measured_at frozen
        elif self._b_mode == "abnormal":
            b = self._abnormal(now_ms)
            affected = True
        else:
            b = self._healthy(now_ms)
        self._last_b = b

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

        onset = False
        if self._awaiting_onset and affected:
            self._awaiting_onset = False
            onset = True
        return {"A": a.as_payload(), "B": b.as_payload()}, onset

    def latest_b(self) -> Optional[Dict]:
        return None if self._last_b is None else self._last_b.as_payload()

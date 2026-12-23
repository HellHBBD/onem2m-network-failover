"""Device Agent core: lifecycle barrier, telemetry generation and command execution.

Implements CONTRACT §3 (payloads), §4.4 (device-side command checks), §6 (scenarios),
§7 (device measurements) and §8 (prepare/resume/pause, peer probing, generation checks).

External dependencies are injected so the agent runs against fakes until A's platform
work is verified:
  cse   - object with create_cin(container, payload) and list_cins(container, limit)
          (om2m.client.OM2MClient from A, or a fake with the same methods)
  peer  - object with healthz() -> dict for the Controller; raises on failure/timeout
"""
import logging
import threading
import uuid
from typing import Callable, Dict, Optional

from . import errors
from .clock import SystemClock, iso_ms, parse_iso_ms
from .measurements import MeasurementLog
from .payloads import canonical, command_errors, path_healthy, scenario_request_errors
from .simulator import SCENARIOS, PathSimulator

log = logging.getLogger("device_agent")

HANDOVER_MS = 5000          # §8: wait up to 5 s after resume for Controller ready on the same run
PUBLISH_ATTEMPTS = 3        # §3: bounded retry of the same result, no re-execution
PUBLISH_BUDGET_MS = 5000


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


class DeviceAgent:
    def __init__(self, settings, cse, peer, *, clock=None, measurements: Optional[MeasurementLog] = None,
                 seed: Optional[int] = None, id_factory: Callable[[str], str] = _new_id):
        self.settings = settings
        self.cse = cse
        self.peer = peer
        self.clock = clock or SystemClock()
        self.measurements = measurements or MeasurementLog()
        self._new_id = id_factory
        self._sim = PathSimulator(seed=seed, freshness_ms=settings.freshness_ms)

        self._state_lock = threading.RLock()     # protects the fields below
        self._command_lock = threading.Lock()    # serializes command processing and prepare
        self._busy = False                       # a prepare/resume/scenario is in progress

        self.callback_ready = False
        self._paused = True
        self._run_id: Optional[str] = None
        self._prepared = False
        self._resumed = False
        self._generation = 0
        self._handover_deadline: Optional[int] = None
        self._controller_ready_seen = False
        self._reset_run_fields()

    # ------------------------------------------------------------------ helpers
    def _reset_run_fields(self) -> None:
        self._sequence = 0
        self.active_path = "A"
        self.last_command_id: Optional[str] = None
        self._executed: Dict[str, dict] = {}      # command_id -> {"canon", "ack", "ack_dropped"}
        self._processed_rids = set()              # command CIN resource IDs already handled
        self._ack_drop = False
        self._exec_fail = False
        self._sim.reset()

    def _begin(self) -> None:
        with self._state_lock:
            if self._busy:
                raise errors.conflict("a lifecycle or scenario operation is in progress")
            self._busy = True

    def _end(self) -> None:
        with self._state_lock:
            self._busy = False

    def _publish(self, container: str, payload: dict) -> bool:
        """Create a CIN, retrying the same payload a bounded number of times."""
        start = self.clock.mono_ms()
        for attempt in range(1, PUBLISH_ATTEMPTS + 1):
            try:
                self.cse.create_cin(container, payload)
                return True
            except Exception as exc:  # OM2MError or transport failure
                log.warning("publish %s failed (attempt %d): %s", container, attempt,
                            getattr(exc, "kind", type(exc).__name__))
                if self.clock.mono_ms() - start >= PUBLISH_BUDGET_MS:
                    break
        return False

    def _thresholds(self) -> dict:
        s = self.settings
        return {"latency_ms": s.latency_threshold_ms, "loss_pct": s.packet_loss_threshold_pct,
                "freshness_ms": s.freshness_ms}

    def _controller_ready_on(self, run_id: str) -> bool:
        try:
            h = self.peer.healthz()
        except Exception:
            return False
        return isinstance(h, dict) and h.get("run_id") == run_id and h.get("run_ready") is True

    # ---------------------------------------------------------------- lifecycle
    def healthz(self) -> dict:
        with self._state_lock:
            return {"callback_ready": self.callback_ready,
                    "run_ready": self._resumed and not self._paused,
                    "run_id": self._run_id}

    def pause(self) -> dict:
        """Idempotent. Stops telemetry and command execution; invalidates in-flight work."""
        with self._state_lock:
            self._generation += 1
            self._paused = True
            self._resumed = False
            self._prepared = False
            self._handover_deadline = None
        return {"paused": True}

    def prepare(self, run_id: str) -> dict:
        self._begin()
        try:
            with self._state_lock:
                if not self._paused:
                    raise errors.conflict("device must be paused before prepare")
            # Same serialization as commands: wait for in-flight execution to finish.
            with self._command_lock:
                with self._state_lock:
                    self._generation += 1
                    self._run_id = run_id
                    self._prepared = False
                    self._resumed = False
                    self._controller_ready_seen = False
                    self._reset_run_fields()
                    state = {"run_id": run_id, "active_path": "A", "last_command_id": None,
                             "timestamp": iso_ms(self.clock.now_ms())}
                if not self._publish("state", state):
                    raise errors.dependency_unavailable("initial state could not be published")
                with self._state_lock:
                    if self._run_id != run_id:
                        raise errors.conflict("run changed during prepare")
                    self._prepared = True
            log.info("prepared run %s", run_id)
            return {"run_id": run_id, "prepared": True}
        finally:
            self._end()

    def resume(self, run_id: str) -> dict:
        self._begin()
        try:
            with self._state_lock:
                if not self._prepared or self._run_id != run_id or self._resumed:
                    raise errors.conflict("run is not prepared for resume")
                self._paused = False
                self._resumed = True
                self._controller_ready_seen = False
                self._handover_deadline = self.clock.mono_ms() + HANDOVER_MS
            log.info("resumed run %s", run_id)
            return {"run_id": run_id, "ready": True}
        finally:
            self._end()

    def peer_tick(self) -> None:
        """Called every second. Pauses on peer restart, mismatch, timeout or failed handover."""
        with self._state_lock:
            if not self._resumed or self._paused:
                return
            run_id, gen, seen, deadline = (self._run_id, self._generation,
                                           self._controller_ready_seen, self._handover_deadline)
        try:
            h = self.peer.healthz()
            ok_run = isinstance(h, dict) and h.get("run_id") == run_id
            ready = ok_run and h.get("run_ready") is True
        except Exception:
            ok_run = ready = False
        reason = None
        if not seen:
            if ready:
                with self._state_lock:
                    if self._generation == gen:
                        self._controller_ready_seen = True
                return
            if not ok_run:
                reason = "controller unreachable or on another run during handover"
            elif self.clock.mono_ms() > deadline:
                reason = "controller handover timed out"
        elif not ready:
            reason = "controller not ready on this run"
        if reason:
            with self._state_lock:
                if self._generation != gen:
                    return
            log.warning("pausing: %s", reason)
            self.pause()

    # ---------------------------------------------------------------- scenarios
    def apply_scenario(self, body) -> dict:
        """Validation order after token/test-mode checks: body, conflict, readiness, run match."""
        problem = scenario_request_errors(body, SCENARIOS)
        if problem:
            raise errors.invalid(problem)
        self._begin()
        try:
            with self._state_lock:
                if not (self._resumed and not self._paused):
                    raise errors.not_ready()
                if body["run_id"] != self._run_id:
                    raise errors.conflict("run_id does not match the current run")
                scenario = body["scenario"]
                self._sim.apply(scenario)
                self._ack_drop = scenario == "ACK_DROP"
                self._exec_fail = scenario == "EXECUTION_FAIL"
                applied_at = iso_ms(self.clock.now_ms())
            log.info("scenario %s applied to run %s", scenario, body["run_id"])
            return {"run_id": body["run_id"], "scenario": scenario, "applied_at": applied_at}
        finally:
            self._end()

    # ---------------------------------------------------------------- telemetry
    def telemetry_tick(self) -> Optional[dict]:
        """Generate and publish one sample. Returns the payload (or None when not running)."""
        with self._state_lock:
            if not self._resumed or self._paused:
                return None
            gen, run_id = self._generation, self._run_id
            self._sequence += 1
            now = self.clock.now_ms()
            paths, onset = self._sim.sample(now)
            payload = {
                "run_id": run_id,
                "event_id": self._new_id("evt"),
                "sequence": self._sequence,
                "timestamp": iso_ms(now),
                "active_path": self.active_path,
                "paths": paths,
            }
        if onset:
            self.measurements.record(run_id=run_id, stage="FAULT_INJECTED", timestamp_ms=now,
                                     event_id=payload["event_id"])
        with self._state_lock:
            if self._generation != gen:
                return None
        t0 = self.clock.now_ms()
        self.measurements.record(run_id=run_id, stage="TELEMETRY_SENT", timestamp_ms=t0,
                                 event_id=payload["event_id"])
        try:
            self.cse.create_cin("telemetry", payload)
        except Exception as exc:
            log.warning("telemetry %s not published: %s", payload["sequence"],
                        getattr(exc, "kind", type(exc).__name__))
        return payload

    # ----------------------------------------------------------------- commands
    def process_commands(self) -> int:
        """Retrieve command CINs from the CSE and handle new current-run ones.

        Notification bodies are only hints (callback trust): the authoritative command is
        always re-read from the configured CSE. Returns the number of commands handled.
        """
        with self._command_lock:
            with self._state_lock:
                if not self._prepared or self._run_id is None:
                    return 0
                run_id = self._run_id
            try:
                records = self.cse.list_cins("commands", self.settings.mni["commands"])
            except Exception as exc:
                log.warning("command retrieval failed: %s", getattr(exc, "kind", type(exc).__name__))
                return 0
            handled = 0
            for rec in sorted(records, key=lambda r: (parse_iso_ms(r["created_at"]), r["resource_id"])):
                rid = rec["resource_id"]
                if rid in self._processed_rids:
                    continue
                payload = rec.get("payload")
                if not isinstance(payload, dict) or payload.get("run_id") != run_id:
                    self._processed_rids.add(rid)       # other run or unidentifiable: ignore
                    continue
                problem = command_errors(payload)
                if problem:
                    log.warning("rejected command CIN %s: %s", rid, problem)
                    self._processed_rids.add(rid)
                    continue
                if self._handle_command(payload):
                    self._processed_rids.add(rid)
                    handled += 1
            return handled

    def _handle_command(self, cmd: dict) -> bool:
        """Return True when the command reached a final outcome (executed, resent or rejected)."""
        cid = cmd["command_id"]
        canon = canonical(cmd)
        prior = self._executed.get(cid)
        if prior is not None:
            if prior["canon"] != canon:
                log.warning("rejected command %s: same ID with a different payload", cid)
                return True
            if not prior["ack_dropped"]:
                self._publish("acknowledgements", prior["ack"])   # reuse the original ACK
            log.info("duplicate command %s: original ACK reused, not executed again", cid)
            return True

        with self._state_lock:
            gen, run_id = self._generation, self._run_id
            if self.active_path != "A":
                log.warning("rejected command %s: device is not on path A", cid)
                return True

        # §8: obtain a same-run, ready Controller health response before modifying state.
        if not self._controller_ready_on(run_id):
            log.warning("deferred command %s: controller not ready on run %s", cid, run_id)
            return False

        with self._state_lock:
            if self._generation != gen or self._paused:
                log.warning("dropped command %s: run generation changed", cid)
                return False
            now = self.clock.now_ms()
            b_ok = path_healthy(self._sim.latest_b(), now, **self._thresholds())
            fail_reason = None
            if self._exec_fail:
                self._exec_fail = False
                fail_reason = "simulated execution failure"
            elif not b_ok:
                fail_reason = "backup path B is not healthy or not fresh"
            if fail_reason is None:
                self.active_path = "B"
                self.last_command_id = cid
                state = {"run_id": run_id, "active_path": "B", "last_command_id": cid,
                         "timestamp": iso_ms(now)}
            else:
                state = {"run_id": run_id, "active_path": "A", "last_command_id": None,
                         "timestamp": iso_ms(now)}
            ack_dropped = fail_reason is None and self._ack_drop
            if ack_dropped:
                self._ack_drop = False
        self.measurements.record(run_id=run_id, stage="COMMAND_EXECUTED", timestamp_ms=now,
                                 outcome="OK" if fail_reason is None else "FAILED",
                                 event_id=cmd["trigger_event_id"], command_id=cid)

        # Order: local state (done) -> state CIN -> ACK CIN.
        if not self._publish("state", state):
            log.error("state for command %s could not be published", cid)
        ack_ts = max(self.clock.now_ms(), parse_iso_ms(state["timestamp"]))
        if fail_reason is None:
            ack = {"run_id": run_id, "command_id": cid, "status": "SUCCESS", "active_path": "B",
                   "message": "switched to path B", "timestamp": iso_ms(ack_ts)}
        else:
            ack = {"run_id": run_id, "command_id": cid, "status": "FAILED", "active_path": "A",
                   "message": fail_reason, "timestamp": iso_ms(ack_ts)}
        self._executed[cid] = {"canon": canon, "ack": ack, "ack_dropped": ack_dropped}
        if ack_dropped:
            log.info("ACK_DROP: ACK for command %s intentionally not created", cid)
        elif not self._publish("acknowledgements", ack):
            log.error("ACK for command %s could not be published", cid)
        return True

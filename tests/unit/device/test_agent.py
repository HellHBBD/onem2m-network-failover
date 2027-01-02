"""Device Agent unit tests: lifecycle (§8), scenarios (§6), commands/ACK/state (§3, §4.4, §9)."""
import threading
import unittest

from device_agent.agent import DeviceAgent
from device_agent.errors import ApiError
from device_agent.measurements import MeasurementLog
from tests.unit.device.fakes import FakeCSE, FakeClock, FakePeer, settings
from tests.integration.analysis_evidence import normalize
from tests.unit.device.schema import assert_valid


class AgentTestCase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.cse = FakeCSE(self.clock)
        self.peer = FakePeer()
        self.log = MeasurementLog(path=None)
        n = iter(range(1, 10_000))
        self.agent = DeviceAgent(settings(), self.cse, self.peer, clock=self.clock,
                                 measurements=self.log, seed=7, id_factory=lambda p: f"{p}-{next(n)}")
        self.agent.callback_ready = True

    def start_run(self, run_id="run-1"):
        self.agent.pause()
        self.agent.prepare(run_id)
        self.agent.resume(run_id)
        self.peer.response = {"callback_ready": True, "run_ready": True, "run_id": run_id}
        self.agent.peer_tick()
        return run_id

    def tick(self, n=1):
        out = []
        for _ in range(n):
            self.clock.advance(1000)
            out.append(self.agent.telemetry_tick())
        return out

    def send_command(self, run_id="run-1", command_id="cmd-1", **overrides):
        latest = self.cse.payloads("telemetry")[-1]
        cmd = {"run_id": run_id, "command_id": command_id, "action": "SWITCH_PATH", "from_path": "A",
               "target_path": "B", "trigger_event_id": latest["event_id"],
               "issued_at": latest["timestamp"]}
        cmd.update(overrides)
        self.clock.advance(50)
        self.cse.create_cin("commands", cmd)
        self.clock.advance(50)
        return cmd


class LifecycleTests(AgentTestCase):
    def test_starts_paused_without_run(self):
        self.assertEqual(self.agent.healthz(), {"callback_ready": True, "run_ready": False, "run_id": None})
        self.assertIsNone(self.agent.telemetry_tick())

    def test_prepare_publishes_initial_state_and_resume_enables_telemetry(self):
        self.agent.pause()
        self.assertEqual(self.agent.prepare("run-1"), {"run_id": "run-1", "prepared": True})
        state = self.cse.payloads("state")[-1]
        assert_valid("state", state)
        self.assertEqual((state["active_path"], state["last_command_id"]), ("A", None))
        self.assertEqual(self.agent.healthz()["run_ready"], False)
        self.assertIsNone(self.tick()[0])          # prepared but not resumed: no telemetry
        self.assertEqual(self.agent.resume("run-1"), {"run_id": "run-1", "ready": True})
        assert_valid("reset-response", {"run_id": "run-1", "ready": True})
        sample = self.tick()[0]
        assert_valid("telemetry", sample)
        self.assertEqual(sample["sequence"], 1)

    def test_resume_requires_matching_prepared_run(self):
        self.agent.pause()
        with self.assertRaises(ApiError) as ctx:
            self.agent.resume("run-1")
        self.assertEqual(ctx.exception.status, 409)
        self.agent.prepare("run-1")
        with self.assertRaises(ApiError):
            self.agent.resume("run-2")

    def test_prepare_requires_pause(self):
        self.start_run()
        with self.assertRaises(ApiError) as ctx:
            self.agent.prepare("run-2")
        self.assertEqual(ctx.exception.status, 409)

    def test_prepare_fails_when_state_cannot_be_published(self):
        self.agent.pause()
        self.cse.fail.add("state")
        with self.assertRaises(ApiError) as ctx:
            self.agent.prepare("run-1")
        self.assertEqual(ctx.exception.code, "DEPENDENCY_UNAVAILABLE")
        with self.assertRaises(ApiError):
            self.agent.resume("run-1")

    def test_new_run_resets_sequence_and_path(self):
        self.start_run("run-1")
        self.tick(3)
        self.start_run("run-2")
        sample = self.tick()[0]
        self.assertEqual((sample["run_id"], sample["sequence"], sample["active_path"]), ("run-2", 1, "A"))

    def test_handover_timeout_pauses(self):
        self.agent.pause()
        self.agent.prepare("run-1")
        self.agent.resume("run-1")
        self.peer.response = {"callback_ready": True, "run_ready": False, "run_id": "run-1"}
        self.agent.peer_tick()
        self.assertTrue(self.agent.healthz()["run_ready"])
        self.clock.advance(5001)
        self.agent.peer_tick()
        self.assertFalse(self.agent.healthz()["run_ready"])

    def test_peer_mismatch_or_timeout_after_ready_pauses(self):
        self.start_run()
        self.peer.response = {"callback_ready": True, "run_ready": True, "run_id": "other"}
        self.agent.peer_tick()
        self.assertFalse(self.agent.healthz()["run_ready"])
        self.start_run("run-2")
        self.peer.response = TimeoutError()
        self.agent.peer_tick()
        self.assertFalse(self.agent.healthz()["run_ready"])
        self.assertIsNone(self.tick()[0])


class ScenarioTests(AgentTestCase):
    def test_scenario_validation_order(self):
        with self.assertRaises(ApiError) as ctx:
            self.agent.apply_scenario({"run_id": "run-1"})
        self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(ApiError) as ctx:
            self.agent.apply_scenario({"run_id": "run-1", "scenario": "PERSISTENT"})
        self.assertEqual(ctx.exception.status, 503)
        self.start_run()
        with self.assertRaises(ApiError) as ctx:
            self.agent.apply_scenario({"run_id": "other", "scenario": "PERSISTENT"})
        self.assertEqual(ctx.exception.status, 409)

    def test_persistent_marks_fault_onset_on_next_sample(self):
        run = self.start_run()
        self.tick(2)
        resp = self.agent.apply_scenario({"run_id": run, "scenario": "PERSISTENT"})
        assert_valid("scenario-response", resp)
        samples = self.tick(3)
        for s in samples:
            self.assertGreaterEqual(s["paths"]["A"]["latency_ms"], 100)
            self.assertEqual(s["active_path"], "A")
        faults = [m for m in self.log.records if m["stage"] == "FAULT_INJECTED"]
        self.assertEqual(len(faults), 1)
        self.assertEqual(faults[0]["event_id"], samples[0]["event_id"])
        for m in self.log.records:
            assert_valid("measurement", m)

    def test_transient_is_single_abnormal_sample(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "TRANSIENT"})
        a = [s["paths"]["A"]["latency_ms"] for s in self.tick(4)]
        self.assertGreaterEqual(a[0], 100)
        self.assertTrue(all(x < 100 for x in a[1:]))

    def test_stale_backup_freezes_b_then_starts_a_fault(self):
        run = self.start_run()
        self.tick()
        self.agent.apply_scenario({"run_id": run, "scenario": "STALE_BACKUP"})
        samples = self.tick(5)
        frozen = {s["paths"]["B"]["measured_at"] for s in samples}
        self.assertEqual(len(frozen), 1)
        a = [s["paths"]["A"]["latency_ms"] for s in samples]
        # B frozen at t; A turns abnormal once B age > 3000 ms (4th sample after freeze).
        self.assertTrue(all(x < 100 for x in a[:3]))
        self.assertTrue(all(x >= 100 for x in a[3:]))
        onset = [m for m in self.log.records if m["stage"] == "FAULT_INJECTED"]
        self.assertEqual(onset[0]["event_id"], samples[3]["event_id"])

    def test_link_down_and_both_bad(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "LINK_DOWN"})
        s = self.tick()[0]
        self.assertEqual((s["paths"]["A"]["status"], s["paths"]["B"]["status"]), ("DOWN", "UP"))
        self.agent.apply_scenario({"run_id": run, "scenario": "BOTH_BAD"})
        s = self.tick()[0]
        self.assertGreaterEqual(s["paths"]["B"]["latency_ms"], 100)


class PathOperationTests(AgentTestCase):
    def quality(self):
        paths = self.tick()[0]["paths"]
        return "".join(name for name in "AB" if paths[name]["latency_ms"] >= 100)

    def operate(self, scenario):
        reply = self.agent.apply_scenario({"run_id": "run-1", "scenario": scenario})
        assert_valid("scenario-response", reply)
        return reply["changed"]

    def test_every_combination_is_reachable_and_paths_are_independent(self):
        self.start_run()
        for scenario, changed, faulty in (
                ("FAULT_A", True, "A"), ("FAULT_B", True, "AB"), ("RECOVER_A", True, "B"),
                ("FAULT_B", False, "B"), ("FAULT_ALL", True, "AB"), ("RECOVER_B", True, "A"),
                ("RECOVER_B", False, "A"), ("RECOVER_ALL", True, ""), ("RECOVER_ALL", False, ""),
                ("FAULT_ALL", True, "AB"), ("FAULT_A", False, "AB")):
            with self.subTest(scenario=scenario, faulty=faulty):
                self.assertEqual(self.operate(scenario), changed)
                self.assertEqual(self.quality(), faulty)
        self.assertEqual(len(self.cse.payloads("state")), 1)      # no path or state change

    def test_path_operations_combine_with_scenarios(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "LINK_DOWN"})
        self.assertFalse(self.operate("FAULT_A"))                 # DOWN already counts as faulted
        self.operate("FAULT_B")
        paths = self.tick()[0]["paths"]
        self.assertEqual(paths["A"]["status"], "DOWN")
        self.agent.apply_scenario({"run_id": run, "scenario": "STALE_BACKUP"})
        self.tick(2)
        self.assertTrue(self.operate("RECOVER_B"))                # fresh again, so A never degrades
        self.assertEqual([self.quality() for _ in range(5)], [""] * 5)
        self.agent.apply_scenario({"run_id": run, "scenario": "TRANSIENT"})
        self.assertTrue(self.operate("RECOVER_A"))
        self.assertEqual(self.quality(), "")

    def test_fault_onset_is_recorded_once_per_effective_fault(self):
        self.start_run()
        self.operate("FAULT_B")
        self.operate("FAULT_B")
        first = self.tick(2)[0]
        self.operate("RECOVER_B")
        self.operate("FAULT_A")
        self.operate("RECOVER_A")                                 # never reached a sample
        self.tick()
        faults = [m["event_id"] for m in self.log.records if m["stage"] == "FAULT_INJECTED"]
        self.assertEqual(faults, [first["event_id"]])

    def test_path_operation_keeps_an_armed_execution_failure(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "EXECUTION_FAIL"})
        self.operate("RECOVER_A")
        self.operate("FAULT_A")
        self.tick()
        self.send_command()
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("acknowledgements")[-1]["status"], "FAILED")


class CommandTests(AgentTestCase):
    BACK = {"command_id": "cmd-2", "from_path": "B", "target_path": "A"}

    def switched_to_b(self):
        self.start_run()
        self.tick()
        first = self.send_command()
        self.agent.process_commands()
        self.tick()
        return first

    def test_switch_back_to_a_names_its_own_command(self):
        first = self.switched_to_b()
        self.send_command(**self.BACK)
        self.assertEqual(self.agent.process_commands(), 1)
        state, ack = self.cse.payloads("state")[-1], self.cse.payloads("acknowledgements")[-1]
        assert_valid("state", state)
        assert_valid("ack", ack)
        self.assertEqual((state["active_path"], state["last_command_id"]), ("A", "cmd-2"))
        self.assertEqual((ack["status"], ack["active_path"], ack["command_id"]), ("SUCCESS", "A", "cmd-2"))
        # A late duplicate of the first command repeats its ACK and moves nothing.
        self.cse.create_cin("commands", dict(first))
        self.agent.process_commands()
        acks = self.cse.payloads("acknowledgements")
        self.assertEqual(acks[-1], acks[0])
        self.assertEqual(self.agent.active_path, "A")
        self.assertEqual(len([m for m in self.log.records if m["stage"] == "COMMAND_EXECUTED"]), 2)

    def test_failed_switch_back_keeps_b_and_its_command(self):
        self.switched_to_b()
        self.agent.apply_scenario({"run_id": "run-1", "scenario": "FAULT_ALL"})
        self.tick()
        self.send_command(**self.BACK)
        self.agent.process_commands()
        state, ack = self.cse.payloads("state")[-1], self.cse.payloads("acknowledgements")[-1]
        self.assertEqual((state["active_path"], state["last_command_id"]), ("B", "cmd-1"))
        self.assertEqual((ack["status"], ack["active_path"]), ("FAILED", "B"))
        self.assertIn("path A", ack["message"])

    def test_command_from_the_wrong_path_or_to_the_same_path_is_rejected(self):
        self.start_run()
        self.tick()
        self.send_command(**self.BACK)                            # the Device is on A
        self.send_command(command_id="cmd-3", target_path="A")
        self.send_command(command_id="cmd-4", target_path="C")
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("acknowledgements"), [])
        self.assertEqual(self.agent.active_path, "A")

    def test_success_publishes_state_then_ack_once(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "PERSISTENT"})
        self.tick(3)
        cmd = self.send_command()
        self.assertEqual(self.agent.process_commands(), 1)
        state, ack = self.cse.payloads("state")[-1], self.cse.payloads("acknowledgements")[-1]
        assert_valid("state", state)
        assert_valid("ack", ack)
        self.assertEqual((state["active_path"], state["last_command_id"]), ("B", "cmd-1"))
        self.assertEqual((ack["status"], ack["active_path"], ack["command_id"]), ("SUCCESS", "B", "cmd-1"))
        self.assertLessEqual(state["timestamp"], ack["timestamp"])
        self.assertGreaterEqual(state["timestamp"], cmd["issued_at"])
        executed = [m for m in self.log.records if m["stage"] == "COMMAND_EXECUTED"]
        self.assertEqual(len(executed), 1)
        self.assertEqual(executed[0]["event_id"], cmd["trigger_event_id"])
        assert_valid("measurement", executed[0])
        self.assertEqual(self.tick()[0]["active_path"], "B")
        # Re-processing the same CIN does nothing.
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(len(self.cse.payloads("acknowledgements")), 1)

    def test_duplicate_command_reuses_ack_without_reexecution(self):  # F07
        self.start_run()
        self.tick()
        cmd = self.send_command()
        self.agent.process_commands()
        self.cse.create_cin("commands", dict(cmd))
        self.agent.process_commands()
        acks = self.cse.payloads("acknowledgements")
        self.assertEqual(len(acks), 2)
        self.assertEqual(acks[0], acks[1])
        self.assertEqual(len([m for m in self.log.records if m["stage"] == "COMMAND_EXECUTED"]), 1)

    def test_same_id_different_payload_rejected(self):
        self.start_run()
        self.tick()
        cmd = self.send_command()
        self.agent.process_commands()
        self.cse.create_cin("commands", {**cmd, "issued_at": "2026-01-01T00:00:00.500Z"})
        self.agent.process_commands()
        self.assertEqual(len(self.cse.payloads("acknowledgements")), 1)

    def test_other_run_and_invalid_commands_ignored(self):
        self.start_run()
        self.tick()
        self.send_command(run_id="old-run")
        self.send_command(command_id="cmd-x", action="REBOOT")
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(self.cse.payloads("acknowledgements"), [])
        self.assertEqual(self.tick()[0]["active_path"], "A")

    def test_unhealthy_backup_fails_with_a_state_before_ack(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "BOTH_BAD"})
        self.tick(3)
        self.send_command()
        self.agent.process_commands()
        state, ack = self.cse.payloads("state")[-1], self.cse.payloads("acknowledgements")[-1]
        self.assertEqual((state["active_path"], state["last_command_id"]), ("A", None))
        self.assertEqual((ack["status"], ack["active_path"]), ("FAILED", "A"))
        assert_valid("ack", ack)

    def test_stale_backup_fails(self):
        run = self.start_run()
        self.tick()
        self.agent.apply_scenario({"run_id": run, "scenario": "STALE_BACKUP"})
        self.tick(5)
        self.send_command()
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("acknowledgements")[-1]["status"], "FAILED")

    def test_execution_fail_scenario(self):  # F09
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "EXECUTION_FAIL"})
        self.tick(3)
        self.send_command()
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("acknowledgements")[-1]["status"], "FAILED")
        self.assertEqual(self.cse.payloads("state")[-1]["active_path"], "A")
        self.assertEqual([m["outcome"] for m in self.log.records if m["stage"] == "COMMAND_EXECUTED"], ["FAILED"])

    def test_ack_drop_publishes_state_but_never_ack(self):  # F08
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "ACK_DROP"})
        self.tick(3)
        cmd = self.send_command()
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("state")[-1]["active_path"], "B")
        self.assertEqual(self.cse.payloads("acknowledgements"), [])
        self.cse.create_cin("commands", dict(cmd))   # resend also has no ACK
        self.agent.process_commands()
        self.assertEqual(self.cse.payloads("acknowledgements"), [])

    def test_failed_probe_before_execution_pauses_without_executing(self):  # B-05, §8
        for response in (TimeoutError(), {"callback_ready": True, "run_ready": False, "run_id": "run-1"}):
            self.start_run()
            self.tick()
            self.send_command(command_id=f"cmd-{type(response).__name__}")
            self.peer.response = response
            self.assertEqual(self.agent.process_commands(), 0)
            self.assertEqual(self.cse.payloads("acknowledgements"), [])
            self.assertEqual(self.agent.active_path, "A")
            self.assertFalse(self.agent.healthz()["run_ready"])

    def test_old_command_cannot_change_new_run(self):  # F13
        self.start_run("run-1")
        self.tick()
        self.send_command(run_id="run-1")
        self.start_run("run-2")
        self.tick()
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(self.tick()[0]["active_path"], "A")

    def test_second_command_after_switch_rejected(self):
        self.start_run()
        self.tick()
        self.send_command()
        self.agent.process_commands()
        self.send_command(command_id="cmd-2")
        self.agent.process_commands()
        self.assertEqual([a["command_id"] for a in self.cse.payloads("acknowledgements")], ["cmd-1"])

    def test_cse_list_failure_is_not_execution(self):
        self.start_run()
        self.tick()
        self.send_command()
        self.cse.fail_list = True
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(self.cse.list_calls, 3)          # bounded
        self.cse.fail_list = False
        self.assertEqual(self.agent.process_commands(), 1)

    def test_one_failed_read_does_not_lose_the_command(self):  # B-05
        self.start_run()
        self.tick()
        self.send_command()
        self.cse.fail_next_lists = 1
        self.assertEqual(self.agent.process_commands(), 1)
        self.assertEqual(self.cse.payloads("acknowledgements")[-1]["status"], "SUCCESS")

    def test_retry_stops_when_the_run_is_paused(self):
        self.start_run()
        self.tick()
        self.send_command()
        self.cse.fail_next_lists = 1
        self.cse.on_list = self.agent.pause
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(self.cse.list_calls, 1)

    def test_run_change_during_the_probe_blocks_the_switch(self):
        self.start_run()
        self.tick()
        self.send_command()
        ready = dict(self.peer.response)

        def pause_then_answer():
            self.agent.pause()
            return ready
        self.peer.healthz = pause_then_answer
        self.assertEqual(self.agent.process_commands(), 0)
        self.assertEqual(self.agent.active_path, "A")
        self.assertEqual(self.cse.payloads("acknowledgements"), [])

    def test_pause_after_sampling_drops_the_sample(self):
        run = self.start_run()
        self.agent.apply_scenario({"run_id": run, "scenario": "PERSISTENT"})
        record = self.log.record

        def pause_on_fault(**kw):
            if kw["stage"] == "FAULT_INJECTED":
                self.agent.pause()
            return record(**kw)
        self.log.record = pause_on_fault
        self.assertIsNone(self.tick()[0])
        self.assertEqual(self.cse.payloads("telemetry"), [])

    def test_prepare_waits_for_a_running_command(self):  # F13
        self.start_run()
        self.tick()
        self.send_command()
        publishing, release = threading.Event(), threading.Event()
        create = self.cse.create_cin

        def slow_create(container, payload):
            if container == "state" and payload["active_path"] == "B":
                publishing.set()
                release.wait(5)
            return create(container, payload)
        self.cse.create_cin = slow_create
        worker = threading.Thread(target=self.agent.process_commands)
        worker.start()
        self.assertTrue(publishing.wait(5))
        self.agent.pause()
        preparing = threading.Thread(target=self.agent.prepare, args=("run-2",))
        preparing.start()
        preparing.join(0.2)
        self.assertTrue(preparing.is_alive())
        self.assertNotIn("run-2", [s["run_id"] for s in self.cse.payloads("state")])
        release.set()
        worker.join(5)
        preparing.join(5)
        self.assertEqual([s["run_id"] for s in self.cse.payloads("state")], ["run-1", "run-1", "run-2"])
        self.assertEqual(self.agent.active_path, "A")

    def test_pause_during_prepare_is_not_overridden(self):
        self.agent.pause()
        create = self.cse.create_cin

        def pause_then_create(container, payload):
            self.agent.pause()
            return create(container, payload)
        self.cse.create_cin = pause_then_create
        with self.assertRaises(ApiError) as ctx:
            self.agent.prepare("run-1")
        self.assertEqual(ctx.exception.status, 409)
        with self.assertRaises(ApiError):
            self.agent.resume("run-1")

    def test_http_attempts_carry_run_class_and_scope(self):  # B-02
        attempts = self.agent.attempts
        for name in ("create_cin", "list_cins"):
            original = getattr(self.cse, name)

            def send(*args, _original=original, _name=name):
                attempts.on_cse_request({"attempt_id": f"a{len(attempts.records)}", "started_at_ms": 1,
                                         "method": "X", "operation": _name, "target": args[0]})
                return _original(*args)
            setattr(self.cse, name, send)
        answer = self.peer.healthz

        def probe():
            attempts.on_peer_request({"attempt_id": f"a{len(attempts.records)}", "started_at_ms": 1,
                                      "method": "GET", "target": "/healthz"})
            return answer()
        self.peer.healthz = probe
        self.start_run()
        self.tick()
        self.cse.fail_next_lists = 1
        self.send_command()
        self.agent.process_commands()
        self.start_run("run-2")
        rows = [(r["receiver"], r["class"], r["scope"], r["run_id"]) for r in attempts.records]
        trial = ("trial", "run-1")
        self.assertEqual(rows, [
            ("cse", "command_ack_state", "startup", "run-1"), ("controller", "peer_readiness", *trial),
            ("cse", "telemetry_publication", *trial), ("cse", "other", "trial", None),  # the test's own command
            ("cse", "authoritative_retrieval", *trial), ("cse", "authoritative_retrieval", *trial),  # retry
            ("controller", "peer_readiness", *trial), ("cse", "command_ack_state", *trial),
            ("cse", "command_ack_state", *trial), ("cse", "command_ack_state", "reset", "run-2"),
            ("controller", "peer_readiness", "trial", "run-2")])
        normalize({"http_attempts": attempts.records})    # accepted by C's analysis


if __name__ == "__main__":
    unittest.main()

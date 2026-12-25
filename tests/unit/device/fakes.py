"""Test doubles for the Device Agent: in-memory CSE, controllable clock and peer."""
from types import SimpleNamespace

from device_agent.clock import iso_ms

T0 = 1_767_225_600_000  # 2026-01-01T00:00:00.000Z


class FakeClock:
    def __init__(self, now_ms=T0):
        self.now = now_ms
        self.mono = 0

    def now_ms(self):
        return self.now

    def mono_ms(self):
        return self.mono

    def advance(self, ms):
        self.now += ms
        self.mono += ms

    def sleep(self, seconds):
        self.advance(int(seconds * 1000))


class FakeCSE:
    """Implements the subset of OM2MClient used by the device (python-api.md)."""

    def __init__(self, clock):
        self.clock = clock
        self.containers = {k: [] for k in ("telemetry", "commands", "acknowledgements", "state", "alarms", "audit")}
        self.fail = set()          # container names whose create_cin raises
        self.fail_list = False
        self.fail_next_lists = 0
        self.list_calls = 0
        self.on_list = None        # called at the start of every list_cins
        self._n = 0

    def create_cin(self, container, payload):
        if container in self.fail:
            raise RuntimeError("simulated CSE failure")
        self._n += 1
        rec = {"resource_id": f"cin{self._n:06d}", "resource_name": f"cin_{self._n}",
               "payload": payload, "created_at": iso_ms(self.clock.now_ms())}
        self.containers[container].append(rec)
        return rec

    def list_cins(self, container, limit=1000):
        self.list_calls += 1
        if self.on_list:
            self.on_list()
        if self.fail_next_lists:
            self.fail_next_lists -= 1
            raise RuntimeError("simulated CSE failure")
        if self.fail_list:
            raise RuntimeError("simulated CSE failure")
        return list(reversed(self.containers[container]))[:limit]

    def payloads(self, container):
        return [r["payload"] for r in self.containers[container]]


class FakePeer:
    def __init__(self):
        self.response = None   # dict, or an Exception instance to raise

    def healthz(self):
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def settings(**overrides):
    base = dict(
        cse_base_url="http://127.0.0.1:8080/~/in-cse/in-name", bind_host="127.0.0.1",
        controller_url="http://127.0.0.1:1880", device_url="http://127.0.0.1:8001",
        device_ae_name="Network_Device", controller_ae_name="Network_Controller",
        telemetry_interval_ms=1000, latency_threshold_ms=100, packet_loss_threshold_pct=10,
        consecutive_abnormal_samples=3, freshness_ms=3000, ack_timeout_ms=5000,
        mni={"telemetry": 600, "commands": 200, "acknowledgements": 200, "state": 100,
             "alarms": 200, "audit": 1000},
        test_mode=True, internal_token="internal-secret",
    )
    base.update(overrides)
    return SimpleNamespace(**base)

"""Cross-check: payloads produced by the Controller core (JS) validate against the shared schemas."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "contract"))
from validate_fixtures import semantics  # noqa: E402  (reuse the contract's semantic checks)

from tests.unit.device.schema import ROOT, assert_valid  # noqa: E402

SCRIPT = ROOT / "tests" / "unit" / "controller" / "dump-samples.js"


@unittest.skipIf(shutil.which("node") is None, "Node.js is not installed")
class ControllerSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        proc = subprocess.run(["node", str(SCRIPT)], capture_output=True, text=True, cwd=ROOT, timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr)
        cls.samples = json.loads(proc.stdout)

    def test_every_payload_matches_its_schema(self):
        total = 0
        for name, values in self.samples.items():
            self.assertTrue(values, f"no samples produced for {name}")
            for value in values:
                with self.subTest(schema=name, value=value):
                    assert_valid(name, value)
                    semantics(name, value)
                total += 1
        self.assertGreater(total, 50)

    def test_expected_outcomes_were_exercised(self):
        statuses = {s["control_status"] for s in self.samples["status"]}
        self.assertTrue({"IDLE", "PENDING", "SUCCESS", "FAILED", "UNKNOWN", "BLOCKED"} <= statuses, statuses)
        stages = {m["stage"] for m in self.samples["measurement"]}
        self.assertTrue({"TELEMETRY_RECEIVED", "TELEMETRY_ACQUIRED", "FAULT_DETECTED", "COMMAND_SENT",
                         "CONTROL_CONFIRMED", "CONTROL_TIMEOUT", "CONTROL_FAILED"} <= stages, stages)


if __name__ == "__main__":
    unittest.main()

"""Engine selection of the Linux release scripts, with test-only podman and docker commands."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

LINUX = Path(__file__).resolve().parents[3] / "container/release/linux"
CONTROLS = (("evidence.sh",), ("resources.sh",), ("reset.sh",), ("fault.sh", "a"), ("recover.sh", "ALL"))

# Records its calls. Only the queries that identify a Docker endpoint get an answer.
FAKE = """#!/bin/sh
echo "${0##*/} $*" >> "$CALLS"
case "$1 $2" in
    "context inspect") echo "$ENDPOINT" ;;
    "version --format") echo "$SERVER" ;;
esac
"""


@unittest.skipUnless(os.name == "posix", "requires Bash")
class EngineTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        for name in ("podman", "docker"):
            (self.root / name).write_text(FAKE, encoding="ascii")
            (self.root / name).chmod(0o755)

    def run_script(self, *command, **env):
        calls = self.root / "calls"
        calls.write_text("")
        base = {k: v for k, v in os.environ.items() if not k.startswith(("DOCKER_", "OM2M_DEMO_"))}
        base.update(PATH=f"{self.root}{os.pathsep}{base['PATH']}", CALLS=str(calls),
                    ENDPOINT="unix:///run/docker.sock", SERVER="Engine;containerd;runc;docker-init;")
        done = subprocess.run([str(LINUX / command[0]), *command[1:]], env={**base, **env}, text=True,
                              capture_output=True, timeout=20)
        return done, calls.read_text().splitlines()

    @staticmethod
    def demo(command):
        verb = command[0].removesuffix(".sh")
        return " ".join([f"exec om2m-demo-v5 demo {verb}", *(x.upper() for x in command[1:])])

    def test_podman_is_the_default_and_docker_is_never_called(self):
        for command in CONTROLS:
            with self.subTest(command=command):
                done, calls = self.run_script(*command)
                self.assertEqual((done.returncode, calls), (0, [f"podman --remote=false {self.demo(command)}"]))

    def test_docker_is_used_only_on_request_and_podman_is_never_called(self):
        for command in CONTROLS:
            with self.subTest(command=command):
                done, calls = self.run_script(*command, OM2M_DEMO_ENGINE="docker")
                self.assertEqual((done.returncode, calls[-1]), (0, f"docker {self.demo(command)}"))
                self.assertFalse([c for c in calls if c.startswith("podman")])

    def test_other_endpoints_and_engines_are_refused_before_any_operation(self):
        cases = (({"OM2M_DEMO_ENGINE": "Docker"}, 2, "must be podman or docker"),
                 ({"OM2M_DEMO_ENGINE": ""}, 2, "must be podman or docker"),
                 ({"OM2M_DEMO_ENGINE": "docker", "SERVER": "Podman Engine;Conmon;"}, 1, "(Podman Engine)"),
                 ({"OM2M_DEMO_ENGINE": "docker", "SERVER": ""}, 1, "not Docker Engine"),
                 ({"OM2M_DEMO_ENGINE": "docker", "ENDPOINT": "ssh://host"}, 1, "not a local socket"),
                 ({"OM2M_DEMO_ENGINE": "docker", "DOCKER_HOST": "tcp://127.0.0.1:2375"}, 1, "not a local socket"))
        for script in (*CONTROLS, ("start.sh",), ("status.sh",), ("stop.sh",), ("verify.sh",)):
            for env, code, message in cases:
                with self.subTest(script=script, env=env):
                    done, calls = self.run_script(*script, **env)
                    self.assertEqual(done.returncode, code, done.stderr)
                    self.assertIn(message, done.stderr)
                    self.assertFalse([c for c in calls if c.startswith("podman") or
                                      c.split()[1] not in ("context", "version")])


if __name__ == "__main__":
    unittest.main()

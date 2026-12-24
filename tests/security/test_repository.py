"""Repository checks for S04: python -m unittest discover -s tests/security"""
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
SECRET = re.compile(
    rb"-----BEGIN [A-Z ]*(?:PRIVATE KEY|CERTIFICATE)-----"
    rb"|(?:ORIGINATOR|_TOKEN|AUTH_HEADERS)=[^\s<$'\"\\{]{12,}")


class RepositoryTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True)

    def test_local_secrets_are_ignored(self):
        for path in ("config/secrets/platform.env", "config/settings.local.json", ".env",
                     "runtime/platform/security.json", "runtime/om2m/configuration/config.ini"):
            self.assertEqual(self.git("check-ignore", "-q", path).returncode, 0, path)

    def test_no_secrets_in_tracked_files(self):
        names = self.git("ls-files", "-z").stdout.split(b"\0")
        for name in filter(None, names):
            path = ROOT / name.decode()
            if path.is_file():
                self.assertIsNone(SECRET.search(path.read_bytes()), path)


if __name__ == "__main__":
    unittest.main()

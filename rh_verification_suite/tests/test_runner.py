import tempfile
import unittest
from pathlib import Path

from rhverify.runner import run_command


class RunnerTests(unittest.TestCase):
    def test_run_command_captures_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_command(["/bin/sh", "-c", "echo out; echo err >&2"], cwd=Path(tmp))
            self.assertTrue(result.ok)
            self.assertIn("out", Path(result.stdout_path).read_text(encoding="utf-8"))
            self.assertIn("err", Path(result.stderr_path).read_text(encoding="utf-8"))
            self.assertGreaterEqual(result.duration_seconds, 0)


if __name__ == "__main__":
    unittest.main()

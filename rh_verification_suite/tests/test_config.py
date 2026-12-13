import json
import tempfile
import unittest
from pathlib import Path

from rhverify.config import ConfigError, SuiteConfig


class ConfigTests(unittest.TestCase):
    def _root(self, tmp: str) -> Path:
        root = Path(tmp)
        (root / "Foo.lean").write_text("theorem foo : True := trivial\n", encoding="utf-8")
        (root / "lakefile.lean").write_text("-- lake\n", encoding="utf-8")
        return root

    def _data(self, root: Path):
        return {
            "version": 1,
            "project_root": str(root),
            "final_theorems": [{"module": "Foo", "name": "foo", "expected_statement": "True"}],
            "export": {"mode": "command", "export_command": ["/bin/true"]},
            "statement": {"comparators": ["token-normalized", "lean-expr-dump"]},
            "checkers": [
                {"name": "lean", "adapter": "lean-kernel"},
                {"name": "one", "adapter": "command", "command": ["/bin/true"]},
                {"name": "two", "adapter": "command", "command": ["/bin/true"]},
            ],
        }

    def test_valid_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            cfg = SuiteConfig.from_dict(self._data(root), base_dir=root)
            self.assertEqual(cfg.final_theorems[0].constant, "Foo.foo")
            self.assertEqual(len(cfg.checkers), 3)

    def test_requires_two_independent_checkers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            data = self._data(root)
            data["checkers"] = data["checkers"][:2]
            with self.assertRaises(ConfigError):
                SuiteConfig.from_dict(data, base_dir=root)

    def test_requires_expected_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._root(tmp)
            data = self._data(root)
            data["project_root"] = str(root / "missing")
            with self.assertRaises(ConfigError):
                SuiteConfig.from_dict(data, base_dir=root)


if __name__ == "__main__":
    unittest.main()

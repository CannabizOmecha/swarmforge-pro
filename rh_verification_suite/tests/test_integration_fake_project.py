import json
import os
import tempfile
import unittest
from pathlib import Path

from rhverify.config import SuiteConfig
from rhverify.engine import run_verification


class FakeProjectIntegrationTests(unittest.TestCase):
    def test_end_to_end_with_stub_lean_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            project = base / "project"
            project.mkdir()
            (project / "lakefile.lean").write_text("-- fake lakefile\n", encoding="utf-8")
            (project / "lean-toolchain").write_text("lean4-fake\n", encoding="utf-8")
            (project / "Foo.lean").write_text("theorem foo : True := trivial\n", encoding="utf-8")
            olean = project / ".lake" / "build" / "lib" / "lean" / "Foo.olean"
            olean.parent.mkdir(parents=True)
            olean.write_bytes(b"fake-olean")

            bin_dir = base / "bin"
            bin_dir.mkdir()
            lake = bin_dir / "lake"
            lake.write_text("#!/bin/sh\nmkdir -p .lake/build/lib/lean\nprintf fake > .lake/build/lib/lean/Foo.olean\n", encoding="utf-8")
            lake.chmod(0o755)

            lean = bin_dir / "lean"
            lean.write_text(
                """#!/bin/sh
case "$(basename "$1")" in
  RhVerifyAxioms.lean|RhVerifyLeanKernel.lean)
    printf "'Foo.foo' depends on axioms: [propext, Classical.choice, Quot.sound]\\n"
    ;;
  RhVerifyCheck.lean)
    printf "Foo.foo : True\\n"
    ;;
  RhVerifyExprDump.lean)
    printf "True\\n"
    ;;
  *)
    printf "stub lean\\n"
    ;;
esac
""",
                encoding="utf-8",
            )
            lean.chmod(0o755)

            exporter = bin_dir / "export-proof"
            exporter.write_text("#!/bin/sh\nprintf 'fake-proof-export' > \"$1\"\n", encoding="utf-8")
            exporter.chmod(0o755)
            checker_a = bin_dir / "checker-a"
            checker_a.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            checker_a.chmod(0o755)
            checker_b = bin_dir / "checker-b"
            checker_b.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            checker_b.chmod(0o755)

            config = {
                "version": 1,
                "project_root": str(project),
                "final_theorems": [{"module": "Foo", "name": "foo", "expected_statement": "True"}],
                "allowed_axioms": ["propext", "Classical.choice", "Quot.sound"],
                "toolchain": {"lean_exe": str(lean), "lake_exe": str(lake)},
                "build": {"jobs": 2, "timeout_seconds": 30, "warnings_as_errors": True},
                "statement": {"comparators": ["token-normalized", "lean-expr-dump"]},
                "export": {"mode": "command", "export_command": [str(exporter), "{export_file}"]},
                "checkers": [
                    {"name": "lean-kernel", "adapter": "lean-kernel"},
                    {"name": "checker-a", "adapter": "command", "command": [str(checker_a), "{export_file}"]},
                    {"name": "checker-b", "adapter": "command", "command": [str(checker_b), "{export_file}"]},
                ],
                "report": {"out_dir": "verification/reports", "formats": ["json", "markdown", "html"], "write_pdf": False},
            }
            config_path = base / "config.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            cfg = SuiteConfig.load(config_path)
            report, outputs = run_verification(cfg, config_path)
            self.assertEqual(report.status, "passed", report.to_dict())
            self.assertTrue(Path(outputs["json"]).exists())
            data = json.loads(Path(outputs["json"]).read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "passed")
            self.assertTrue(Path(report.certificate_path or "").exists())


if __name__ == "__main__":
    unittest.main()

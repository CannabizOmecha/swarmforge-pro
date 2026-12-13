from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

from ..lean import generate_theorem_script, run_lean_script
from ..models import result_dict
from ..runner import tail, which
from .base import Checker, CheckerContext


class LeanKernelChecker(Checker):
    """Adapter for Lean's official kernel.

    If a command is configured, it is run like any external command. Otherwise the adapter
    imports every final theorem module through Lean itself, forcing Lean to load the compiled
    environment artifacts through its normal trusted kernel path.
    """

    def run(self, context: CheckerContext) -> Dict[str, Any]:
        common = {
            "name": self.config.name,
            "adapter": self.config.adapter,
            "language": self.config.language,
            "trusted_base": self.config.trusted_base,
            "required": self.config.required,
        }
        if self.config.command:
            from .command import CommandChecker

            result = CommandChecker(self.config).run(context)
            result.update(common)
            return result

        lean = which(context.cfg.toolchain.lean_exe)
        if lean is None:
            return {
                **common,
                "status": "failed" if self.config.required else "skipped",
                "error": f"Lean executable not found: {context.cfg.toolchain.lean_exe}",
            }
        script = generate_theorem_script(context.cfg, context.work_dir / "generated" / "RhVerifyLeanKernel.lean", "axioms")
        env = dict(context.cfg.toolchain.env)
        build_lib = Path(context.cfg.project_root) / ".lake" / "build" / "lib" / "lean"
        if build_lib.exists():
            env["LEAN_PATH"] = str(build_lib) + os.pathsep + env.get("LEAN_PATH", "")
        try:
            result = run_lean_script(context.cfg, script, context.work_dir, "checker-lean-kernel", self.config.timeout_seconds)
        except FileNotFoundError as exc:
            return {**common, "status": "failed" if self.config.required else "skipped", "error": str(exc)}
        status = "passed" if result.ok else "failed"
        return {
            **common,
            "status": status,
            "result": result_dict(result),
            "artifact_import_script": str(script),
            "stdout_tail": tail(Path(result.stdout_path)),
            "stderr_tail": tail(Path(result.stderr_path)),
        }

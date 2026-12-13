from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

from ..models import result_dict
from ..runner import run_command, tail, which
from .base import Checker, CheckerContext


def format_command(template: List[str], values: Dict[str, str]) -> List[str]:
    args: List[str] = []
    for item in template:
        try:
            args.append(item.format(**values))
        except KeyError as exc:
            raise ValueError(f"unknown placeholder {exc} in checker command item: {item}") from exc
    return args


class CommandChecker(Checker):
    def run(self, context: CheckerContext) -> Dict[str, Any]:
        values = {
            "export_file": str(context.export_file),
            "export_dir": str(context.export_file.parent),
            "constants_file": str(context.constants_file),
            "project_root": context.cfg.project_root,
            "work_dir": str(context.work_dir),
            "checker_name": self.config.name,
        }
        exe = self.config.command[0]
        if which(exe) is None:
            status = "failed" if self.config.required else "skipped"
            return {
                "name": self.config.name,
                "adapter": self.config.adapter,
                "language": self.config.language,
                "trusted_base": self.config.trusted_base,
                "required": self.config.required,
                "status": status,
                "error": f"checker executable not found: {exe}",
            }
        try:
            args = format_command(self.config.command, values)
        except ValueError as exc:
            return {
                "name": self.config.name,
                "adapter": self.config.adapter,
                "language": self.config.language,
                "trusted_base": self.config.trusted_base,
                "required": self.config.required,
                "status": "failed" if self.config.required else "skipped",
                "error": str(exc),
            }
        env = os.environ.copy()
        env.update(self.config.env)
        result = run_command(
            args,
            cwd=Path(context.cfg.project_root),
            env=env,
            timeout_seconds=self.config.timeout_seconds,
            stdout_path=context.work_dir / "logs" / f"checker-{self.config.name}.stdout.log",
            stderr_path=context.work_dir / "logs" / f"checker-{self.config.name}.stderr.log",
        )
        status = "passed" if result.ok else "failed"
        if not result.ok and not self.config.required:
            status = "skipped"
        return {
            "name": self.config.name,
            "adapter": self.config.adapter,
            "language": self.config.language,
            "trusted_base": self.config.trusted_base,
            "required": self.config.required,
            "status": status,
            "result": result_dict(result),
            "stdout_tail": tail(Path(result.stdout_path)),
            "stderr_tail": tail(Path(result.stderr_path)),
        }

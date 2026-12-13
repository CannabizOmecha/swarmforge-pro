from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import SuiteConfig
from ..models import LayerResult
from .base import CheckerContext
from .command import CommandChecker
from .lean_kernel import LeanKernelChecker


def build_checker(config):
    if config.adapter == "lean-kernel":
        return LeanKernelChecker(config)
    if config.adapter == "command":
        return CommandChecker(config)
    raise ValueError(f"unknown checker adapter: {config.adapter}")


def run_checkers(cfg: SuiteConfig, work_dir: Path, export_file: Path, constants_file: Path) -> LayerResult:
    layer = LayerResult(name="layer4-independent-checkers")
    context = CheckerContext(cfg=cfg, work_dir=work_dir, export_file=Path(export_file), constants_file=Path(constants_file))
    results: List[Dict[str, Any]] = []
    for checker_cfg in cfg.checkers:
        checker = build_checker(checker_cfg)
        try:
            result = checker.run(context)
        except Exception as exc:  # pragma: no cover - defensive isolation of third-party adapters.
            result = {
                "name": checker_cfg.name,
                "adapter": checker_cfg.adapter,
                "language": checker_cfg.language,
                "trusted_base": checker_cfg.trusted_base,
                "required": checker_cfg.required,
                "status": "failed" if checker_cfg.required else "skipped",
                "error": repr(exc),
            }
        results.append(result)
    layer.details["checkers"] = results
    layer.details["accepted_checker_names"] = [r["name"] for r in results if r.get("status") == "passed"]
    layer.details["rejected_checker_names"] = [r["name"] for r in results if r.get("status") == "failed"]
    layer.details["skipped_checker_names"] = [r["name"] for r in results if r.get("status") == "skipped"]

    non_lean_accepted = [
        r["name"]
        for r in results
        if r.get("status") == "passed" and r.get("adapter") != "lean-kernel"
    ]
    if len(non_lean_accepted) < 2:
        layer.errors.append(
            f"at least two independent non-Lean-kernel checkers must accept the export; accepted: {non_lean_accepted}"
        )
    for result in results:
        if result.get("status") == "failed" and result.get("required"):
            message = result.get("error")
            if not message and result.get("result"):
                message = f"exit code {result['result'].get('returncode')}; stderr tail: {result.get('stderr_tail', '')}"
            layer.errors.append(f"required checker {result['name']} failed: {message}")
    layer.finish("passed" if not layer.errors else "failed")
    return layer

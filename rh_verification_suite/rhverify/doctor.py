from __future__ import annotations

import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SuiteConfig
from .hashes import env_fingerprint
from .runner import run_command, which


def _version_output(exe: str, args: List[str], cwd: Path) -> Dict[str, Any]:
    path = which(exe)
    if path is None:
        return {"path": None, "available": False, "version": None, "returncode": None}
    result = run_command([path, *args], cwd=cwd, timeout_seconds=30)
    text = Path(result.stdout_path).read_text(encoding="utf-8", errors="replace").strip()
    if result.returncode != 0:
        text = (text + "\n" + Path(result.stderr_path).read_text(encoding="utf-8", errors="replace").strip()).strip()
    return {
        "path": path,
        "available": True,
        "version": text.splitlines()[0] if text else "",
        "raw_version": text,
        "returncode": result.returncode,
    }


def collect_environment(cfg: SuiteConfig) -> Dict[str, Any]:
    root = Path(cfg.project_root)
    env = {
        "platform": platform.platform(),
        "python_version": platform.python_version(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": __import__("os").cpu_count(),
        "selected_environment": env_fingerprint(),
        "git": _version_output("git", ["--version"], root),
        "lean": _version_output(cfg.toolchain.lean_exe, ["--version"], root),
        "lake": _version_output(cfg.toolchain.lake_exe, ["--version"], root),
        "openssl": _version_output("openssl", ["version"], root),
        "pandoc": _version_output("pandoc", ["--version"], root),
        "mathlib_commit": cfg.toolchain.mathlib_commit,
        "expected_lean_version": cfg.toolchain.expected_lean_version,
    }
    for checker in cfg.checkers:
        if checker.adapter == "lean-kernel" and not checker.command:
            exe = cfg.toolchain.lean_exe
        else:
            exe = checker.command[0] if checker.command else checker.adapter
        env[f"checker:{checker.name}"] = _version_output(exe, ["--version"], root)
    return env


def doctor_report(cfg: SuiteConfig) -> Dict[str, Any]:
    env = collect_environment(cfg)
    problems: List[str] = []
    warnings: List[str] = []
    if not env["lean"]["available"]:
        problems.append(f"Lean executable not found: {cfg.toolchain.lean_exe}")
    if not env["lake"]["available"]:
        problems.append(f"Lake executable not found: {cfg.toolchain.lake_exe}")
    if cfg.toolchain.expected_lean_version and env["lean"].get("version"):
        if cfg.toolchain.expected_lean_version not in env["lean"]["version"]:
            problems.append(
                f"Lean version mismatch: expected {cfg.toolchain.expected_lean_version}, got {env['lean']['version']}"
            )
    for checker in cfg.checkers:
        key = f"checker:{checker.name}"
        if not env[key]["available"]:
            missing = (
                cfg.toolchain.lean_exe
                if checker.adapter == "lean-kernel" and not checker.command
                else checker.command[0] if checker.command else checker.adapter
            )
            message = f"checker executable not found for {checker.name}: {missing}"
            if checker.required:
                problems.append(message)
            else:
                warnings.append(message)
    return {"ok": not problems, "problems": problems, "warnings": warnings, "environment": env}

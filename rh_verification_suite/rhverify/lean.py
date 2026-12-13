from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from .config import SuiteConfig, TheoremRef
from .hashes import sha256_file, write_tree_manifest
from .models import LayerResult, result_dict
from .runner import run_command, tail, which


LEAN_SOURCE_EXCLUDES = (".lake", ".git", "build", "verification")


def lean_files(root: Path) -> List[Path]:
    files: List[Path] = []
    for path in root.rglob("*.lean"):
        rel = path.relative_to(root)
        if any(part in LEAN_SOURCE_EXCLUDES for part in rel.parts):
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.relative_to(root).as_posix())


def read_modules(cfg: SuiteConfig) -> List[str]:
    if cfg.build.modules_file:
        path = Path(cfg.build.modules_file)
        modules = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return modules
    modules = []
    root = Path(cfg.project_root)
    for path in lean_files(root):
        rel = path.relative_to(root).with_suffix("")
        modules.append(".".join(rel.parts))
    return modules


def count_lines(path: Path) -> int:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def project_source_stats(cfg: SuiteConfig) -> Dict[str, Any]:
    root = Path(cfg.project_root)
    files = lean_files(root)
    modules = read_modules(cfg)
    return {
        "lean_files": len(files),
        "modules": len(modules),
        "lines": sum(count_lines(p) for p in files),
        "bytes": sum(p.stat().st_size for p in files if p.exists()),
    }


def load_build_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {"full_build": False, "targets": {}, "updated_at": None}
    return json.loads(path.read_text(encoding="utf-8"))


def save_build_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def parse_diagnostics(stdout_path: Path, stderr_path: Path, warnings_as_errors: bool) -> Dict[str, Any]:
    diagnostics = {"errors": [], "warnings": [], "error_count": 0, "warning_count": 0}
    for path in (stdout_path, stderr_path):
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if re.search(r"(^|\s)error:", line, flags=re.IGNORECASE):
                diagnostics["errors"].append(line)
            elif re.search(r"(^|\s)warning:", line, flags=re.IGNORECASE):
                diagnostics["warnings"].append(line)
    diagnostics["error_count"] = len(diagnostics["errors"])
    diagnostics["warning_count"] = len(diagnostics["warnings"])
    diagnostics["warning_failure"] = bool(warnings_as_errors and diagnostics["warnings"])
    return diagnostics


def compile_project(cfg: SuiteConfig, work_dir: Path) -> LayerResult:
    layer = LayerResult(name="layer1-compilation")
    root = Path(cfg.project_root)
    state_path = work_dir / "state" / "build_state.json"
    state = load_build_state(state_path)
    stats = project_source_stats(cfg)
    env = dict(cfg.toolchain.env)
    lake = which(cfg.toolchain.lake_exe)
    if lake is None:
        layer.errors.append(f"Lake executable not found: {cfg.toolchain.lake_exe}")
        layer.details["source_stats"] = stats
        layer.finish("failed")
        return layer

    targets = list(cfg.build.build_targets)
    command_key = "full_build" if not targets else "targets:" + ",".join(targets)
    already_done = state.get("full_build") if not targets else all(state.get("targets", {}).get(t, False) for t in targets)
    result = None
    if cfg.build.resume and already_done:
        layer.warnings.append(f"Skipping Lake build because resume state says {command_key} is complete")
    else:
        args = [lake, "build"]
        if cfg.build.jobs:
            args.extend(["-j", str(cfg.build.jobs)])
        if cfg.build.keep_going:
            args.append("--keep-going")
        args.extend(cfg.build.extra_lake_args)
        args.extend(targets)
        result = run_command(
            args,
            cwd=root,
            env=env,
            timeout_seconds=cfg.build.timeout_seconds,
            stdout_path=work_dir / "logs" / "lake-build.stdout.log",
            stderr_path=work_dir / "logs" / "lake-build.stderr.log",
        )
        diagnostics = parse_diagnostics(Path(result.stdout_path), Path(result.stderr_path), cfg.build.warnings_as_errors)
        if result.ok and not diagnostics["warning_failure"]:
            if not targets:
                state["full_build"] = True
            else:
                state.setdefault("targets", {})
                for target in targets:
                    state["targets"][target] = True
            save_build_state(state_path, state)
        layer.details["build"] = result_dict(result)
        layer.details["diagnostics"] = diagnostics
        if not result.ok:
            layer.errors.append(f"lake build failed with exit code {result.returncode}; stderr tail:\n{tail(Path(result.stderr_path))}")
        elif diagnostics["warning_failure"]:
            layer.errors.append("lake build emitted warnings and build.warnings_as_errors=true")
        elif diagnostics["error_count"]:
            layer.errors.append("lake build diagnostics contained errors")

    # Hash module artifacts after the build so Layer 4 has a stable input manifest.
    artifact_manifest_path = work_dir / "manifests" / "build_artifacts.json"
    artifact_manifest = write_tree_manifest(
        root,
        cfg.reproducibility.artifact_globs,
        [".git/**", "verification/**"],
        artifact_manifest_path,
    )
    layer.artifacts["artifact_manifest"] = str(artifact_manifest_path)
    layer.details["source_stats"] = stats
    layer.details["artifact_stats"] = {
        "file_count": artifact_manifest["file_count"],
        "total_bytes": artifact_manifest["total_bytes"],
        "manifest_sha256": sha256_file(artifact_manifest_path),
    }
    layer.details["resume_state"] = str(state_path)
    layer.finish("passed" if not layer.errors else "failed")
    return layer


def generate_theorem_script(cfg: SuiteConfig, out_path: Path, command: str) -> Path:
    lines = ["-- Generated by rhverify. Do not edit.", "import Lean"]
    seen: set[str] = set()
    for theorem in cfg.final_theorems:
        if theorem.module not in seen:
            lines.append(f"import {theorem.module}")
            seen.add(theorem.module)
    if command == "axioms":
        for theorem in cfg.final_theorems:
            lines.append(f"#print axioms {theorem.constant}")
    elif command == "check":
        for theorem in cfg.final_theorems:
            lines.append(f"#check {theorem.constant}")
    elif command == "print":
        for theorem in cfg.final_theorems:
            lines.append(f"#print {theorem.constant}")
    else:
        raise ValueError(f"unknown generated Lean command: {command}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def run_lean_script(cfg: SuiteConfig, script_path: Path, work_dir: Path, name: str, timeout_seconds: int) -> Any:
    lean = which(cfg.toolchain.lean_exe)
    if lean is None:
        raise FileNotFoundError(f"Lean executable not found: {cfg.toolchain.lean_exe}")
    return run_command(
        [lean, str(script_path)],
        cwd=Path(cfg.project_root),
        env=cfg.toolchain.env,
        timeout_seconds=timeout_seconds,
        stdout_path=work_dir / "logs" / f"{name}.stdout.log",
        stderr_path=work_dir / "logs" / f"{name}.stderr.log",
    )


def parse_print_axioms(text: str, constants: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    result: Dict[str, Dict[str, Any]] = {}
    constant_set = set(constants)
    current: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        match = re.match(r"^'([^']+)'\s+depends on axioms:\s*\[(.*?)\]\s*$", line)
        if match is None:
            match = re.match(r"^([A-Za-z0-9_.«»']+)\s+depends on axioms:\s*\[(.*?)\]\s*$", line)
        if match:
            name = match.group(1)
            axioms = [x.strip().strip("'") for x in match.group(2).split(",") if x.strip()]
            result[name] = {"axioms": axioms, "raw": line}
            current = name
            continue
        if current and line.startswith("["):
            axioms = [x.strip().strip("'") for x in line.strip("[] ").split(",") if x.strip()]
            result[current]["axioms"] = axioms
            result[current]["raw"] += "\n" + line
            current = None
            continue
        for constant in constant_set:
            if line.startswith(constant):
                current = constant
                result.setdefault(constant, {"axioms": [], "raw": line})
                break
    return result


def scan_source_for_soundness_escapees(cfg: SuiteConfig) -> Dict[str, Any]:
    patterns = {
        "sorry": re.compile(r"\bsorry\b"),
        "admit": re.compile(r"\badmit\b"),
        "unsafe": re.compile(r"\bunsafe\b"),
        "opaque": re.compile(r"\bopaque\b"),
        "axiom": re.compile(r"\baxiom\b"),
        "implemented_by": re.compile(r"\bimplemented_by\b"),
        "native_decide": re.compile(r"\bnative_decide\b"),
    }
    findings: List[Dict[str, Any]] = []
    root = Path(cfg.project_root)
    for path in lean_files(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for name, pattern in patterns.items():
            for lineno, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    findings.append({"file": rel, "line": lineno, "pattern": name, "text": line.strip()})
    return {"findings": findings, "count": len(findings)}

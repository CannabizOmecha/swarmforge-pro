from __future__ import annotations

import io
import json
import os
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import SuiteConfig
from .hashes import canonical_json, sha256_file, tree_manifest
from .lean import generate_theorem_script, run_lean_script
from .models import LayerResult, result_dict
from .runner import run_command, tail

TAR_EPOCH = 1700000000  # Fixed metadata timestamp for reproducible archives.


def create_deterministic_tar_gz(root: Path, include: List[str], exclude: List[str], out_path: Path) -> Dict[str, Any]:
    manifest = tree_manifest(root, include, exclude)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_path, "w:gz", format=tarfile.PAX_FORMAT) as tar:
        for item in manifest["files"]:
            rel = item["path"]
            path = root / rel
            info = tar.gettarinfo(str(path), arcname=rel)
            info.mtime = TAR_EPOCH
            info.uid = 0
            info.gid = 0
            info.uname = "rhverify"
            info.gname = "rhverify"
            info.mode = int(item["mode"], 8)
            with path.open("rb") as f:
                tar.addfile(info, f)
    return {"path": str(out_path), "sha256": sha256_file(out_path), "manifest": manifest}


def _format_command(template: List[str], values: Dict[str, str]) -> List[str]:
    args: List[str] = []
    for item in template:
        try:
            args.append(item.format(**values))
        except KeyError as exc:
            raise ValueError(f"unknown export placeholder {exc} in command item: {item}") from exc
    return args


def export_proof_artifacts(cfg: SuiteConfig, work_dir: Path) -> LayerResult:
    layer = LayerResult(name="layer4-export")
    export_dir = work_dir / cfg.export.out_dir
    export_dir.mkdir(parents=True, exist_ok=True)
    constants = [t.constant for t in cfg.final_theorems]
    constants_file = export_dir / "constants.json"
    constants_file.write_text(json.dumps(constants, indent=2) + "\n", encoding="utf-8")
    source_manifest_file = work_dir / "manifests" / "source_tree.json"
    source_manifest_sha = sha256_file(source_manifest_file) if source_manifest_file.exists() else None
    build_manifest_file = work_dir / "manifests" / "build_artifacts.json"
    build_manifest_sha = sha256_file(build_manifest_file) if build_manifest_file.exists() else None

    export_file = export_dir / "proof_export.tar.gz"
    export_result: Optional[Any] = None
    try:
        if cfg.export.mode == "olean-artifact":
            exported = create_deterministic_tar_gz(
                Path(cfg.project_root),
                cfg.reproducibility.artifact_globs,
                [".git/**", "verification/**"],
                export_file,
            )
            layer.details["exported_files"] = exported["manifest"]["file_count"]
        elif cfg.export.mode == "lean-print":
            script = generate_theorem_script(cfg, work_dir / "generated" / "RhVerifyPrint.lean", "print")
            export_result = run_lean_script(cfg, script, work_dir, "proof-print-export", cfg.build.timeout_seconds)
            layer.artifacts["print_script"] = str(script)
            stdout = Path(export_result.stdout_path).read_text(encoding="utf-8", errors="replace")
            export_file = export_dir / "proof_export.txt"
            export_file.write_text(stdout, encoding="utf-8")
            if not export_result.ok:
                layer.errors.append(f"Lean print export failed; stderr tail:\n{tail(Path(export_result.stderr_path))}")
        elif cfg.export.mode == "command":
            args = _format_command(
                cfg.export.export_command,
                {
                    "export_file": str(export_file),
                    "export_dir": str(export_dir),
                    "constants_file": str(constants_file),
                    "constants": ",".join(constants),
                    "project_root": cfg.project_root,
                    "work_dir": str(work_dir),
                },
            )
            export_result = run_command(
                args,
                cwd=Path(cfg.project_root),
                env={**cfg.toolchain.env, "RHVERIFY_EXPORT_FILE": str(export_file), "RHVERIFY_CONSTANTS_FILE": str(constants_file)},
                timeout_seconds=cfg.build.timeout_seconds,
                stdout_path=work_dir / "logs" / "export-command.stdout.log",
                stderr_path=work_dir / "logs" / "export-command.stderr.log",
            )
            if not export_result.ok:
                layer.errors.append(f"proof export command failed with exit code {export_result.returncode}; stderr tail:\n{tail(Path(export_result.stderr_path))}")
        else:  # pragma: no cover - config validation prevents this.
            layer.errors.append(f"unsupported export mode: {cfg.export.mode}")
    except (FileNotFoundError, ValueError) as exc:
        layer.errors.append(str(exc))

    metadata_path = export_dir / "export_metadata.json"
    metadata = {
        "schema_version": 1,
        "mode": cfg.export.mode,
        "format": cfg.export.format,
        "constants": constants,
        "source_manifest_sha256": source_manifest_sha,
        "build_artifact_manifest_sha256": build_manifest_sha,
        "export_file": str(export_file),
        "export_sha256": sha256_file(export_file) if export_file.exists() else None,
        "export_result": result_dict(export_result) if export_result is not None else None,
    }
    metadata_path.write_text(canonical_json(metadata) + "\n", encoding="utf-8")
    layer.artifacts["export_file"] = str(export_file)
    layer.artifacts["export_metadata"] = str(metadata_path)
    layer.artifacts["constants"] = str(constants_file)
    layer.details["export_sha256"] = metadata["export_sha256"]
    layer.details["source_manifest_sha256"] = source_manifest_sha
    layer.details["build_artifact_manifest_sha256"] = build_manifest_sha
    layer.finish("passed" if not layer.errors else "failed")
    return layer


def comparator_run(cfg: SuiteConfig, work_dir: Path, export_file: Path) -> LayerResult:
    layer = LayerResult(name="layer4-export-comparator")
    export_file = Path(export_file)
    if not export_file.exists():
        layer.errors.append(f"export file does not exist: {export_file}")
        layer.finish("failed")
        return layer
    if cfg.export.comparator_command:
        rerun_file = work_dir / "export_compare" / export_file.name
        try:
            args = _format_command(
                cfg.export.comparator_command,
                {
                    "export_file": str(export_file),
                    "rerun_file": str(rerun_file),
                    "project_root": cfg.project_root,
                    "work_dir": str(work_dir),
                },
            )
            result = run_command(args, cwd=Path(cfg.project_root), timeout_seconds=cfg.build.timeout_seconds, stdout_path=work_dir / "logs" / "export-comparator.stdout.log", stderr_path=work_dir / "logs" / "export-comparator.stderr.log")
            layer.details["comparator"] = result_dict(result)
            if not result.ok:
                layer.errors.append(f"export comparator command failed; stderr tail:\n{tail(Path(result.stderr_path))}")
        except ValueError as exc:
            layer.errors.append(str(exc))
    else:
        # Deterministic default: rerun the configured exporter and require a byte-identical export.
        compare_dir = work_dir / "export_compare"
        compare_dir.mkdir(parents=True, exist_ok=True)
        if cfg.export.mode == "olean-artifact":
            rerun_file = compare_dir / export_file.name
            create_deterministic_tar_gz(Path(cfg.project_root), cfg.reproducibility.artifact_globs, [".git/**", "verification/**"], rerun_file)
            if sha256_file(rerun_file) != sha256_file(export_file):
                layer.errors.append("deterministic export rerun did not produce a byte-identical archive")
        else:
            layer.warnings.append("no comparator_command configured; skipped non-olean comparator rerun")
    layer.finish("passed" if not layer.errors else "failed")
    return layer

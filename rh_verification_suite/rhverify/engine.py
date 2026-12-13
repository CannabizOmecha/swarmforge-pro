from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .axioms import check_axioms
from .certificate import build_certificate, verify_certificate
from .checkers import run_checkers
from .config import SuiteConfig
from .doctor import doctor_report
from .dashboard import write_progress_dashboard
from .distributed import aggregate_shard_reports, write_shard_manifests
from .exporter import comparator_run, export_proof_artifacts
from .hashes import canonical_json_hash, sha256_file, verify_tree_manifest, write_tree_manifest
from .lean import compile_project, read_modules
from .models import LayerResult, VerificationReport
from .report import write_reports
from .statement import check_statement_identity


def _event(work_dir: Path, event: str, **payload: Any) -> None:
    path = work_dir / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"time": time.time(), "event": event, **payload}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, sort_keys=True) + "\n")


def _preflight_layer(cfg: SuiteConfig, work_dir: Path, config_path: Path) -> LayerResult:
    layer = LayerResult(name="layer0-preflight")
    doctor = doctor_report(cfg)
    layer.details["doctor"] = doctor
    layer.details["config_sha256"] = sha256_file(config_path)
    layer.details["config_material_sha256"] = canonical_json_hash(cfg.config_fingerprint_material())
    layer.artifacts["config"] = str(config_path)
    for problem in doctor["problems"]:
        layer.errors.append(problem)
    for warning in doctor["warnings"]:
        layer.warnings.append(warning)
    layer.finish("passed" if not layer.errors else "failed")
    return layer


def _source_manifest_layer(cfg: SuiteConfig, work_dir: Path) -> Tuple[LayerResult, Path]:
    layer = LayerResult(name="layer5-source-manifest")
    manifest_path = work_dir / "manifests" / "source_tree.json"
    manifest = write_tree_manifest(
        Path(cfg.project_root),
        cfg.reproducibility.source_globs,
        cfg.reproducibility.exclude_globs,
        manifest_path,
    )
    verification = verify_tree_manifest(Path(cfg.project_root), manifest_path)
    layer.details["manifest"] = {
        "file_count": manifest["file_count"],
        "total_bytes": manifest["total_bytes"],
        "manifest_sha256": sha256_file(manifest_path),
    }
    layer.details["verification"] = verification
    layer.artifacts["source_manifest"] = str(manifest_path)
    if not verification["ok"]:
        layer.errors.append(f"source manifest self-verification failed: {verification}")
    layer.finish("passed" if not layer.errors else "failed")
    return layer, manifest_path


def _artifact_manifest_layer(cfg: SuiteConfig, work_dir: Path) -> Tuple[LayerResult, Path]:
    layer = LayerResult(name="layer5-artifact-manifest")
    manifest_path = work_dir / "manifests" / "final_artifacts.json"
    manifest = write_tree_manifest(
        Path(cfg.project_root),
        cfg.reproducibility.artifact_globs,
        [".git/**", "verification/**"],
        manifest_path,
    )
    layer.details["manifest"] = {
        "file_count": manifest["file_count"],
        "total_bytes": manifest["total_bytes"],
        "manifest_sha256": sha256_file(manifest_path),
    }
    layer.artifacts["artifact_manifest"] = str(manifest_path)
    if manifest["file_count"] == 0:
        layer.warnings.append("artifact manifest is empty; check reproducibility.artifact_globs")
    layer.finish("passed")
    return layer, manifest_path


def _prepare_distributed(cfg: SuiteConfig, work_dir: Path) -> LayerResult:
    layer = LayerResult(name="layer5-distribution")
    modules = read_modules(cfg)
    if cfg.distributed.enabled:
        paths = write_shard_manifests(cfg, work_dir, modules)
        layer.details["shard_manifests"] = [str(p) for p in paths]
        layer.details["shard_id"] = cfg.distributed.shard_id
        layer.details["shard_count"] = cfg.distributed.shard_count
        layer.details["modules_total"] = len(modules)
        if paths:
            shard_payload = json.loads(paths[cfg.distributed.shard_id].read_text(encoding="utf-8"))
            layer.details["modules_this_shard"] = shard_payload["module_count"]
    else:
        layer.details["distributed"] = False
        layer.details["modules_total"] = len(modules)
    layer.finish("passed")
    return layer


def run_verification(cfg: SuiteConfig, config_path: Path, stop_on_failure: bool = False) -> Tuple[VerificationReport, Dict[str, str]]:
    run_id = cfg.reproducibility.run_id or f"{int(time.time())}-{uuid.uuid4().hex[:12]}"
    project_root = Path(cfg.project_root)
    work_dir = project_root / "verification" / "runs" / run_id
    work_dir.mkdir(parents=True, exist_ok=False)
    dashboard_dir = work_dir / "dashboard"
    _event(work_dir, "run_started", run_id=run_id)

    report = VerificationReport(
        run_id=run_id,
        machine_id=cfg.reproducibility.machine_id,
        project_root=str(project_root),
    )
    report.config_sha256 = sha256_file(config_path)

    def add_layer(layer: LayerResult) -> None:
        report.add_layer(layer)
        _event(work_dir, "layer_finished", layer=layer.name, status=layer.status)
        write_progress_dashboard(report, dashboard_dir)

    preflight = _preflight_layer(cfg, work_dir, config_path)
    report.environment = preflight.details["doctor"]["environment"]
    add_layer(preflight)

    source_layer, source_manifest_path = _source_manifest_layer(cfg, work_dir)
    report.source_manifest_sha256 = sha256_file(source_manifest_path)
    add_layer(source_layer)

    dist_layer = _prepare_distributed(cfg, work_dir)
    add_layer(dist_layer)

    if stop_on_failure and any(layer.status == "failed" for layer in report.layers):
        report.finish()
        write_progress_dashboard(report, dashboard_dir)
        outputs = write_reports(report, cfg.project_path(cfg.report.out_dir), cfg.report.formats, cfg.report.write_pdf)
        return report, outputs

    build_layer = compile_project(cfg, work_dir)
    add_layer(build_layer)

    axiom_layer = check_axioms(cfg, work_dir)
    add_layer(axiom_layer)

    statement_layer = check_statement_identity(cfg, work_dir)
    add_layer(statement_layer)

    export_layer = export_proof_artifacts(cfg, work_dir)
    add_layer(export_layer)

    export_file = Path(export_layer.artifacts.get("export_file", work_dir / "export" / "proof_export.tar.gz"))
    constants_file = Path(export_layer.artifacts.get("constants", work_dir / "export" / "constants.json"))
    comparator_layer = comparator_run(cfg, work_dir, export_file)
    add_layer(comparator_layer)

    checker_layer = run_checkers(cfg, work_dir, export_file, constants_file)
    add_layer(checker_layer)

    artifact_layer, artifact_manifest_path = _artifact_manifest_layer(cfg, work_dir)
    report.artifact_manifest_sha256 = sha256_file(artifact_manifest_path)
    add_layer(artifact_layer)

    report.summary = _summary_text(report)
    report.finish()
    outputs = write_reports(report, cfg.project_path(cfg.report.out_dir), cfg.report.formats, cfg.report.write_pdf)
    _event(work_dir, "reports_written", outputs=outputs)

    json_report = Path(outputs.get("json", cfg.project_path(cfg.report.out_dir) / "verification_report.json"))
    certificate_path = work_dir / "certificate" / "verification_certificate.json"
    secret = os.environ.get(cfg.reproducibility.certificate_secret_env)
    signing_key = os.environ.get("RHVERIFY_SIGNING_KEY")
    try:
        build_certificate(
            json_report,
            certificate_path,
            run_id=run_id,
            machine_id=cfg.reproducibility.machine_id,
            secret=secret,
            private_key_path=Path(signing_key) if signing_key else None,
        )
        report.certificate_path = str(certificate_path)
        cert_check = verify_certificate(
            json_report,
            certificate_path,
            secret=secret,
            public_key_path=Path(os.environ["RHVERIFY_PUBLIC_KEY"]) if os.environ.get("RHVERIFY_PUBLIC_KEY") else None,
        )
        cert_layer = LayerResult(name="layer5-certificate")
        cert_layer.details["certificate"] = cert_check
        cert_layer.artifacts["certificate"] = str(certificate_path)
        if not cert_check["ok"]:
            cert_layer.errors.append(f"certificate verification failed: {cert_check['checks']}")
        cert_layer.finish("passed" if not cert_layer.errors else "failed")
        add_layer(cert_layer)
        report.finish()
        outputs = write_reports(report, cfg.project_path(cfg.report.out_dir), cfg.report.formats, cfg.report.write_pdf)
        _event(work_dir, "certificate_written", certificate=str(certificate_path), ok=cert_check["ok"])
    except Exception as exc:
        cert_layer = LayerResult(name="layer5-certificate")
        cert_layer.errors.append(f"certificate generation failed: {exc}")
        cert_layer.finish("failed")
        add_layer(cert_layer)
        report.finish()

    _event(work_dir, "run_finished", status=report.status)
    write_progress_dashboard(report, dashboard_dir)
    return report, outputs


def _summary_text(report: VerificationReport) -> str:
    if report.status != "passed":
        return "Verification incomplete or failed; inspect layer diagnostics before certification."
    return (
        "Compilation succeeded; final theorem axioms are within the configured trusted base; "
        "statement identity checks passed; proof export comparator and independent checkers accepted; "
        "reproducibility manifests and hash-chained certificate were produced."
    )


def aggregate_reports(report_paths: list[str], out_path: str) -> Dict[str, Any]:
    return aggregate_shard_reports([Path(p) for p in report_paths], Path(out_path))

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List

from .config import SuiteConfig
from .hashes import canonical_json, canonical_json_hash, sha256_file


def shard_items(items: List[str], shard_id: int, shard_count: int) -> List[str]:
    if shard_count <= 1:
        return list(items)
    return [item for idx, item in enumerate(items) if idx % shard_count == shard_id]


def coordinator_dir(cfg: SuiteConfig, work_dir: Path) -> Path:
    path = Path(cfg.distributed.coordinator_dir)
    if not path.is_absolute():
        path = work_dir / path
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_shard_manifests(cfg: SuiteConfig, work_dir: Path, modules: List[str]) -> List[Path]:
    directory = coordinator_dir(cfg, work_dir)
    paths: List[Path] = []
    material = {"modules": modules, "shard_count": cfg.distributed.shard_count}
    digest = canonical_json_hash(material)
    for shard_id in range(cfg.distributed.shard_count):
        selected = shard_items(modules, shard_id, cfg.distributed.shard_count)
        payload = {
            "schema_version": 1,
            "run_material_sha256": digest,
            "shard_id": shard_id,
            "shard_count": cfg.distributed.shard_count,
            "modules": selected,
            "module_count": len(selected),
        }
        path = directory / f"shard_{shard_id:04d}.of_{cfg.distributed.shard_count:04d}.json"
        path.write_text(canonical_json(payload) + "\n", encoding="utf-8")
        paths.append(path)
    return paths


def load_shard_manifests(directory: Path) -> List[Dict[str, Any]]:
    manifests: List[Dict[str, Any]] = []
    for path in sorted(directory.glob("shard_*.json")):
        manifests.append(json.loads(path.read_text(encoding="utf-8")))
    return manifests


def aggregate_shard_reports(report_paths: Iterable[Path], out_path: Path) -> Dict[str, Any]:
    reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in report_paths]
    layer_status: Dict[str, str] = {}
    layer_sources: Dict[str, List[str]] = {}
    errors: List[str] = []
    for report in reports:
        run_id = report.get("run_id", "unknown")
        for layer in report.get("layers", []):
            name = layer.get("name", "unknown")
            status = layer.get("status", "unknown")
            layer_sources.setdefault(name, []).append(run_id)
            if name not in layer_status:
                layer_status[name] = status
            elif status == "failed" or (layer_status[name] == "passed" and status != "passed"):
                layer_status[name] = status
    status = "passed" if reports and all(s == "passed" for s in layer_status.values()) else "failed"
    aggregated = {
        "schema_version": 1,
        "status": status,
        "source_report_count": len(reports),
        "source_report_hashes": [sha256_file(Path(p)) for p in report_paths],
        "layer_status": layer_status,
        "layer_sources": layer_sources,
        "errors": errors,
        "reports": reports,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(aggregated, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return aggregated

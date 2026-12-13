from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class CommandResult:
    args: List[str]
    cwd: str
    returncode: int
    stdout_path: str
    stderr_path: str
    duration_seconds: float
    max_rss_kb: Optional[int] = None
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


@dataclass
class LayerResult:
    name: str
    status: str = "pending"  # pending|passed|failed|skipped
    started_at: float = field(default_factory=time.time)
    ended_at: Optional[float] = None
    details: Dict[str, Any] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    artifacts: Dict[str, str] = field(default_factory=dict)

    def finish(self, status: Optional[str] = None) -> None:
        self.ended_at = time.time()
        if status is not None:
            self.status = status

    @property
    def duration_seconds(self) -> Optional[float]:
        if self.ended_at is None:
            return None
        return self.ended_at - self.started_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_seconds": self.duration_seconds,
            "details": self.details,
            "errors": self.errors,
            "warnings": self.warnings,
            "artifacts": self.artifacts,
        }


@dataclass
class VerificationReport:
    schema_version: int = 1
    suite_version: str = "0.1.0"
    run_id: str = ""
    machine_id: str = ""
    project_root: str = ""
    started_at: float = field(default_factory=time.time)
    ended_at: Optional[float] = None
    environment: Dict[str, Any] = field(default_factory=dict)
    config_sha256: Optional[str] = None
    source_manifest_sha256: Optional[str] = None
    artifact_manifest_sha256: Optional[str] = None
    layers: List[LayerResult] = field(default_factory=list)
    certificate_path: Optional[str] = None
    status: str = "pending"
    summary: str = ""

    def add_layer(self, layer: LayerResult) -> None:
        self.layers.append(layer)

    def finish(self) -> None:
        self.ended_at = time.time()
        if any(layer.status == "failed" for layer in self.layers):
            self.status = "failed"
        elif self.layers and all(layer.status in {"passed", "skipped"} for layer in self.layers):
            self.status = "passed"
        else:
            self.status = "incomplete"

    @property
    def duration_seconds(self) -> Optional[float]:
        if self.ended_at is None:
            return None
        return self.ended_at - self.started_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "suite_version": self.suite_version,
            "run_id": self.run_id,
            "machine_id": self.machine_id,
            "project_root": self.project_root,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_seconds": self.duration_seconds,
            "status": self.status,
            "summary": self.summary,
            "environment": self.environment,
            "config_sha256": self.config_sha256,
            "source_manifest_sha256": self.source_manifest_sha256,
            "artifact_manifest_sha256": self.artifact_manifest_sha256,
            "certificate_path": self.certificate_path,
            "layers": [layer.to_dict() for layer in self.layers],
        }


def result_dict(result: CommandResult) -> Dict[str, Any]:
    return {
        "args": result.args,
        "cwd": result.cwd,
        "returncode": result.returncode,
        "stdout_path": result.stdout_path,
        "stderr_path": result.stderr_path,
        "duration_seconds": result.duration_seconds,
        "max_rss_kb": result.max_rss_kb,
        "timed_out": result.timed_out,
        "ok": result.ok,
    }


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)

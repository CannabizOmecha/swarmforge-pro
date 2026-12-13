from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import yaml
except Exception:  # pragma: no cover - PyYAML is declared, but CLI stays importable without it.
    yaml = None


STANDARD_LEAN_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class TheoremRef:
    module: str
    name: str
    expected_statement: Optional[str] = None
    expected_statement_file: Optional[str] = None

    @property
    def constant(self) -> str:
        if self.name.startswith(self.module + "."):
            return self.name
        return f"{self.module}.{self.name}"


@dataclass
class ToolchainConfig:
    lean_exe: str = "lean"
    lake_exe: str = "lake"
    expected_lean_version: Optional[str] = None
    mathlib_commit: Optional[str] = None
    env: Dict[str, str] = field(default_factory=dict)


@dataclass
class BuildConfig:
    jobs: int = max(1, os.cpu_count() or 1)
    timeout_seconds: int = 86400
    keep_going: bool = False
    warnings_as_errors: bool = True
    resume: bool = True
    modules_file: Optional[str] = None
    extra_lake_args: List[str] = field(default_factory=list)
    build_targets: List[str] = field(default_factory=list)


@dataclass
class ExportConfig:
    mode: str = "command"  # command|olean-artifact|lean-print
    out_dir: str = "verification/export"
    export_command: List[str] = field(default_factory=list)
    format: str = "auto"
    include_source_manifest: bool = True
    comparator_command: List[str] = field(default_factory=list)


@dataclass
class StatementConfig:
    expected_module: Optional[str] = None
    expected_constant: Optional[str] = None
    expected_statement: Optional[str] = None
    expected_statement_file: Optional[str] = None
    comparators: List[str] = field(default_factory=lambda: ["token-normalized", "lean-expr-dump"])
    external_command: List[str] = field(default_factory=list)
    alpha_normalize: bool = True


@dataclass
class CheckerConfig:
    name: str
    adapter: str = "command"  # command|lean-kernel
    language: str = "unknown"
    trusted_base: str = "unknown"
    command: List[str] = field(default_factory=list)
    required: bool = True
    timeout_seconds: int = 86400
    env: Dict[str, str] = field(default_factory=dict)


@dataclass
class ReproConfig:
    source_globs: List[str] = field(default_factory=lambda: ["**/*.lean", "lakefile.lean", "lakefile.toml", "lean-toolchain", "lake-manifest.json"])
    exclude_globs: List[str] = field(default_factory=lambda: [".lake/**", ".git/**", "verification/**", "build/**"])
    artifact_globs: List[str] = field(default_factory=lambda: [".lake/build/lib/lean/**/*.olean", ".lake/build/**/*.c", ".lake/build/**/*.o"])
    certificate_secret_env: str = "RHVERIFY_CERT_SECRET"
    machine_id: str = field(default_factory=lambda: os.environ.get("RHVERIFY_MACHINE_ID", "unknown-machine"))
    run_id: Optional[str] = None


@dataclass
class ReportConfig:
    out_dir: str = "verification/reports"
    formats: List[str] = field(default_factory=lambda: ["json", "markdown", "html"])
    write_pdf: bool = False


@dataclass
class DistributedConfig:
    enabled: bool = False
    shard_id: int = 0
    shard_count: int = 1
    coordinator_dir: str = "verification/coordinator"


@dataclass
class SuiteConfig:
    version: int = 1
    project_root: str = "."
    final_theorems: List[TheoremRef] = field(default_factory=list)
    allowed_axioms: set[str] = field(default_factory=lambda: set(STANDARD_LEAN_AXIOMS))
    toolchain: ToolchainConfig = field(default_factory=ToolchainConfig)
    build: BuildConfig = field(default_factory=BuildConfig)
    export: ExportConfig = field(default_factory=ExportConfig)
    statement: StatementConfig = field(default_factory=StatementConfig)
    checkers: List[CheckerConfig] = field(default_factory=list)
    reproducibility: ReproConfig = field(default_factory=ReproConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    distributed: DistributedConfig = field(default_factory=DistributedConfig)
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "SuiteConfig":
        cfg_path = Path(path)
        if not cfg_path.exists():
            raise ConfigError(f"configuration file does not exist: {cfg_path}")
        text = cfg_path.read_text(encoding="utf-8")
        if cfg_path.suffix.lower() in {".yaml", ".yml"}:
            if yaml is None:
                raise ConfigError("PyYAML is required to read YAML configuration files")
            data = yaml.safe_load(text)
        else:
            data = json.loads(text)
        if not isinstance(data, dict):
            raise ConfigError("configuration root must be a mapping")
        return cls.from_dict(data, base_dir=cfg_path.parent)

    @classmethod
    def from_dict(cls, data: Dict[str, Any], base_dir: str | Path = ".") -> "SuiteConfig":
        version = int(data.get("version", 1))
        if version != 1:
            raise ConfigError(f"unsupported configuration version: {version}")
        base = Path(base_dir)

        def abspath(value: Optional[str]) -> Optional[str]:
            if value is None:
                return None
            p = Path(value)
            return str(p if p.is_absolute() else base / p)

        theorem_items = data.get("final_theorems", [])
        theorems: List[TheoremRef] = []
        if not isinstance(theorem_items, list) or not theorem_items:
            raise ConfigError("final_theorems must be a non-empty list")
        for item in theorem_items:
            if not isinstance(item, dict):
                raise ConfigError("each final theorem must be a mapping")
            module = str(item.get("module", "")).strip()
            name = str(item.get("name", "")).strip()
            if not module or not name:
                raise ConfigError("each final theorem requires module and name")
            theorems.append(
                TheoremRef(
                    module=module,
                    name=name,
                    expected_statement=item.get("expected_statement"),
                    expected_statement_file=abspath(item.get("expected_statement_file")),
                )
            )

        toolchain_data = data.get("toolchain", {})
        toolchain = ToolchainConfig(
            lean_exe=str(toolchain_data.get("lean_exe", "lean")),
            lake_exe=str(toolchain_data.get("lake_exe", "lake")),
            expected_lean_version=toolchain_data.get("expected_lean_version"),
            mathlib_commit=toolchain_data.get("mathlib_commit"),
            env={str(k): str(v) for k, v in toolchain_data.get("env", {}).items()},
        )

        build_data = data.get("build", {})
        build = BuildConfig(
            jobs=max(1, int(build_data.get("jobs", max(1, os.cpu_count() or 1)))),
            timeout_seconds=int(build_data.get("timeout_seconds", 86400)),
            keep_going=bool(build_data.get("keep_going", False)),
            warnings_as_errors=bool(build_data.get("warnings_as_errors", True)),
            resume=bool(build_data.get("resume", True)),
            modules_file=abspath(build_data.get("modules_file")),
            extra_lake_args=[str(x) for x in build_data.get("extra_lake_args", [])],
            build_targets=[str(x) for x in build_data.get("build_targets", [])],
        )

        export_data = data.get("export", {})
        export = ExportConfig(
            mode=str(export_data.get("mode", "command")),
            out_dir=str(export_data.get("out_dir", "verification/export")),
            export_command=[str(x) for x in export_data.get("export_command", [])],
            format=str(export_data.get("format", "auto")),
            include_source_manifest=bool(export_data.get("include_source_manifest", True)),
            comparator_command=[str(x) for x in export_data.get("comparator_command", [])],
        )
        if export.mode not in {"command", "olean-artifact", "lean-print"}:
            raise ConfigError("export.mode must be one of: command, olean-artifact, lean-print")
        if export.mode == "command" and not export.export_command:
            raise ConfigError("export.export_command is required when export.mode=command")

        statement_data = data.get("statement", {})
        statement = StatementConfig(
            expected_module=statement_data.get("expected_module"),
            expected_constant=statement_data.get("expected_constant"),
            expected_statement=statement_data.get("expected_statement"),
            expected_statement_file=abspath(statement_data.get("expected_statement_file")),
            comparators=[str(x) for x in statement_data.get("comparators", ["token-normalized", "lean-expr-dump"])],
            external_command=[str(x) for x in statement_data.get("external_command", [])],
            alpha_normalize=bool(statement_data.get("alpha_normalize", True)),
        )
        if len(set(statement.comparators)) < 2:
            raise ConfigError("statement.comparators must contain at least two independent methods")

        checker_items = data.get("checkers", [])
        checkers: List[CheckerConfig] = []
        for item in checker_items:
            if not isinstance(item, dict) or not item.get("name"):
                raise ConfigError("each checker requires a name")
            checkers.append(
                CheckerConfig(
                    name=str(item["name"]),
                    adapter=str(item.get("adapter", "command")),
                    language=str(item.get("language", "unknown")),
                    trusted_base=str(item.get("trusted_base", "unknown")),
                    command=[str(x) for x in item.get("command", [])],
                    required=bool(item.get("required", True)),
                    timeout_seconds=int(item.get("timeout_seconds", 86400)),
                    env={str(k): str(v) for k, v in item.get("env", {}).items()},
                )
            )
        if len(checkers) < 3:
            raise ConfigError("at least three checkers are required: Lean kernel plus two independent checkers")
        adapters = {c.adapter for c in checkers}
        if "lean-kernel" not in adapters:
            raise ConfigError("one checker must use adapter=lean-kernel")
        independent = {c.name for c in checkers if c.adapter != "lean-kernel"}
        if len(independent) < 2:
            raise ConfigError("at least two non-Lean-kernel checkers are required")

        repro_data = data.get("reproducibility", {})
        repro = ReproConfig(
            source_globs=[str(x) for x in repro_data.get("source_globs", ["**/*.lean", "lakefile.lean", "lakefile.toml", "lean-toolchain", "lake-manifest.json"])],
            exclude_globs=[str(x) for x in repro_data.get("exclude_globs", [".lake/**", ".git/**", "verification/**", "build/**"])],
            artifact_globs=[str(x) for x in repro_data.get("artifact_globs", [".lake/build/lib/lean/**/*.olean"])],
            certificate_secret_env=str(repro_data.get("certificate_secret_env", "RHVERIFY_CERT_SECRET")),
            machine_id=str(repro_data.get("machine_id", os.environ.get("RHVERIFY_MACHINE_ID", "unknown-machine"))),
            run_id=repro_data.get("run_id"),
        )

        report_data = data.get("report", {})
        report = ReportConfig(
            out_dir=str(report_data.get("out_dir", "verification/reports")),
            formats=[str(x) for x in report_data.get("formats", ["json", "markdown", "html"])],
            write_pdf=bool(report_data.get("write_pdf", False)),
        )

        dist_data = data.get("distributed", {})
        distributed = DistributedConfig(
            enabled=bool(dist_data.get("enabled", False)),
            shard_id=int(dist_data.get("shard_id", 0)),
            shard_count=max(1, int(dist_data.get("shard_count", 1))),
            coordinator_dir=str(dist_data.get("coordinator_dir", "verification/coordinator")),
        )
        if distributed.shard_id >= distributed.shard_count:
            raise ConfigError("distributed.shard_id must be smaller than distributed.shard_count")

        allowed = data.get("allowed_axioms", sorted(STANDARD_LEAN_AXIOMS))
        cfg = cls(
            version=version,
            project_root=str(Path(data.get("project_root", ".")).resolve() if Path(data.get("project_root", ".")).is_absolute() else (base / data.get("project_root", ".")).resolve()),
            final_theorems=theorems,
            allowed_axioms={str(x) for x in allowed},
            toolchain=toolchain,
            build=build,
            export=export,
            statement=statement,
            checkers=checkers,
            reproducibility=repro,
            report=report,
            distributed=distributed,
            raw=data,
        )
        cfg._validate()
        return cfg

    def _validate(self) -> None:
        root = Path(self.project_root)
        if not root.exists():
            raise ConfigError(f"project_root does not exist: {root}")
        if not root.is_dir():
            raise ConfigError(f"project_root is not a directory: {root}")
        for checker in self.checkers:
            if checker.adapter not in {"command", "lean-kernel"}:
                raise ConfigError(f"unknown checker adapter for {checker.name}: {checker.adapter}")
            if checker.adapter == "command" and not checker.command:
                raise ConfigError(f"checker {checker.name} requires command entries")

    def project_path(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else Path(self.project_root) / p

    def config_fingerprint_material(self) -> Dict[str, Any]:
        data = dict(self.raw)
        data.pop("reproducibility", None)
        return data

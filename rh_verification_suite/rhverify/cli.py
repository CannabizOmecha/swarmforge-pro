from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .certificate import verify_certificate
from .config import ConfigError, SuiteConfig
from .doctor import doctor_report
from .engine import aggregate_reports, run_verification
from .hashes import sha256_file, verify_tree_manifest, write_tree_manifest

EXAMPLE_CONFIG = """version: 1
project_root: /absolute/path/to/lean-project
final_theorems:
  - module: Mathlib.NumberTheory.RiemannHypothesis
    name: riemann_hypothesis
    expected_statement: |
      RiemannHypothesis
allowed_axioms: [propext, Classical.choice, Quot.sound]
toolchain:
  lean_exe: lean
  lake_exe: lake
  expected_lean_version: Lean 4.x.x
  mathlib_commit: 0000000000000000000000000000000000000000
  env: {}
build:
  jobs: 16
  timeout_seconds: 172800
  keep_going: false
  warnings_as_errors: true
  resume: true
  modules_file: verification/modules.txt
  extra_lake_args: []
  build_targets: []
statement:
  expected_module: Mathlib.NumberTheory.RiemannHypothesis
  expected_constant: Mathlib.NumberTheory.RiemannHypothesis.riemann_hypothesis
  comparators: [token-normalized, lean-expr-dump]
  external_command: []
export:
  mode: command
  out_dir: verification/export
  export_command:
    - /absolute/path/to/proof-term-exporter
    - --project
    - '{project_root}'
    - --constants-file
    - '{constants_file}'
    - --output
    - '{export_file}'
  comparator_command: []
checkers:
  - name: lean-official-kernel
    adapter: lean-kernel
    language: Lean
    trusted_base: Lean 4 kernel
    command: []
    required: true
  - name: nanoda-independent
    adapter: command
    language: C++
    trusted_base: independent nanoda kernel
    command: [/absolute/path/to/nanoda, '{export_file}']
    required: true
  - name: con-leche-independent
    adapter: command
    language: Rust
    trusted_base: independent con-leche checker
    command: [/absolute/path/to/con-leche, 'check', '{export_file}']
    required: true
reproducibility:
  source_globs: ['**/*.lean', 'lakefile.lean', 'lakefile.toml', 'lean-toolchain', 'lake-manifest.json']
  exclude_globs: ['.lake/**', '.git/**', 'verification/**', 'build/**']
  artifact_globs: ['.lake/build/lib/lean/**/*.olean']
  certificate_secret_env: RHVERIFY_CERT_SECRET
  machine_id: local-machine
report:
  out_dir: verification/reports
  formats: [json, markdown, html]
  write_pdf: false
distributed:
  enabled: false
  shard_id: 0
  shard_count: 1
  coordinator_dir: verification/coordinator
"""


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_verify(args: argparse.Namespace) -> int:
    try:
        cfg = SuiteConfig.load(args.config)
        report, outputs = run_verification(cfg, Path(args.config), stop_on_failure=args.stop_on_failure)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"verification failed to run: {exc}", file=sys.stderr)
        return 2
    summary = report.to_dict()
    _print_json(
        {
            "status": report.status,
            "run_id": report.run_id,
            "machine_id": report.machine_id,
            "outputs": outputs,
            "layers": [
                {"name": layer.name, "status": layer.status, "errors": layer.errors, "warnings": layer.warnings}
                for layer in report.layers
            ],
            "report": summary,
        }
    )
    return 0 if report.status == "passed" else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    try:
        cfg = SuiteConfig.load(args.config)
        result = doctor_report(cfg)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_hash_tree(args: argparse.Namespace) -> int:
    manifest = write_tree_manifest(Path(args.root), args.include, args.exclude, Path(args.out))
    manifest_path = Path(args.out).resolve()
    _print_json({"manifest": str(manifest_path), "manifest_sha256": sha256_file(manifest_path), "file_count": manifest["file_count"], "total_bytes": manifest["total_bytes"]})
    return 0


def cmd_verify_tree(args: argparse.Namespace) -> int:
    result = verify_tree_manifest(Path(args.root), Path(args.manifest))
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_cert_verify(args: argparse.Namespace) -> int:
    result = verify_certificate(
        Path(args.report),
        Path(args.certificate),
        secret=args.secret,
        public_key_path=Path(args.public_key) if args.public_key else None,
    )
    _print_json(result)
    return 0 if result["ok"] else 1


def cmd_aggregate(args: argparse.Namespace) -> int:
    result = aggregate_reports(args.reports, args.out)
    _print_json({"status": result["status"], "out": args.out, "layer_status": result["layer_status"]})
    return 0 if result["status"] == "passed" else 1


def cmd_init_config(args: argparse.Namespace) -> int:
    out = Path(args.out)
    if out.exists() and not args.force:
        print(f"refusing to overwrite existing file without --force: {out}", file=sys.stderr)
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    text = EXAMPLE_CONFIG
    if args.project_root:
        text = text.replace("/absolute/path/to/lean-project", str(Path(args.project_root).resolve()))
    out.write_text(text, encoding="utf-8")
    print(str(out))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rhverify", description="Layered reproducible verification for massive Lean 4 formalizations")
    sub = parser.add_subparsers(dest="command", required=True)

    verify = sub.add_parser("verify", help="run the complete verification pipeline")
    verify.add_argument("--config", required=True, help="YAML or JSON configuration file")
    verify.add_argument("--stop-on-failure", action="store_true", help="stop after preflight/build failures")
    verify.set_defaults(func=cmd_verify)

    doctor = sub.add_parser("doctor", help="check tool and checker availability")
    doctor.add_argument("--config", required=True)
    doctor.set_defaults(func=cmd_doctor)

    hash_tree = sub.add_parser("hash-tree", help="write a canonical source-tree manifest")
    hash_tree.add_argument("--root", required=True)
    hash_tree.add_argument("--include", action="append", required=True)
    hash_tree.add_argument("--exclude", action="append", default=[])
    hash_tree.add_argument("--out", required=True)
    hash_tree.set_defaults(func=cmd_hash_tree)

    verify_tree = sub.add_parser("verify-tree", help="verify a source-tree manifest")
    verify_tree.add_argument("--root", required=True)
    verify_tree.add_argument("--manifest", required=True)
    verify_tree.set_defaults(func=cmd_verify_tree)

    cert = sub.add_parser("cert-verify", help="verify a hash-chained report certificate")
    cert.add_argument("--report", required=True)
    cert.add_argument("--certificate", required=True)
    cert.add_argument("--secret", help="HMAC secret if the certificate is HMAC-signed")
    cert.add_argument("--public-key", help="OpenSSL public key if the certificate is asymmetrically signed")
    cert.set_defaults(func=cmd_cert_verify)

    aggregate = sub.add_parser("aggregate", help="aggregate independent machine reports")
    aggregate.add_argument("--reports", nargs="+", required=True)
    aggregate.add_argument("--out", required=True)
    aggregate.set_defaults(func=cmd_aggregate)

    init = sub.add_parser("init-config", help="write an example configuration")
    init.add_argument("--out", required=True)
    init.add_argument("--project-root")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init_config)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

# RHVerify — Layered Lean 4 Verification Suite

RHVerify is a reproducible verification harness for very large Lean 4 + Mathlib formalizations. It is designed for projects at the scale described in the specification: hundreds of thousands of modules, long-running distributed builds, strict axiom auditing, statement identity checks, proof export comparison, and multi-kernel acceptance.

The suite is intentionally orchestrated outside Lean so that independent machines can run the same layered checks and compare canonical reports. Lean remains the source of truth for compilation, kernel checking, axiom reporting, and statement elaboration.

## What a successful run establishes

A passing RHVerify run reports:

1. The project compiled under the pinned Lean/Lake toolchain.
2. Every configured final theorem was inspected with Lean's `#print axioms`.
3. Only the configured trusted axioms appeared, normally `propext`, `Classical.choice`, and `Quot.sound`.
4. Source scans found no `sorry`, `admit`, `unsafe`, `implemented_by`, or `native_decide` escapees.
5. Final theorem statements matched the configured canonical statements using at least two independent comparison methods.
6. Proof artifacts were exported and tied to the exact source and build-artifact manifests.
7. Lean's official kernel path and at least two independent checkers accepted the export.
8. Source trees, artifacts, reports, and certificates were hashed and made reproducible across machines.

It does **not** prove the Riemann Hypothesis by itself, and it does not replace independent mathematical review. It verifies the mechanical claims above for a particular source tree, toolchain, theorem statement, and proof export.

## Repository layout

```text
rhverify/                  Python package and CLI
  cli.py                   Single entry-point command
  engine.py                Layer orchestration
  config.py                Validated run configuration
  lean.py                  Lake/Lean build and Lean-output parsing
  axioms.py                Standard-axiom audit
  statement.py             Statement normalization and comparison
  exporter.py              Proof export and comparator support
  checkers/                Lean-kernel and external checker adapters
  hashes.py                SHA-256 manifests and hash chains
  certificate.py           Hash-chained/HMAC/OpenSSL certificates
  report.py                JSON, Markdown, HTML, optional PDF reports
  dashboard.py             Long-running progress dashboard
  distributed.py           File-based sharding and aggregation
examples/                  Example configuration and expected output
tests/                     Unit tests
docs/                      Architecture, trust model, and checker guide
```

## One-time setup

Requirements:

- Python 3.10+
- PyYAML
- Lean 4 and Lake available on `PATH` or configured by absolute path
- The target project's `lean-toolchain`, `lakefile.*`, and `lake-manifest.json`
- External checker executables for the independent checker adapters

Install the CLI:

```bash
cd rh_verification_suite
python3 -m pip install -e .
rhverify --help
```

Without installation, run:

```bash
python3 -m rhverify.cli --help
```

## Configure a verification run

Create an example configuration:

```bash
rhverify init-config \
  --project-root /absolute/path/to/lean-project \
  --out verification/rh_proof.yaml
```

Edit these fields before running:

- `project_root`
- `final_theorems`
- `toolchain.expected_lean_version`
- `toolchain.mathlib_commit`
- `build.modules_file`, if module names cannot be derived from file paths
- `statement.comparators`
- `export.export_command` or `export.mode`
- every required `checkers[*].command`

See `examples/config/rh_proof.scale.example.yaml` for a full annotated-style configuration.

## Run the pipeline

Preflight first:

```bash
rhverify doctor --config verification/rh_proof.yaml
```

Then run the complete suite:

```bash
rhverify verify --config verification/rh_proof.yaml
```

For a long build, inspect the live dashboard:

```text
verification/runs/<run-id>/dashboard/dashboard.html
```

Reports are written to the configured report directory, normally:

```text
verification/reports/verification_report.json
verification/reports/verification_report.md
verification/reports/verification_report.html
verification/runs/<run-id>/certificate/verification_certificate.json
```

Return code `0` means every required layer passed. Return code `1` means at least one required layer failed or was rejected. Return code `2` means the configuration was invalid or the suite could not start.

## Reproduce on independent machines

Use the same source tree, Lean toolchain, Mathlib commit, configuration, and external checker versions. Set a stable machine identifier:

```bash
export RHVERIFY_MACHINE_ID=machine-a
rhverify verify --config verification/rh_proof.yaml
```

On a second machine:

```bash
export RHVERIFY_MACHINE_ID=machine-b
rhverify verify --config verification/rh_proof.yaml
```

Compare the canonical fields in both JSON reports:

- `config_sha256`
- `source_manifest_sha256`
- `artifact_manifest_sha256`
- `layers[*].details.export_sha256` where present
- final `status`

For a shared HMAC-chained certificate:

```bash
export RHVERIFY_CERT_SECRET='shared-auditor-secret'
rhverify verify --config verification/rh_proof.yaml
rhverify cert-verify \
  --report verification/reports/verification_report.json \
  --certificate verification/runs/<run-id>/certificate/verification_certificate.json \
  --secret "$RHVERIFY_CERT_SECRET"
```

For OpenSSL signing, set `RHVERIFY_SIGNING_KEY` to a private key during the run and `RHVERIFY_PUBLIC_KEY` during verification.

## Distributed sharding

RHVerify writes deterministic shard manifests for module-level distribution:

1. Set `distributed.enabled: true` and `distributed.shard_count: N`.
2. Give each machine a distinct `distributed.shard_id`.
3. Run the same configuration on each machine with the same coordinator directory semantics.
4. Aggregate the resulting reports:

```bash
rhverify aggregate \
  --reports machine-a/verification/reports/verification_report.json \
             machine-b/verification/reports/verification_report.json \
  --out verification/aggregated_report.json
```

The current distribution backend is deliberately file-based and auditable. Shared filesystems, `rsync`, or object storage can carry the reports between machines.

## Tests

```bash
cd rh_verification_suite
python3 -m unittest discover -s tests -v
```

## Safety and soundness defaults

- Warnings are failures by default because large proof imports can hide elaboration issues in log noise.
- `sorry`, `admit`, `unsafe`, `implemented_by`, and `native_decide` are hard failures.
- `axiom` and `opaque` are flagged for manual review because they may be legitimate in infrastructure code.
- A run cannot pass with fewer than two accepted non-Lean-kernel checkers.
- Missing required checker executables fail the run rather than being silently ignored.
- Reports are canonical JSON so independent parties can hash and compare them.

## Documentation

- `docs/ARCHITECTURE.md` — layers, data flow, and trust boundaries
- `docs/TRUST_MODEL.md` — what is trusted, what is checked, and what remains outside the suite
- `docs/ADDING_CHECKERS.md` — how to add nanoda-style, con-leche-style, or custom checkers
- `examples/config/rh_proof.scale.example.yaml` — RH-proof-scale configuration template
- `examples/expected_output/` — illustrative output format

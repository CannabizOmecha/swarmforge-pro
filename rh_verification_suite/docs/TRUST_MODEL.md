# Trust Model

RHVerify is an empirical verification suite, not a self-verifying proof checker. Its purpose is to make the evidence around a massive Lean formalization explicit, reproducible, and independently auditable.

## Trusted base

A minimal RHVerify deployment trusts:

1. The Python standard library and PyYAML for orchestration.
2. The suite's parsers and canonicalization logic.
3. Lean 4, Lake, the target Mathlib commit, and the target source tree for mathematical claims.
4. Each external checker's implementation and runtime for its independent acceptance claim.
5. The operating system, CPU, and storage for ordinary execution integrity.

The orchestration layer is intentionally small compared with the theorem-proving layer. It does not elaborate Lean proofs and does not decide theorem truth.

## Checked claims

- **Exact source**: SHA-256 source-tree manifests bind reports to files.
- **Compilation**: Lake/Lean build success and diagnostic policy bind the source to compiled artifacts.
- **Axiom purity**: Lean's own `#print axioms` output is parsed for each final constant.
- **Statement identity**: Candidate statements are compared against expected canonical statements through at least two methods.
- **Export binding**: Export metadata contains source and build-artifact manifest hashes.
- **Multi-kernel acceptance**: At least two non-Lean-kernel checkers must accept the export.
- **Report integrity**: Reports are canonical JSON and covered by a hash-chained certificate.

## Not checked

- The informal mathematical literature or human peer review.
- The absence of bugs in Lean itself.
- The absence of shared flaws across nominally independent checkers.
- The provenance or security of machines unless the operator separately controls them.
- The semantic adequacy of theorem names unless statement identity is configured correctly.

## Configuration is part of the trusted input

The expected theorem statement, allowed axioms, module names, exporter command, and checker commands are security-sensitive configuration. A successful report is only meaningful for the exact configuration used in the run. RHVerify therefore records the configuration hash and embeds the source manifest hash in the report.

## Recommended cross-party procedure

1. Agree on a canonical repository commit, `lean-toolchain`, `lake-manifest.json`, expected statements, and checker versions.
2. Generate a source manifest on one machine and copy it to all participants.
3. Each participant independently runs `rhverify doctor` and `rhverify verify`.
4. Compare `source_manifest_sha256`, `config_sha256`, artifact hashes, export hashes, checker names, and final status.
5. Use a shared HMAC secret or published OpenSSL key for certificate verification.
6. Publish the JSON report, certificate, manifest, and relevant checker version logs.

## Failure interpretation

- **Build failure**: the claimed formalization did not compile in the reported environment.
- **Axiom failure**: the final theorem escaped the configured trusted axiom base.
- **Statement failure**: the code proved a different proposition or the comparison configuration was wrong.
- **Checker failure**: independent mechanical checking was not achieved; do not treat the run as multi-kernel verified.
- **Manifest/certificate failure**: reproducibility evidence is broken even if Lean checks passed.

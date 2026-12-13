# Architecture and Trust Boundaries

## High-level flow

```mermaid
flowchart LR
  CFG[Validated YAML/JSON config] --> PRE[Layer 0: preflight and versions]
  SRC[Source tree] --> SM[Layer 5: source manifest]
  PRE --> BUILD[Layer 1: Lake/Lean compilation]
  SM --> BUILD
  BUILD --> AX[Layer 2: #print axioms audit]
  BUILD --> STMT[Layer 3: statement identity]
  BUILD --> EXPORT[Layer 4: proof export]
  EXPORT --> CMP[Export comparator]
  EXPORT --> KERNEL[Lean official kernel adapter]
  EXPORT --> EXT1[Independent checker A]
  EXPORT --> EXT2[Independent checker B]
  AX --> REPORT[Canonical JSON report]
  STMT --> REPORT
  KERNEL --> REPORT
  EXT1 --> REPORT
  EXT2 --> REPORT
  SM --> CERT[Hash-chained certificate]
  REPORT --> CERT
  REPORT --> MD[Markdown/HTML dashboard]
```

The implementation is deliberately layered: each layer consumes only the artifacts and metadata it needs, records machine-readable evidence, and leaves enough logs for another party to reproduce or challenge the result.

## Layers

### Layer 0 — Preflight

- Reads the validated configuration.
- Records OS, CPU count, Python version, Lean version, Lake version, OpenSSL/Pandoc availability, and checker versions.
- Fails early when required tools are absent.
- Pins the intended Lean version and Mathlib commit in the report.

### Layer 1 — Compilation and module integrity

- Runs `lake build` with a timeout, job count, resume state, and optional explicit targets.
- Emits module/source statistics: Lean files, module count, lines, bytes.
- Treats warnings as failures by default.
- Writes a canonical build-artifact manifest over `.olean`/configured artifacts.
- Stores resume state so interrupted builds can be continued.

### Layer 2 — Axiom dependency analysis

- Generates a Lean file importing every module that contains a final theorem.
- Emits `#print axioms <constant>` for every final theorem.
- Parses Lean's axiom report and compares it with the configured allowlist.
- Scans all Lean source for serious escapees: `sorry`, `admit`, `unsafe`, `implemented_by`, and `native_decide`.
- Flags `axiom` and `opaque` for human review because they may be legitimate infrastructure rather than proof gaps.

### Layer 3 — Statement identity

- Emits `#check <constant>` and parses the theorem's proposition.
- Compares candidate propositions against canonical expected statements.
- Supports multiple comparators:
  - `token-normalized`: canonical lexical comparison after comments, proof removal, Unicode normalization, and conservative alpha-normalization.
  - `lean-expr-dump`: pretty-printed Lean expression comparison through Lean's own elaborator.
  - `external`: an independently implemented command receiving candidate and expected statement files.
- Requires at least two configured methods; unknown methods are not silently accepted.

### Layer 4 — Export and independent checking

- Creates a proof-artifact export using one of three modes:
  - `olean-artifact`: deterministic tar archive of compiled artifacts.
  - `lean-print`: Lean textual print export.
  - `command`: project-specific raw proof-term exporter.
- Includes constants, source-manifest hash, and build-artifact hash in export metadata.
- Runs a comparator check to ensure the export corresponds to the compiled project.
- Runs the official Lean kernel adapter plus configured external checkers.
- Records status, timing, memory, stdout/stderr paths, and checker identity for every checker.

### Layer 5 — Reproducibility and certificates

- Writes canonical SHA-256 manifests for the source tree and final artifacts.
- Writes deterministic shard manifests when distributed mode is enabled.
- Writes a JSON, Markdown, and auto-refreshing HTML dashboard.
- Creates a hash-chained certificate over the report.
- Optionally HMAC-signs or OpenSSL-signs the certificate.
- Re-verifies the certificate before finishing the run.

## Trust boundaries

| Boundary | Trusted component | Verified claim | Main risk |
|---|---|---|---|
| Source tree | Lean/Lake project source | Final theorem lives in this exact source tree | Source mismatch, generated files, hidden imports |
| Toolchain | Lean 4, Lake, Mathlib commit | Compiler and kernel behave as released | Toolchain bug or compromised dependency |
| Compilation | Lake/Lean build logs and artifacts | Project elaborates and kernels load modules | Elaboration accepted unintended axioms |
| Axiom audit | Lean `#print axioms` output | Final constants use only allowed axioms | Parser bug, wrong constant, missed redefinition |
| Statement audit | Lean `#check`, expression dump, external comparator | Candidate proposition is the canonical proposition | Pretty-printer ambiguity, comparator bug |
| Export | Exporter and metadata | Export belongs to the compiled source tree | Exporter omission, stale artifacts |
| Independent kernels | External checker implementations | Exported proof is accepted by different trusted bases | Checker bug, shared implementation flaw |
| Reports/certificates | Canonical JSON + SHA-256/HMAC/OpenSSL | Report was not altered after certification | Key compromise, canonicalization mismatch |

The strongest practical assurance comes from combining all boundaries: independent source manifests, independent compilation, Lean's own axiom report, at least two distinct external checkers, and cross-machine report comparison.

## Scalability model

- Lake controls intra-project parallelism.
- RHVerify keeps orchestration state in small JSON files and streams command logs to disk.
- Module lists can be supplied explicitly for projects where file-path-to-module-name inference is insufficient.
- File-based shard manifests support module distribution without introducing a network service into the trusted base.
- Reports avoid embedding full logs; they point to artifact paths and retain tails for diagnostics.
- Hashing is streaming and content-based, so multi-gigabyte source trees do not need to fit in memory.

## Failure policy

Required failures always fail the run. Optional checker failures are reported as skipped rather than passed. Unknown statement comparators are skipped with warnings but do not count toward the two-comparator requirement. A certificate failure fails Layer 5 even if mathematical layers passed.

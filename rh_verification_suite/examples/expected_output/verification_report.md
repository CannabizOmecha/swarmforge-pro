# Lean Formalization Verification Report

- Suite version: `0.1.0`
- Run ID: `20261123-example-run`
- Machine ID: `machine-a`
- Project root: `/absolute/path/to/lean-project`
- Status: **PASSED**
- Config SHA-256: `<sha256-of-rh_proof.yaml>`
- Source manifest SHA-256: `<sha256-of-source-tree-manifest>`
- Artifact manifest SHA-256: `<sha256-of-final-artifact-manifest>`

## Layer Results

| Layer | Status | Duration | Errors | Warnings |
|---|---:|---:|---:|---:|
| layer0-preflight | PASS | 1.204s | 0 | 0 |
| layer5-source-manifest | PASS | 842.117s | 0 | 0 |
| layer5-distribution | PASS | 0.018s | 0 | 0 |
| layer1-compilation | PASS | 128496.330s | 0 | 0 |
| layer2-axioms | PASS | 6510.412s | 0 | 0 |
| layer3-statement-identity | PASS | 991.886s | 0 | 0 |
| layer4-export | PASS | 21044.002s | 0 | 0 |
| layer4-export-comparator | PASS | 18221.448s | 0 | 0 |
| layer4-independent-checkers | PASS | 40312.905s | 0 | 0 |
| layer5-artifact-manifest | PASS | 120.119s | 0 | 1 |
| layer5-certificate | PASS | 0.101s | 0 | 0 |

## Community-Style Certification Summary

The project compiled successfully. The configured final theorem statements were compared against the canonical statements by independent methods. Axiom inspection reported only `propext`, `Classical.choice`, and `Quot.sound`. The exported proof artifacts were accepted by Lean's official kernel and by the configured independent checker set. Reproducibility manifests and a hash-chained verification certificate were produced.

## Example key evidence

```json
{
  "final_theorems": [
    "Mathlib.NumberTheory.RiemannHypothesis.riemann_hypothesis",
    "Mathlib.NumberTheory.RiemannHypothesis.generalized_riemann_hypothesis"
  ],
  "axioms": {
    "Mathlib.NumberTheory.RiemannHypothesis.riemann_hypothesis": {
      "axioms": ["Classical.choice", "Quot.sound", "propext"],
      "unexpected_axioms": []
    }
  },
  "statement_comparators": ["external", "lean-expr-dump", "token-normalized"],
  "accepted_checkers": [
    "lean-official-kernel",
    "nanoda-independent",
    "con-leche-independent"
  ],
  "certificate": {
    "type": "hmac-sha256 or openssl signature",
    "verified": true
  }
}
```

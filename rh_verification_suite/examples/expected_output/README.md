# Illustrative expected output

The files in this directory show the shape of a successful report for an RH-proof-scale project. They are not generated from an actual Riemann Hypothesis formalization and must not be cited as evidence.

A real successful run should contain:

- the configured project root and machine ID;
- non-null source and artifact manifest hashes;
- exact final theorem constants;
- Lean `#print axioms` output for each final theorem;
- statement fingerprints from at least two comparators;
- export metadata with a non-null export SHA-256;
- three or more checker results, including at least two non-Lean-kernel passes;
- a verified certificate entry in Layer 5.

Replace placeholder hashes with values emitted by `rhverify verify` before comparing independent runs.

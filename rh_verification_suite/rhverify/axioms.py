from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Set

from .config import SuiteConfig
from .lean import generate_theorem_script, parse_print_axioms, run_lean_script, scan_source_for_soundness_escapees
from .models import LayerResult, result_dict
from .runner import tail


SOUNDNESS_ESCAPEES = {"sorry", "admit", "unsafe", "implemented_by", "native_decide"}


def check_axioms(cfg: SuiteConfig, work_dir: Path) -> LayerResult:
    layer = LayerResult(name="layer2-axioms")
    script = generate_theorem_script(cfg, work_dir / "generated" / "RhVerifyAxioms.lean", "axioms")
    try:
        result = run_lean_script(cfg, script, work_dir, "print-axioms", cfg.build.timeout_seconds)
    except FileNotFoundError as exc:
        layer.errors.append(str(exc))
        layer.finish("failed")
        return layer
    layer.artifacts["axiom_script"] = str(script)
    layer.details["lean_run"] = result_dict(result)
    stdout = Path(result.stdout_path).read_text(encoding="utf-8", errors="replace")
    stderr = Path(result.stderr_path).read_text(encoding="utf-8", errors="replace")
    constants = [t.constant for t in cfg.final_theorems]
    parsed = parse_print_axioms(stdout + "\n" + stderr, constants)
    layer.details["parsed_axioms"] = parsed
    layer.details["allowed_axioms"] = sorted(cfg.allowed_axioms)
    if not result.ok:
        layer.errors.append(f"Lean axiom script failed with exit code {result.returncode}; stderr tail:\n{tail(Path(result.stderr_path))}")
    for constant in constants:
        if constant not in parsed:
            layer.errors.append(f"Lean did not report axioms for {constant}")
            continue
        axioms: Set[str] = set(parsed[constant]["axioms"])
        unexpected = sorted(axioms - set(cfg.allowed_axioms))
        if unexpected:
            layer.errors.append(f"{constant} depends on unexpected axioms: {unexpected}")
        parsed[constant]["unexpected_axioms"] = unexpected
        parsed[constant]["ok"] = not unexpected
    escapees = scan_source_for_soundness_escapees(cfg)
    layer.details["soundness_escapee_scan"] = escapees
    serious = [f for f in escapees["findings"] if f["pattern"] in SOUNDNESS_ESCAPEES]
    # `axiom` and `opaque` can be legitimate inside trusted infrastructure; require review but do not fail solely on syntax.
    review = [f for f in escapees["findings"] if f["pattern"] not in SOUNDNESS_ESCAPEES]
    if serious:
        layer.errors.append(f"source scan found serious soundness escapees: {len(serious)}")
    if review:
        layer.warnings.append(f"source scan found declarations requiring manual review: {len(review)}")
    layer.details["serious_escapee_count"] = len(serious)
    layer.details["manual_review_count"] = len(review)
    layer.finish("passed" if not layer.errors else "failed")
    return layer

from __future__ import annotations

import json
import re
import shlex
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .config import SuiteConfig, TheoremRef
from .hashes import canonical_json_hash
from .lean import generate_theorem_script, run_lean_script
from .models import LayerResult, result_dict
from .runner import run_command, tail

TOKEN_RE = re.compile(
    r"(?P<ident>«[^»]+»|[A-Za-z_][A-Za-z0-9_']*|[\u0370-\u03ff\u2100-\u214f\u2200-\u22ff\u2115\u211d\u2102])"
    r"|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<string>\"(?:\\.|[^\"])*\")"
    r"|(?P<symbol>[^\sA-Za-z0-9_]+)"
    r"|(?P<space>\s+)",
    re.UNICODE,
)

BINDER_INTRODUCERS = {"∀", "∃", "λ", "fun", "let", "∀ᵉ"}


def strip_comments(text: str) -> str:
    text = re.sub(r"/-.*?-/", " ", text, flags=re.DOTALL)
    text = re.sub(r"--.*", " ", text)
    return text


def strip_proof_and_prefix(text: str) -> str:
    text = strip_comments(text).strip()
    # Statements may be pasted as full declarations; identity checks must compare only the proposition.
    if ":=" in text:
        text = text.split(":=", 1)[0].rstrip()
    text = re.sub(r"^(theorem|lemma|example|def|axiom)\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^[^\s:]+\s*:\s*", "", text, count=1) if re.match(r"^[^\s:]+\s*:", text) else text
    return text.strip()


def tokenize_statement(text: str, alpha_normalize: bool = True) -> List[str]:
    text = strip_proof_and_prefix(text)
    text = unicodedata.normalize("NFKC", text)
    tokens: List[str] = []
    for match in TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind == "space":
            continue
        token = match.group(0)
        if kind == "string":
            tokens.append(json.dumps(token, ensure_ascii=False, sort_keys=True))
        else:
            tokens.append(token)
    if not alpha_normalize:
        return tokens

    # Conservative alpha-normalization for common explicit binder syntax `(x : T)` and `∀ x : T`.
    # It intentionally avoids rewriting arbitrary constants; unknown Lean surface syntax remains token-identical.
    rewritten: List[str] = []
    binder_map: Dict[str, str] = {}
    shadow_stack: List[Tuple[str, str]] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        next_tok = tokens[i + 1] if i + 1 < len(tokens) else ""
        is_binder = False
        if next_tok == ":" and (tok.isidentifier() or tok.startswith("«")):
            if i == 0 or tokens[i - 1] in {"(", "∀", "∃", "λ", "fun", "let", ","}:
                is_binder = True
        if is_binder:
            replacement = f"__binder_{len(binder_map)}"
            shadow_stack.append((tok, replacement))
            binder_map[tok] = replacement
            rewritten.append(replacement)
        else:
            rewritten.append(binder_map.get(tok, tok))
        i += 1
    return rewritten


def statement_fingerprint(text: str, alpha_normalize: bool = True) -> str:
    return canonical_json_hash({"tokens": tokenize_statement(text, alpha_normalize=alpha_normalize)})


def parse_check_output(stdout: str, constant: str) -> Optional[str]:
    lines = stdout.splitlines()
    prefix = re.compile(r"^" + re.escape(constant) + r"\s*:\s*(.*)$")
    statement: List[str] = []
    active = False
    next_decl = re.compile(r"^[A-Za-z0-9_«».'\[\]]+\s*:\s*")
    for line in lines:
        match = prefix.match(line.strip())
        if match:
            if active and statement:
                break
            active = True
            statement.append(match.group(1).strip())
            continue
        if active:
            if line.strip() == "" and statement:
                break
            if next_decl.match(line.strip()) and statement:
                break
            statement.append(line.strip())
    if not statement:
        return None
    return " ".join(x for x in statement if x).strip()


def load_expected_statement(cfg: SuiteConfig, theorem: TheoremRef) -> Tuple[Optional[str], List[str]]:
    errors: List[str] = []
    if theorem.expected_statement is not None:
        return theorem.expected_statement, errors
    if theorem.expected_statement_file:
        path = Path(theorem.expected_statement_file)
        if not path.exists():
            errors.append(f"expected statement file not found for {theorem.constant}: {path}")
            return None, errors
        return path.read_text(encoding="utf-8"), errors
    if cfg.statement.expected_statement is not None:
        return cfg.statement.expected_statement, errors
    if cfg.statement.expected_statement_file:
        path = Path(cfg.statement.expected_statement_file)
        if not path.exists():
            errors.append(f"configured expected statement file not found: {path}")
            return None, errors
        return path.read_text(encoding="utf-8"), errors
    errors.append(f"no expected statement configured for {theorem.constant}")
    return None, errors


def generate_expr_dump_script(cfg: SuiteConfig, out_path: Path) -> Path:
    lines = [
        "-- Generated by rhverify. Do not edit.",
        "import Lean",
    ]
    seen: set[str] = set()
    for theorem in cfg.final_theorems:
        if theorem.module not in seen:
            lines.append(f"import {theorem.module}")
            seen.add(theorem.module)
    lines.extend(
        [
            "open Lean Meta",
            "#eval show MetaM Unit from do",
        ]
    )
    for theorem in cfg.final_theorems:
        lines.append(f"  let info ← getConstInfo `{theorem.constant}")
        lines.append("  let fmt ← ppExpr info.type")
        lines.append("  IO.println fmt.pretty")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path


def _parse_expr_dump_output(stdout: str, constants: List[str]) -> Dict[str, str]:
    statements: Dict[str, str] = {}
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    for constant, line in zip(constants, lines):
        statements[constant] = line
    return statements


def _format_command(template: List[str], values: Dict[str, str]) -> List[str]:
    rendered: List[str] = []
    for item in template:
        try:
            rendered.append(item.format(**values))
        except KeyError as exc:
            raise ValueError(f"unknown checker placeholder {exc} in command item: {item}") from exc
    return rendered


def check_statement_identity(cfg: SuiteConfig, work_dir: Path) -> LayerResult:
    layer = LayerResult(name="layer3-statement-identity")
    comparators = list(dict.fromkeys(cfg.statement.comparators))
    if len(comparators) < 2:
        layer.errors.append("at least two statement comparators are required")
        layer.finish("failed")
        return layer

    check_script = generate_theorem_script(cfg, work_dir / "generated" / "RhVerifyCheck.lean", "check")
    try:
        check_result = run_lean_script(cfg, check_script, work_dir, "statement-check", cfg.build.timeout_seconds)
    except FileNotFoundError as exc:
        layer.errors.append(str(exc))
        layer.finish("failed")
        return layer
    layer.artifacts["check_script"] = str(check_script)
    layer.details["lean_check_run"] = result_dict(check_result)
    check_stdout = Path(check_result.stdout_path).read_text(encoding="utf-8", errors="replace")
    check_stderr = Path(check_result.stderr_path).read_text(encoding="utf-8", errors="replace")
    if not check_result.ok:
        layer.errors.append(f"Lean #check script failed; stderr tail:\n{tail(Path(check_result.stderr_path))}")
    candidates: Dict[str, str] = {}
    for theorem in cfg.final_theorems:
        statement = parse_check_output(check_stdout + "\n" + check_stderr, theorem.constant)
        if statement is None:
            layer.errors.append(f"could not parse statement for {theorem.constant} from Lean output")
        else:
            candidates[theorem.constant] = statement
    candidate_file = work_dir / "statement" / "candidates.json"
    candidate_file.parent.mkdir(parents=True, exist_ok=True)
    candidate_file.write_text(json.dumps(candidates, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    layer.artifacts["candidate_statements"] = str(candidate_file)

    expected_map: Dict[str, str] = {}
    fingerprints: Dict[str, Dict[str, str]] = {}
    for theorem in cfg.final_theorems:
        expected, errors = load_expected_statement(cfg, theorem)
        layer.errors.extend(errors)
        if expected is None:
            continue
        expected_map[theorem.constant] = expected
        candidate = candidates.get(theorem.constant, "")
        fingerprints[theorem.constant] = {
            "candidate_fingerprint": statement_fingerprint(candidate, cfg.statement.alpha_normalize),
            "expected_fingerprint": statement_fingerprint(expected, cfg.statement.alpha_normalize),
        }
        if fingerprints[theorem.constant]["candidate_fingerprint"] != fingerprints[theorem.constant]["expected_fingerprint"]:
            layer.errors.append(f"token-normalized statement mismatch for {theorem.constant}")
    expected_file = work_dir / "statement" / "expected.json"
    expected_file.write_text(json.dumps(expected_map, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    layer.artifacts["expected_statements"] = str(expected_file)
    layer.details["fingerprints"] = fingerprints

    if "lean-expr-dump" in comparators:
        expr_script = generate_expr_dump_script(cfg, work_dir / "generated" / "RhVerifyExprDump.lean")
        try:
            expr_result = run_lean_script(cfg, expr_script, work_dir, "statement-expr-dump", cfg.build.timeout_seconds)
        except FileNotFoundError as exc:
            layer.errors.append(str(exc))
            expr_result = None
        layer.artifacts["expr_dump_script"] = str(expr_script)
        if expr_result is not None:
            layer.details["expr_dump_run"] = result_dict(expr_result)
            expr_stdout = Path(expr_result.stdout_path).read_text(encoding="utf-8", errors="replace")
            expr_stderr = Path(expr_result.stderr_path).read_text(encoding="utf-8", errors="replace")
            if not expr_result.ok:
                layer.errors.append(f"Lean expression dump failed; stderr tail:\n{tail(Path(expr_result.stderr_path))}")
            dumped = _parse_expr_dump_output(expr_stdout + "\n" + expr_stderr, [t.constant for t in cfg.final_theorems])
            dump_file = work_dir / "statement" / "expr_dump.txt"
            dump_file.write_text("\n".join(dumped.get(t.constant, "") for t in cfg.final_theorems) + "\n", encoding="utf-8")
            layer.artifacts["expr_dump"] = str(dump_file)
            for theorem in cfg.final_theorems:
                expected = expected_map.get(theorem.constant)
                dumped_statement = dumped.get(theorem.constant)
                if expected is None or dumped_statement is None:
                    layer.errors.append(f"missing expression dump for {theorem.constant}")
                    continue
                if statement_fingerprint(dumped_statement, cfg.statement.alpha_normalize) != statement_fingerprint(expected, cfg.statement.alpha_normalize):
                    layer.errors.append(f"Lean expression-dump statement mismatch for {theorem.constant}")

    if "external" in comparators:
        if not cfg.statement.external_command:
            layer.errors.append("external statement comparator requested but statement.external_command is empty")
        else:
            candidate_txt = work_dir / "statement" / "candidate.txt"
            expected_txt = work_dir / "statement" / "expected.txt"
            candidate_txt.write_text("\n\n".join(candidates.values()) + "\n", encoding="utf-8")
            expected_txt.write_text("\n\n".join(expected_map.values()) + "\n", encoding="utf-8")
            try:
                args = _format_command(
                    cfg.statement.external_command,
                    {
                        "candidate_file": str(candidate_txt),
                        "expected_file": str(expected_txt),
                        "candidate_json": str(candidate_file),
                        "expected_json": str(expected_file),
                        "project_root": cfg.project_root,
                    },
                )
            except ValueError as exc:
                layer.errors.append(str(exc))
                args = []
            if args:
                result = run_command(args, cwd=Path(cfg.project_root), timeout_seconds=cfg.build.timeout_seconds, stdout_path=work_dir / "logs" / "statement-external.stdout.log", stderr_path=work_dir / "logs" / "statement-external.stderr.log")
                layer.details["external_statement_comparator"] = result_dict(result)
                if not result.ok:
                    layer.errors.append(f"external statement comparator failed with exit code {result.returncode}; stderr tail:\n{tail(Path(result.stderr_path))}")

    requested = set(comparators)
    supported = {"token-normalized", "lean-expr-dump", "external"}
    unknown = requested - supported
    if unknown:
        layer.warnings.append(f"unknown statement comparators skipped: {sorted(unknown)}")
    layer.details["comparators"] = sorted(requested & supported)
    layer.finish("passed" if not layer.errors else "failed")
    return layer

from __future__ import annotations

import html
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from .hashes import canonical_json_hash
from .models import VerificationReport
from .runner import run_command


STATUS_MARK = {"passed": "PASS", "failed": "FAIL", "skipped": "SKIP", "pending": "PENDING"}


def write_json_report(report: VerificationReport, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "verification_report.json"
    path.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def _fmt_duration(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.3f}s"
    except Exception:
        return str(value)


def _artifact_lines(artifacts: Dict[str, str]) -> List[str]:
    if not artifacts:
        return ["_No artifacts recorded._"]
    return [f"- `{key}`: `{value}`" for key, value in sorted(artifacts.items())]


def markdown_summary(report: VerificationReport) -> str:
    data = report.to_dict()
    lines: List[str] = []
    lines.append("# Lean Formalization Verification Report")
    lines.append("")
    lines.append(f"- Suite version: `{report.suite_version}`")
    lines.append(f"- Run ID: `{report.run_id}`")
    lines.append(f"- Machine ID: `{report.machine_id}`")
    lines.append(f"- Project root: `{report.project_root}`")
    lines.append(f"- Status: **{report.status.upper()}**")
    lines.append(f"- Started: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(report.started_at))}")
    if report.ended_at:
        lines.append(f"- Ended: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(report.ended_at))}")
    lines.append(f"- Duration: {_fmt_duration(report.duration_seconds)}")
    lines.append(f"- Config SHA-256: `{report.config_sha256}`")
    lines.append(f"- Source manifest SHA-256: `{report.source_manifest_sha256}`")
    lines.append(f"- Artifact manifest SHA-256: `{report.artifact_manifest_sha256}`")
    lines.append("")
    lines.append("## Layer Results")
    lines.append("")
    lines.append("| Layer | Status | Duration | Errors | Warnings |")
    lines.append("|---|---:|---:|---:|---:|")
    for layer in data["layers"]:
        lines.append(
            f"| {layer['name']} | {STATUS_MARK.get(layer['status'], layer['status'])} | "
            f"{_fmt_duration(layer['duration_seconds'])} | {len(layer['errors'])} | {len(layer['warnings'])} |"
        )
    lines.append("")
    lines.append("## Community-Style Certification Summary")
    lines.append("")
    if report.status == "passed":
        lines.append(
            "The project compiled successfully. The configured final theorem statements were compared against the canonical statements by independent methods. Axiom inspection reported only the allowed standard Lean axioms. The exported proof artifacts were accepted by the configured Lean kernel and independent checker set. Reproducibility manifests and a hash-chained verification certificate were produced."
        )
    else:
        lines.append(
            "The verification run did not pass all layers. See the failed layer details below before treating the formalization as independently verified."
        )
    lines.append("")
    lines.append("## Detailed Layer Output")
    for layer in data["layers"]:
        lines.append("")
        lines.append(f"### {layer['name']} — {STATUS_MARK.get(layer['status'], layer['status'])}")
        lines.append("")
        if layer["errors"]:
            lines.append("Errors:")
            for error in layer["errors"]:
                lines.append(f"- {error}")
            lines.append("")
        if layer["warnings"]:
            lines.append("Warnings:")
            for warning in layer["warnings"]:
                lines.append(f"- {warning}")
            lines.append("")
        lines.append("Artifacts:")
        lines.extend(_artifact_lines(layer.get("artifacts", {})))
        interesting = {
            key: value
            for key, value in layer.get("details", {}).items()
            if key in {"source_stats", "artifact_stats", "parsed_axioms", "fingerprints", "export_sha256", "accepted_checker_names"}
        }
        if interesting:
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(interesting, indent=2, sort_keys=True))
            lines.append("```")
    return "\n".join(lines) + "\n"


def write_markdown_report(report: VerificationReport, out_dir: Path) -> Path:
    path = out_dir / "verification_report.md"
    path.write_text(markdown_summary(report), encoding="utf-8")
    return path


def _render_table(data: Dict[str, Any]) -> str:
    rows = []
    for layer in data["layers"]:
        rows.append(
            "<tr>"
            f"<td>{html.escape(layer['name'])}</td>"
            f"<td class='status-{html.escape(layer['status'])}'>{html.escape(STATUS_MARK.get(layer['status'], layer['status']))}</td>"
            f"<td>{html.escape(_fmt_duration(layer['duration_seconds']))}</td>"
            f"<td>{len(layer['errors'])}</td>"
            f"<td>{len(layer['warnings'])}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def write_html_report(report: VerificationReport, out_dir: Path) -> Path:
    data = report.to_dict()
    # Escape "</" so Lean output containing "</script>" cannot break out of the script tag.
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    path = out_dir / "verification_report.html"
    path.write_text(
        f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="30">
<title>Lean Verification Report {html.escape(report.run_id)}</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; background: #f8fafc; color: #111827; }}
main {{ max-width: 1100px; margin: auto; background: white; border: 1px solid #e5e7eb; border-radius: 12px; padding: 2rem; }}
table {{ border-collapse: collapse; width: 100%; }} td, th {{ border-bottom: 1px solid #e5e7eb; padding: .6rem; text-align: left; }}
.status-passed {{ color: #047857; font-weight: 700; }} .status-failed {{ color: #b91c1c; font-weight: 700; }} .status-skipped {{ color: #92400e; font-weight: 700; }}
code, pre {{ background: #f3f4f6; border-radius: 6px; padding: .15rem .3rem; }} pre {{ padding: 1rem; overflow: auto; }}
</style>
</head>
<body><main>
<h1>Lean Formalization Verification</h1>
<p><strong>Status:</strong> {html.escape(report.status.upper())} &nbsp; <strong>Run:</strong> {html.escape(report.run_id)} &nbsp; <strong>Machine:</strong> {html.escape(report.machine_id)}</p>
<table><thead><tr><th>Layer</th><th>Status</th><th>Duration</th><th>Errors</th><th>Warnings</th></tr></thead><tbody>
{_render_table(data)}
</tbody></table>
<h2>Canonical report hash</h2><p><code>{canonical_json_hash(data)}</code></p>
<h2>Raw JSON</h2><pre id="report"></pre>
<script>document.getElementById('report').textContent = JSON.stringify({payload}, null, 2);</script>
</main></body></html>""",
        encoding="utf-8",
    )
    return path


def write_pdf_report(report: VerificationReport, out_dir: Path) -> Tuple[Optional[Path], Optional[str]]:
    if shutil.which("pandoc") is None:
        return None, "pandoc is not installed; PDF report skipped"
    md_path = out_dir / "verification_report.md"
    pdf_path = out_dir / "verification_report.pdf"
    result = run_command(["pandoc", str(md_path), "-o", str(pdf_path)], cwd=out_dir, timeout_seconds=300)
    if not result.ok:
        return None, f"pandoc failed with exit code {result.returncode}"
    return pdf_path, None


def write_reports(report: VerificationReport, out_dir: Path, formats: Iterable[str], write_pdf: bool = False) -> Dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    outputs: Dict[str, str] = {}
    fmt = {f.lower() for f in formats}
    if "json" in fmt:
        outputs["json"] = str(write_json_report(report, out_dir))
    if "markdown" in fmt or "md" in fmt:
        outputs["markdown"] = str(write_markdown_report(report, out_dir))
    if "html" in fmt:
        outputs["html"] = str(write_html_report(report, out_dir))
    if write_pdf:
        pdf, warning = write_pdf_report(report, out_dir)
        if pdf:
            outputs["pdf"] = str(pdf)
        if warning:
            outputs["pdf_warning"] = warning
    return outputs

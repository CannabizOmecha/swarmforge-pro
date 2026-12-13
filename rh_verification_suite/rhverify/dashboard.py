from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Dict

from .models import VerificationReport


def write_progress_dashboard(report: VerificationReport, out_dir: Path) -> Dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    data = report.to_dict()
    total = len(data["layers"])
    done = sum(1 for layer in data["layers"] if layer["status"] != "pending")
    passed = sum(1 for layer in data["layers"] if layer["status"] == "passed")
    failed = sum(1 for layer in data["layers"] if layer["status"] == "failed")
    percent = int((done / total) * 100) if total else 0
    json_path = out_dir / "dashboard.json"
    html_path = out_dir / "dashboard.html"
    json_path.write_text(json.dumps({"percent": percent, "passed": passed, "failed": failed, "total": total, "report": data}, indent=2) + "\n", encoding="utf-8")
    rows = []
    for layer in data["layers"]:
        rows.append(
            f"<tr><td>{html.escape(layer['name'])}</td><td>{html.escape(layer['status'])}</td><td>{len(layer['errors'])}</td><td>{len(layer['warnings'])}</td></tr>"
        )
    html_path.write_text(
        f"""<!doctype html><html><head><meta charset='utf-8'><meta http-equiv='refresh' content='15'><title>RHVerify Dashboard</title>
<style>body{{font-family:system-ui;margin:2rem}}.bar{{height:1.2rem;background:#e5e7eb;border-radius:999px;overflow:hidden}}.fill{{height:100%;width:{percent}%;background:#059669}}</style></head>
<body><h1>RHVerify Progress</h1><p>Run <code>{html.escape(report.run_id)}</code> — {html.escape(report.status)}</p><div class='bar'><div class='fill'></div></div><p>{percent}% complete ({done}/{total} layers)</p>
<table border='1' cellspacing='0' cellpadding='6'><tr><th>Layer</th><th>Status</th><th>Errors</th><th>Warnings</th></tr>{''.join(rows)}</table>
</body></html>""",
        encoding="utf-8",
    )
    return {"json": str(json_path), "html": str(html_path)}

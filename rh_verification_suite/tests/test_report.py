import tempfile
import unittest
from pathlib import Path

from rhverify.models import LayerResult, VerificationReport
from rhverify.report import markdown_summary, write_reports


class ReportTests(unittest.TestCase):
    def test_markdown_and_outputs(self):
        report = VerificationReport(run_id="run", machine_id="machine", project_root="/tmp/project")
        layer = LayerResult(name="layer1")
        layer.finish("passed")
        report.add_layer(layer)
        report.finish()
        text = markdown_summary(report)
        self.assertIn("layer1", text)
        self.assertIn("PASS", text)
        with tempfile.TemporaryDirectory() as tmp:
            outputs = write_reports(report, Path(tmp), ["json", "markdown", "html"])
            self.assertTrue(Path(outputs["json"]).exists())
            self.assertTrue(Path(outputs["markdown"]).exists())
            self.assertTrue(Path(outputs["html"]).exists())

    def test_html_report_escapes_script_close(self):
        report = VerificationReport(run_id="run", machine_id="machine", project_root="/tmp/project")
        layer = LayerResult(name="layer1")
        layer.errors.append("lean said </script><script>alert(1)</script>")
        layer.finish("failed")
        report.add_layer(layer)
        report.finish()
        with tempfile.TemporaryDirectory() as tmp:
            html_text = Path(write_reports(report, Path(tmp), ["html"])["html"]).read_text(encoding="utf-8")
            self.assertEqual(html_text.count("</script>"), 1)


if __name__ == "__main__":
    unittest.main()

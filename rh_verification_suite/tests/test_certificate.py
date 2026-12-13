import json
import tempfile
import unittest
from pathlib import Path

from rhverify.certificate import build_certificate, verify_certificate


class CertificateTests(unittest.TestCase):
    def test_hmac_certificate_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.json"
            report.write_text(json.dumps({"status": "passed", "layers": []}, sort_keys=True) + "\n", encoding="utf-8")
            cert_path = root / "certificate.json"
            build_certificate(report, cert_path, run_id="run", machine_id="machine", secret="s3cret")
            result = verify_certificate(report, cert_path, secret="s3cret")
            self.assertTrue(result["ok"])
            report.write_text(json.dumps({"status": "failed", "layers": []}, sort_keys=True) + "\n", encoding="utf-8")
            result = verify_certificate(report, cert_path, secret="s3cret")
            self.assertFalse(result["ok"])

    def test_empty_chain_fails_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "report.json"
            report.write_text(json.dumps({"status": "passed"}) + "\n", encoding="utf-8")
            cert_path = root / "certificate.json"
            build_certificate(report, cert_path, run_id="run", machine_id="m", secret="s3cret")
            cert = json.loads(cert_path.read_text(encoding="utf-8"))
            cert["chain"] = []
            cert_path.write_text(json.dumps(cert), encoding="utf-8")
            self.assertFalse(verify_certificate(report, cert_path, secret="s3cret")["ok"])


if __name__ == "__main__":
    unittest.main()

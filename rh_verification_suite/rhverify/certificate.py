from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .hashes import build_hash_chain, canonical_json, canonical_json_hash, sha256_file, verify_hash_chain
from .runner import run_command


CERT_SCHEMA_VERSION = 1


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _write_temp_payload(payload: Dict[str, Any], directory: Path) -> Path:
    path = directory / "certificate_payload.canonical.json"
    path.write_text(canonical_json(payload) + "\n", encoding="utf-8")
    return path


def build_certificate(
    report_path: Path,
    out_path: Path,
    run_id: str,
    machine_id: str,
    secret: Optional[str] = None,
    private_key_path: Optional[Path] = None,
    openssl_exe: str = "openssl",
) -> Dict[str, Any]:
    report_data = json.loads(Path(report_path).read_text(encoding="utf-8"))
    report_hash = canonical_json_hash(report_data)
    events = [
        {"event": "certificate_created", "run_id": run_id, "machine_id": machine_id},
        {"event": "report_hashed", "report_path": str(report_path), "report_sha256": report_hash},
        {"event": "verification_status", "status": report_data.get("status")},
    ]
    chain = build_hash_chain(events)
    payload = {
        "schema_version": CERT_SCHEMA_VERSION,
        "certificate_type": "rhverify-hash-chain",
        "run_id": run_id,
        "machine_id": machine_id,
        "created_at": __import__("time").time(),
        "report_path": str(report_path),
        "report_sha256": report_hash,
        "chain": chain,
    }
    signature: Dict[str, Any] = {"type": "hash-chain-only"}
    digest = chain[-1]["hash"].encode("ascii")
    if secret is not None:
        signature = {
            "type": "hmac-sha256",
            "key_fingerprint_sha256": hashlib.sha256(secret.encode("utf-8")).hexdigest(),
            "mac": hmac.new(secret.encode("utf-8"), digest, hashlib.sha256).hexdigest(),
        }
    elif private_key_path is not None:
        if shutil.which(openssl_exe) is None:
            raise FileNotFoundError(f"openssl executable not found: {openssl_exe}")
        with tempfile.TemporaryDirectory(prefix="rhverify-cert-") as tmp:
            payload_path = _write_temp_payload(payload, Path(tmp))
            sig_path = Path(tmp) / "signature.bin"
            result = run_command(
                [openssl_exe, "dgst", "-sha256", "-sign", str(private_key_path), "-out", str(sig_path), str(payload_path)],
                cwd=Path(tmp),
                timeout_seconds=120,
            )
            if not result.ok:
                raise RuntimeError(f"openssl signing failed with exit code {result.returncode}")
            signature = {
                "type": "openssl-ed25519-or-rsa",
                "algorithm": "sha256",
                "public_key_verification": "openssl dgst -sha256 -verify <public-key> -signature <sig> <canonical-payload>",
                "signature_base64": _b64(sig_path.read_bytes()),
            }
    payload["signature"] = signature
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload


def verify_certificate(
    report_path: Path,
    certificate_path: Path,
    secret: Optional[str] = None,
    public_key_path: Optional[Path] = None,
    openssl_exe: str = "openssl",
) -> Dict[str, Any]:
    cert = json.loads(Path(certificate_path).read_text(encoding="utf-8"))
    report_data = json.loads(Path(report_path).read_text(encoding="utf-8"))
    checks = {
        "schema_version": cert.get("schema_version") == CERT_SCHEMA_VERSION,
        "report_hash": cert.get("report_sha256") == canonical_json_hash(report_data),
        "hash_chain": verify_hash_chain(cert.get("chain", [])),
    }
    signature = cert.get("signature", {})
    chain_hash = (cert.get("chain") or [{}])[-1].get("hash", "").encode("ascii")
    if signature.get("type") == "hmac-sha256":
        checks["signature_hmac"] = hmac.compare_digest(
            signature.get("mac", ""),
            hmac.new(secret.encode("utf-8"), chain_hash, hashlib.sha256).hexdigest() if secret is not None else "",
        )
        checks["signature_key_fingerprint"] = signature.get("key_fingerprint_sha256") == (
            hashlib.sha256(secret.encode("utf-8")).hexdigest() if secret is not None else None
        )
    elif signature.get("type") == "openssl-ed25519-or-rsa":
        if public_key_path is None:
            checks["signature_public_key"] = False
            checks["error"] = "public key required for asymmetric certificate verification"
        elif shutil.which(openssl_exe) is None:
            checks["signature_public_key"] = False
            checks["error"] = f"openssl executable not found: {openssl_exe}"
        else:
            unsigned = {k: v for k, v in cert.items() if k != "signature"}
            with tempfile.TemporaryDirectory(prefix="rhverify-cert-verify-") as tmp:
                payload_path = _write_temp_payload(unsigned, Path(tmp))
                sig_path = Path(tmp) / "signature.bin"
                sig_path.write_bytes(base64.b64decode(signature["signature_base64"]))
                result = run_command(
                    [openssl_exe, "dgst", "-sha256", "-verify", str(public_key_path), "-signature", str(sig_path), str(payload_path)],
                    cwd=Path(tmp),
                    timeout_seconds=120,
                )
                checks["signature_public_key"] = result.ok
    return {"ok": all(checks.values()), "checks": checks, "certificate_sha256": sha256_file(certificate_path)}

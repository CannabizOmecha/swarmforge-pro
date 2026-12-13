from __future__ import annotations

import fnmatch
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

HASH_NAME = "sha256"
GENESIS = "0" * 64


@dataclass(frozen=True)
class FileHash:
    path: str
    sha256: str
    size: int
    mode: int

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size, "mode": oct(self.mode)}


def sha256_file(path: Path | str, chunk_size: int = 1024 * 1024) -> str:
    path = Path(path)
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_json_hash(data: Any) -> str:
    return sha256_bytes(canonical_json(data).encode("utf-8"))


def _matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in patterns)


def iter_project_files(root: Path, include: List[str], exclude: List[str]) -> Iterator[Path]:
    root = root.resolve()
    seen: set[Path] = set()
    for pattern in include:
        for path in root.glob(pattern):
            if not path.is_file() or path.is_symlink():
                continue
            rel = path.relative_to(root).as_posix()
            if _matches(rel, exclude):
                continue
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            yield path


def tree_manifest(root: Path, include: List[str], exclude: List[str]) -> Dict[str, Any]:
    root = root.resolve()
    files: List[FileHash] = []
    for path in sorted(iter_project_files(root, include, exclude), key=lambda p: p.relative_to(root).as_posix()):
        rel = path.relative_to(root).as_posix()
        st = path.stat()
        files.append(FileHash(path=rel, sha256=sha256_file(path), size=st.st_size, mode=st.st_mode & 0o777))
    return {
        "hash_algorithm": HASH_NAME,
        "root": str(root),
        "include": list(include),
        "exclude": list(exclude),
        "files": [f.to_dict() for f in files],
        "file_count": len(files),
        "total_bytes": sum(f.size for f in files),
    }


def write_tree_manifest(root: Path, include: List[str], exclude: List[str], out_path: Path) -> Dict[str, Any]:
    manifest = tree_manifest(root, include, exclude)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(canonical_json(manifest) + "\n", encoding="utf-8")
    return manifest


def load_manifest(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def verify_tree_manifest(root: Path, manifest_path: Path) -> Dict[str, Any]:
    expected = load_manifest(manifest_path)
    include = [str(x) for x in expected.get("include", [])]
    exclude = [str(x) for x in expected.get("exclude", [])]
    actual = tree_manifest(root, include, exclude)
    expected_files = {f["path"]: f for f in expected.get("files", [])}
    actual_files = {f["path"]: f for f in actual.get("files", [])}
    missing = sorted(set(expected_files) - set(actual_files))
    extra = sorted(set(actual_files) - set(expected_files))
    changed = sorted(
        path
        for path in set(expected_files) & set(actual_files)
        if expected_files[path]["sha256"] != actual_files[path]["sha256"]
        or expected_files[path]["size"] != actual_files[path]["size"]
    )
    ok = not missing and not extra and not changed
    return {
        "ok": ok,
        "manifest_sha256": sha256_file(manifest_path),
        "actual_manifest_sha256": canonical_json_hash(actual),
        "missing": missing,
        "extra": extra,
        "changed": changed,
        "file_count": actual["file_count"],
        "total_bytes": actual["total_bytes"],
    }


def chain_hash(previous_hash: str, event: Dict[str, Any]) -> str:
    material = canonical_json({"previous_hash": previous_hash, "event": event})
    return sha256_bytes(material.encode("utf-8"))


def build_hash_chain(events: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    chain: List[Dict[str, Any]] = []
    previous = GENESIS
    for idx, event in enumerate(events):
        digest = chain_hash(previous, event)
        chain.append({"index": idx, "previous_hash": previous, "event": event, "hash": digest})
        previous = digest
    return chain


def verify_hash_chain(chain: List[Dict[str, Any]]) -> bool:
    previous = GENESIS
    for idx, item in enumerate(chain):
        if item.get("index") != idx:
            return False
        if item.get("previous_hash") != previous:
            return False
        event = item.get("event")
        if not isinstance(event, dict):
            return False
        if chain_hash(previous, event) != item.get("hash"):
            return False
        previous = str(item["hash"])
    return True


def content_addressed_name(data: bytes, suffix: str = "") -> str:
    return sha256_bytes(data) + suffix


def env_fingerprint(environ: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = os.environ if environ is None else environ
    keys = [
        "PATH",
        "LEAN_TOOLCHAIN",
        "ELAN_HOME",
        "LAKE_HOME",
        "MATHLIB_CACHE_DIR",
        "RHVERIFY_MACHINE_ID",
    ]
    return {k: env.get(k, "") for k in keys if env.get(k, "")}

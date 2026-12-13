import json
import tempfile
import unittest
from pathlib import Path

from rhverify.hashes import (
    build_hash_chain,
    canonical_json_hash,
    sha256_file,
    verify_hash_chain,
    verify_tree_manifest,
    write_tree_manifest,
)


class HashTests(unittest.TestCase):
    def test_tree_manifest_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "a" / "x.lean").write_text("theorem x : True := trivial\n", encoding="utf-8")
            (root / "lakefile.lean").write_text("-- lake\n", encoding="utf-8")
            out = root.parent / "manifest.json"
            manifest = write_tree_manifest(root, ["**/*.lean", "lakefile.lean"], [], out)
            self.assertEqual(manifest["file_count"], 2)
            verification = verify_tree_manifest(root, out)
            self.assertTrue(verification["ok"])
            (root / "a" / "x.lean").write_text("theorem x : False := by\n", encoding="utf-8")
            verification = verify_tree_manifest(root, out)
            self.assertFalse(verification["ok"])
            self.assertEqual(verification["changed"], ["a/x.lean"])

    def test_hash_chain(self):
        chain = build_hash_chain([{"a": 1}, {"b": 2}])
        self.assertTrue(verify_hash_chain(chain))
        chain[1]["event"] = {"b": 3}
        self.assertFalse(verify_hash_chain(chain))

    def test_canonical_json_hash(self):
        self.assertEqual(canonical_json_hash({"b": [1, 2], "a": "x"}), canonical_json_hash({"a": "x", "b": [1, 2]}))
        self.assertEqual(len(sha256_file(__file__)), 64)


if __name__ == "__main__":
    unittest.main()

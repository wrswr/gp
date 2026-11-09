import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts.research_c6_f4_verify_public_data import verify


class VerifyPublicDataTests(unittest.TestCase):
    def test_verifies_manifest_sizes_hashes_and_tree_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "extracted"
            data = root / "cn_data" / "calendars"
            data.mkdir(parents=True)
            content = b"2024-01-02\n"
            (data / "day.txt").write_bytes(content)
            manifest = {
                "dataset": "test-fixture",
                "file_count": 1,
                "uncompressed_bytes": len(content),
                "files": [{"path": "cn_data/calendars/day.txt", "size": len(content),
                           "sha256": hashlib.sha256(content).hexdigest()}],
            }
            manifest_path = base / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            result = verify(root, manifest_path)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["file_count"], 1)
            self.assertEqual(result["total_bytes"], len(content))
            self.assertEqual(len(result["tree_sha256"]), 64)

    def test_rejects_modified_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "extracted"
            data = root / "cn_data"
            data.mkdir(parents=True)
            (data / "x.bin").write_bytes(b"changed")
            manifest_path = base / "manifest.json"
            manifest_path.write_text(json.dumps({
                "file_count": 1, "uncompressed_bytes": 7,
                "files": [{"path": "cn_data/x.bin", "size": 7,
                           "sha256": hashlib.sha256(b"original").hexdigest()}],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "sha256_mismatch"):
                verify(root, manifest_path)

    def test_rejects_parent_traversal_manifest_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "extracted"
            root.mkdir()
            manifest_path = base / "manifest.json"
            manifest_path.write_text(json.dumps({
                "file_count": 1, "uncompressed_bytes": 0,
                "files": [{"path": "../outside", "size": 0, "sha256": "0" * 64}],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unsafe_manifest_path"):
                verify(root, manifest_path)


if __name__ == "__main__":
    unittest.main()

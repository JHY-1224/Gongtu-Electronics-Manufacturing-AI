import json
import tempfile
import unittest
from pathlib import Path

from scripts.verify_text_v13 import DATA, verify_public, sha


class TextIndexTests(unittest.TestCase):
    def test_public_snapshot(self):
        manifest, rows = verify_public()
        self.assertEqual(len(rows), 248)
        self.assertEqual(len([r for r in rows if r["split"] == "train"]), 224)
        self.assertFalse(manifest["training_allowed"])

    def test_reject_modified_and_duplicated_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            for name in ("manifest.json", "text-config.json", "review-index.tsv"):
                (target/name).write_bytes((DATA/name).read_bytes())
            index = target/"review-index.tsv"
            lines = index.read_bytes().splitlines(keepends=True)
            lines[1] = lines[2]
            index.write_bytes(b"".join(lines))
            with self.assertRaisesRegex(ValueError, "摘要"):
                verify_public(target)
            manifest = json.loads((target/"manifest.json").read_bytes())
            manifest["index_sha256"] = sha(index.read_bytes())
            (target/"manifest.json").write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "编号"):
                verify_public(target)

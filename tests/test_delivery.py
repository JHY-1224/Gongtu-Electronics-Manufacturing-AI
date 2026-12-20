import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from delivery import start
from scripts import build_customer


class CustomerTest(unittest.TestCase):
    def test_parts_reassemble_and_fail_closed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "model"
            source.write_bytes(b"test-only-data")
            name = "primary/adapter_model.safetensors"
            dest = root / "adapters" / name
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            (root / "scripts").mkdir()
            (root / "scripts/sealed_models.json").write_text(json.dumps({name: expected}))
            with patch.object(build_customer, "PART", 5):
                with self.assertRaises(ValueError):
                    build_customer.put_adapter(source, dest, "invalid", False)
                build_customer.put_adapter(source, dest, expected, False)
            weights = root / "weights"
            with patch.multiple(start, ROOT=root, WEIGHTS=weights):
                piece = dest.with_name(dest.name + ".part002")
                data = piece.read_bytes()
                piece.write_bytes(b"corrupt")
                with self.assertRaises(SystemExit):
                    start.materialize()
                self.assertFalse((weights / name).exists())
                piece.write_bytes(data)
                start.materialize()
                self.assertEqual((weights / name).read_bytes(), source.read_bytes())
                (weights / name).write_bytes(b"keep")
                with self.assertRaises(SystemExit):
                    start.materialize()
                self.assertEqual((weights / name).read_bytes(), b"keep")

    def test_files_and_versions(self):
        root = build_customer.ROOT
        for item in build_customer.sources():
            self.assertTrue((root / item).is_file(), str(item))
        manifest = root / "data/electronics-manufacturing/manifests/model_revisions.json"
        for repo, version in start.OFFICIAL.values():
            self.assertIn(f"{repo}/tree/{version}", manifest.read_text())

    def test_reject_empty_or_truncated_checkout(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.object(start, "ROOT", root):
                for data in ("", "0" * 64 + "  start.py\n"):
                    (root / "SHA256SUMS").write_text(data)
                    with self.assertRaises(SystemExit):
                        start.verify_files()

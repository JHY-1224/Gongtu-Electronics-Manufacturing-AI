import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from delivery import start
from scripts import build_customer


class CustomerTest(unittest.TestCase):
    def test_web_math_pins_and_manual(self):
        root = build_customer.ROOT
        manual = build_customer.customer_readme((root / "README.md").read_text())
        self.assertIn("python3.12 start.py check-web", manual)
        for name, version in (("numpy", "2.5.5"), ("scipy", "1.18.1")):
            self.assertIn(f"{name} {version}", manual.lower())
            for file in ("delivery/requirements/web.txt", "requirements.txt", "requirements.lock.txt"):
                lines = (root / file).read_text().lower().splitlines()
                self.assertEqual([line for line in lines if line.startswith(name + "==")],
                                 [f"{name}=={version}"], file)

    def test_only_private_manual_receives_clean_clone_url(self):
        source = (build_customer.ROOT / "README.md").read_text()
        url = "https://gitee.com/example/demo.git"
        manual = build_customer.customer_readme(source, url)
        self.assertIn("git clone " + url, manual)
        self.assertNotIn("CUSTOMER_REPO_URL", manual)
        self.assertNotIn(url, build_customer.public_readme(source))
        for unsafe in (url + "?param=test", url.replace("https://", "https://user@"),
                       url + "\ncommand", url.replace("example", ".."), url.replace("https:", "http:")):
            with self.assertRaises(ValueError):
                build_customer.customer_readme(source, unsafe)

    def test_readme_exports_are_scoped_and_reproducible(self):
        local = (build_customer.ROOT / "README.md").read_text(encoding="utf-8")
        public = build_customer.public_readme("PRIVATE-BEFORE\n" + local + "\nPRIVATE-AFTER")
        manual = build_customer.customer_readme(local)
        self.assertEqual(build_customer.public_readme(public), public)
        self.assertEqual(build_customer.customer_readme(public), manual)
        for forbidden in ("PRIVATE-BEFORE", "PRIVATE-AFTER", "gitee.com/", "reports/electronics-manufacturing/"):
            self.assertNotIn(forbidden, public)
            self.assertNotIn(forbidden, manual)
        self.assertIn("python3.12 start.py verify", manual)
        self.assertIn("python3.12 start.py serve", manual)
        self.assertNotIn("scripts.build_customer", manual)
        self.assertNotIn("scripts/build_customer.py", manual)
        self.assertNotIn("train_lora", manual)
        for repo, revision in start.OFFICIAL.values():
            self.assertIn(f"{repo}/tree/{revision}", manual)

    def test_readme_rejects_boundary_and_content_changes(self):
        text = (build_customer.ROOT / "README.md").read_text(encoding="utf-8")
        marker = "<!-- gongtu-public-end -->"
        for changed in (text + marker, text.replace(marker, ""), text.replace(marker, "private\n" + marker)):
            with self.assertRaises(ValueError):
                build_customer.public_readme(changed)
            with self.assertRaises(ValueError):
                build_customer.customer_readme(changed)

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

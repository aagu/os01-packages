#!/usr/bin/env python3
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import export  # noqa: E402


class PackageExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.packages = self.base / "packages"
        self.packages.mkdir()
        for name in ("sqlite3", "dte"):
            shutil.copytree(ROOT / "packages" / name, self.packages / name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _recipe(self, name: str) -> Path:
        return self.packages / name / "recipe.json"

    def _mutate_recipe(self, name: str, mutate) -> None:
        path = self._recipe(name)
        data = json.loads(path.read_text())
        mutate(data)
        path.write_text(json.dumps(data, indent=2) + "\n")

    def test_sqlite3_archive_digest_mismatch_rejected(self) -> None:
        source = self.packages / "sqlite3" / "source.json"
        data = json.loads(source.read_text())
        data["source"]["sha256"] = "0" * 64
        source.write_text(json.dumps(data, indent=2) + "\n")
        with self.assertRaisesRegex(export.ExportError, "archive digest mismatch"):
            export.export_package(self.packages / "sqlite3", self.base / "out.tar")

    def test_patch_order_rejected(self) -> None:
        self._mutate_recipe("dte", lambda d: d["patches"].reverse())
        with self.assertRaisesRegex(export.ExportError, "patch order"):
            export.export_package(self.packages / "dte", self.base / "out.tar")

    def test_path_traversal_rejected(self) -> None:
        self._mutate_recipe("dte", lambda d: d["sources"].append("../escape"))
        with self.assertRaisesRegex(export.ExportError, "escapes"):
            export.export_package(self.packages / "dte", self.base / "out.tar")

    def test_undeclared_file_rejected(self) -> None:
        (self.packages / "dte" / "extra.txt").write_text("not declared\n")
        with self.assertRaisesRegex(export.ExportError, "undeclared file"):
            export.export_package(self.packages / "dte", self.base / "out.tar")

    def test_repeated_export_is_deterministic_and_declared_only(self) -> None:
        for name in ("sqlite3", "dte"):
            out1 = self.base / f"{name}-1.tar"
            out2 = self.base / f"{name}-2.tar"
            digest1 = export.export_package(self.packages / name, out1)
            digest2 = export.export_package(self.packages / name, out2)
            self.assertEqual(digest1, digest2)
            self.assertEqual(out1.read_bytes(), out2.read_bytes())
            with tarfile.open(out1, "r:") as tar:
                members = tar.getmembers()
                names = [m.name for m in members]
                self.assertEqual(names, sorted(names))
                for member in members:
                    self.assertEqual(member.mtime, 0)
                    self.assertEqual(member.uid, 0)
                    self.assertEqual(member.gid, 0)
                    self.assertEqual(member.uname, "")
                    self.assertEqual(member.gname, "")
                self.assertIn("recipe.json", names)
                self.assertIn("build.mk", names)
                self.assertIn("source.json", names)
                if name == "dte":
                    self.assertIn("patches/0001-os01-stat-mtime.patch", names)
                    self.assertIn("patches/0002-os01-zero-len-rw.patch", names)
                    self.assertIn("config/dte-sources.mk", names)
                else:
                    self.assertIn("config/sqlite3-flags.mk", names)
                    self.assertIn("config/include/sqlite3_os01_compat.h", names)


    def test_noarch_domain_export_and_invalid_domain_rejected(self) -> None:
        ca_dir = self.packages / "ca-certificates"
        shutil.copytree(ROOT / "packages" / "ca-certificates", ca_dir)
        out_tar = self.base / "ca-certificates.tar"
        digest = export.export_package(ca_dir, out_tar)
        self.assertEqual(len(digest), 64)
        self._mutate_recipe(
            "ca-certificates",
            lambda d: d["outputs"][0].update({"domain": "bogus"}),
        )
        with self.assertRaisesRegex(export.ExportError, "invalid domain"):
            export.export_package(ca_dir, self.base / "ca-certificates-bad.tar")


if __name__ == "__main__":
    unittest.main(verbosity=2)

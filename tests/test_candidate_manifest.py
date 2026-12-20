#!/usr/bin/env python3
"""Candidate manifest generation tests for the trusted release job."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import candidate_manifest as cm  # noqa: E402
import export as export_mod  # noqa: E402


class CandidateManifestTests(unittest.TestCase):
    def _fixture(self, tmp: Path, commit: str = "a" * 40) -> tuple[Path, Path, Path]:
        packages = tmp / "packages" / "ext"
        packages.mkdir(parents=True)
        source = {
            "name": "ext",
            "os01_path": "thirdpart/ext",
            "source": {
                "kind": "archive",
                "url": "https://example.invalid/ext.tar",
                "sha256": "1" * 64,
            },
        }
        (packages / "source.json").write_text(
            json.dumps(source, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        (packages / "build.mk").write_text("ext:\n\t@true\n", encoding="utf-8")
        recipe = {
            "name": "ext",
            "version": "2.0.0",
            "revision": 3,
            "license": "MIT",
            "source_sha256": "1" * 64,
            "sources": ["source.json", "recipe.json", "build.mk"],
            "patches": [],
            "outputs": [
                {
                    "name": "ext",
                    "target": "ext.elf",
                    "files": [{"from": "ext.elf", "path": "/bin/ext", "mode": "0755"}],
                }
            ],
        }
        (packages / "recipe.json").write_text(
            json.dumps(recipe, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        sdk = tmp / "sdk.json"
        sdk.write_text(
            json.dumps(
                {
                    "format": 1,
                    "profile": "x86_64-clang",
                    "target": "x86_64-unknown-none",
                    "abi": "x86_64-sysv",
                    "toolchain": "clang",
                    "archive": "sdk.tar",
                    "archive_sha256": "b" * 64,
                    "linker_script": "usr/lib/user-pie.ld",
                    "files": [],
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        candidate_dir = tmp / "candidates" / "x86_64-clang" / "ext"
        candidate_dir.mkdir(parents=True)
        candidate = {
            "format": 1,
            "name": "ext",
            "version": "2.0.0",
            "revision": 3,
            "recipe_commit": commit,
            "recipe_digest": export_mod.export_digest(packages),
            "source": source["source"],
            "patches": [],
            "build_requires": [],
            "sdk": {
                "profile": "x86_64-clang",
                "target": "x86_64-unknown-none",
                "abi": "x86_64-sysv",
                "toolchain": "clang",
                "archive_sha256": "b" * 64,
            },
            "target": "x86_64-unknown-none",
            "abi": "x86_64-sysv",
            "arch": "x86_64",
            "toolchain": "clang",
            "outputs": {},
        }
        (candidate_dir / "candidate.json").write_text(
            json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return tmp / "packages", tmp / "candidates", sdk

    def test_manifest_binds_sdk_recipe_and_license(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            packages, candidates, sdk = self._fixture(tmp)
            manifest = cm.build_manifest(
                packages_root=packages,
                candidates_root=candidates,
                sdk_path=sdk,
                recipes_commit="a" * 40,
                licenses_path=tmp / "licenses.json",
            )
            self.assertEqual(manifest["format"], 1)
            self.assertEqual(manifest["sdk_sha256"], "b" * 64)
            self.assertEqual(manifest["profile"], "x86_64-clang")
            self.assertEqual(manifest["platform"], "x86_64-uefi")
            self.assertEqual(sorted(manifest["packages"]), ["ext"])
            entry = manifest["packages"]["ext"]
            self.assertEqual(entry["version"], "2.0.0")
            self.assertEqual(entry["revision"], 3)
            self.assertEqual(entry["license"], "MIT")
            self.assertEqual(entry["recipe_digest"], export_mod.export_digest(packages / "ext"))
            self.assertEqual(entry["source_digest"], cm.source_digest(packages / "ext"))
            # No candidate for another SDK digest.
            other_sdk = json.loads(sdk.read_text(encoding="utf-8"))
            other_sdk["archive_sha256"] = "c" * 64
            sdk2 = tmp / "sdk2.json"
            sdk2.write_text(json.dumps(other_sdk), encoding="utf-8")
            with self.assertRaisesRegex(cm.ManifestError, "no candidates"):
                cm.build_manifest(
                    packages_root=packages,
                    candidates_root=candidates,
                    sdk_path=sdk2,
                    recipes_commit="a" * 40,
                )
            # Stale candidate recipe digest is rejected.
            cand_path = candidates / "x86_64-clang" / "ext" / "candidate.json"
            cand = json.loads(cand_path.read_text(encoding="utf-8"))
            cand["recipe_digest"] = "0" * 64
            cand_path.write_text(json.dumps(cand), encoding="utf-8")
            with self.assertRaisesRegex(cm.ManifestError, "stale"):
                cm.build_manifest(
                    packages_root=packages,
                    candidates_root=candidates,
                    sdk_path=sdk,
                    recipes_commit="a" * 40,
                )

    def test_missing_license_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            packages, candidates, sdk = self._fixture(tmp)
            recipe_path = packages / "ext" / "recipe.json"
            recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
            recipe.pop("license")
            recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
            cand_path = candidates / "x86_64-clang" / "ext" / "candidate.json"
            cand = json.loads(cand_path.read_text(encoding="utf-8"))
            cand["recipe_digest"] = export_mod.export_digest(packages / "ext")
            cand_path.write_text(json.dumps(cand), encoding="utf-8")
            with self.assertRaisesRegex(cm.ManifestError, "license"):
                cm.build_manifest(
                    packages_root=packages,
                    candidates_root=candidates,
                    sdk_path=sdk,
                    recipes_commit="a" * 40,
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)

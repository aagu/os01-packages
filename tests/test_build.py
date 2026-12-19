#!/usr/bin/env python3
"""Failure-path tests for the independent package builder."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build.py"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_tar(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as raw:
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name in sorted(members):
                data = members[name]
                info = tarfile.TarInfo(name=name)
                info.size = len(data)
                info.mtime = 0
                info.mode = 0o644
                info.uid = 0
                info.gid = 0
                tar.addfile(info, io.BytesIO(data))


def fake_elf(machine: int) -> bytes:
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2  # 64-bit
    header[5] = 1  # little endian
    header[6] = 1
    header[16:18] = (1).to_bytes(2, "little")  # ET_REL
    header[18:20] = machine.to_bytes(2, "little")
    return bytes(header)


def make_sdk(root: Path, *, target: str, abi: str, machine: int) -> Path:
    sdk_dir = root / f"sdk-{machine}"
    members = {
        "usr/include/stdint.h": b"typedef int int32_t;\n",
        "usr/lib/crt0.o": fake_elf(machine),
        "usr/lib/libc.a": b"!<arch>\n",
        "usr/lib/libm.a": b"!<arch>\n",
        "usr/lib/user-pie.ld": b"ENTRY(_start)\n",
    }
    archive = sdk_dir / "sdk.tar"
    write_tar(archive, members)
    clang_version = subprocess.run(
        ["clang", "--version"], capture_output=True, text=True, check=True
    ).stdout.splitlines()[0]
    manifest = {
        "format": 1,
        "profile": "x86_64-clang" if target.startswith("x86_64") else "aarch64-clang",
        "target": target,
        "abi": abi,
        "toolchain": clang_version,
        "archive": "sdk.tar",
        "archive_sha256": sha(archive.read_bytes()),
        "linker_script": "usr/lib/user-pie.ld",
        "files": sorted(members),
    }
    sdk_json = sdk_dir / "sdk.json"
    sdk_json.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return sdk_json


def make_patch_failure_package(root: Path) -> tuple[Path, Path]:
    packages = root / "packages"
    pkg = packages / "dte"
    (pkg / "patches").mkdir(parents=True)
    sources = root / "sources"
    sources.mkdir(parents=True)
    source_archive = sources / "dte-src.tar"
    write_tar(source_archive, {"src/hello.c": b"int main(void) { return 0; }\n"})
    archive_sha = sha(source_archive.read_bytes())
    patch = b"--- a/missing.c\n+++ b/missing.c\n@@ -1 +1 @@\n-old\n+new\n"
    (pkg / "patches" / "0001-bad.patch").write_bytes(patch)
    (pkg / "build.mk").write_text("# test recipe\n")
    (pkg / "source.json").write_text(
        json.dumps(
            {
                "name": "dte",
                "os01_path": "thirdpart/dte",
                "source": {
                    "kind": "archive",
                    "url": "https://example.invalid/dte-src.tar",
                    "sha256": archive_sha,
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    (pkg / "recipe.json").write_text(
        json.dumps(
            {
                "name": "dte",
                "version": "1.0.0",
                "revision": 1,
                "source_sha256": archive_sha,
                "sources": ["source.json", "recipe.json", "build.mk", "patches/"],
                "patches": [
                    {"file": "patches/0001-bad.patch", "sha256": sha(patch)}
                ],
                "build_requires": ["host:clang", "target:libc-dev"],
                "outputs": [
                    {
                        "name": "dte",
                        "target": "dte.elf",
                        "files": [
                            {"from": "dte.elf", "path": "/bin/dte", "mode": "0755"}
                        ],
                    }
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    return packages, sources


class BuildFailureTests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(BUILD), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_builder_has_no_os01_checkout_reference(self) -> None:
        self.assertTrue(BUILD.is_file(), "build.py is missing")
        text = BUILD.read_text(encoding="utf-8")
        self.assertNotIn("/home/aagu/OS01", text)
        self.assertNotIn("../OS01", text)

    def test_missing_sdk_produces_no_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            out = tmp / "out" / "sqlite3"
            proc = self._run(
                "--sdk", str(tmp / "missing" / "sdk.json"),
                "--package", "sqlite3",
                "--output-dir", str(out),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("SDK", proc.stderr + proc.stdout)
            self.assertFalse((out / "candidate.json").exists())

    def test_wrong_architecture_sdk_produces_no_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Manifest claims x86_64 while crt0.o is an aarch64 ELF.
            sdk_json = make_sdk(tmp, target="x86_64-unknown-none", abi="x86_64-sysv", machine=183)
            out = tmp / "out" / "sqlite3"
            proc = self._run(
                "--sdk", str(sdk_json),
                "--package", "sqlite3",
                "--output-dir", str(out),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("architecture", (proc.stderr + proc.stdout).lower())
            self.assertFalse((out / "candidate.json").exists())

    def test_patch_failure_produces_no_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sdk_json = make_sdk(tmp, target="x86_64-unknown-none", abi="x86_64-sysv", machine=62)
            packages, sources = make_patch_failure_package(tmp)
            out = tmp / "out" / "dte"
            proc = self._run(
                "--sdk", str(sdk_json),
                "--package", "dte",
                "--packages-root", str(packages),
                "--sources-dir", str(sources),
                "--output-dir", str(out),
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("patch", (proc.stderr + proc.stdout).lower())
            self.assertFalse((out / "candidate.json").exists())
            self.assertFalse((out / "staging").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)

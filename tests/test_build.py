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
    def test_noarch_validate_output_data_rejects_elf_and_archive(self) -> None:
        sys.path.insert(0, str(ROOT))
        import build  # noqa: E402

        # Plain data and non-ELF binary assets are accepted in noarch outputs.
        build.validate_output_data(
            b"-----BEGIN CERTIFICATE-----\n",
            domain="noarch",
            target_machine=62,
            host_machine=62,
            what="output ca-certificates:/etc/ssl/certs/ca-certificates.crt",
        )
        build.validate_output_data(
            b"\x89PNG\r\n\x1a\nfake-png",
            domain="noarch",
            target_machine=62,
            host_machine=62,
            what="output assets:/usr/share/icon.png",
        )
        # ELF binaries and static archives are rejected in noarch outputs.
        with self.assertRaisesRegex(build.BuildError, "noarch output .* must not contain ELF"):
            build.validate_output_data(
                b"\x7fELF" + b"\x00" * 20,
                domain="noarch",
                target_machine=62,
                host_machine=62,
                what="output bad:/usr/bin/foo",
            )
        with self.assertRaisesRegex(build.BuildError, "noarch output .* must not contain ELF"):
            build.validate_output_data(
                b"!<arch>\nfake-archive",
                domain="noarch",
                target_machine=62,
                host_machine=62,
                what="output bad:/usr/lib/libfoo.a",
            )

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


PACKAGE_SOURCES = (
    "ag",
    "pcre2",
    "sqlite3",
    "curl",
    "dte",
    "mbedtls",
    "zstd",
    "lz4",
    "zlib",
    "tinycc",
    "doomgeneric",
    "dropbear",
    "busybox",
)


def fake_ar(*members: tuple[str, bytes]) -> bytes:
    payload = b"!<arch>\n"
    for name, data in members:
        payload += f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}".encode("ascii")
        payload += b"`\n" + data
        if len(data) & 1:
            payload += b"\n"
    return payload


class RecipeCoverageTests(unittest.TestCase):
    def test_all_package_sources_resolve_to_buildable_recipes(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        for name in PACKAGE_SOURCES:
            with self.subTest(package=name):
                package_dir, recipe, source = build_mod.load_recipe(ROOT / "packages", name)
                self.assertEqual(recipe["name"], name)
                self.assertTrue((package_dir / "build.mk").is_file())
                self.assertTrue(recipe["outputs"])
                self.assertIsInstance(source.get("source"), dict)

    def test_host_and_target_outputs_are_not_interchangeable(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        target_elf = fake_elf(183)
        host_elf = fake_elf(62)
        target_archive = fake_ar(("obj.o", target_elf))
        host_archive = fake_ar(("obj.o", host_elf))
        # Target objects accept only target ELF members; host objects only host ELF.
        build_mod.validate_output_data(
            target_elf, domain="target", target_machine=183, host_machine=62, what="tbl"
        )
        build_mod.validate_output_data(
            target_archive, domain="target", target_machine=183, host_machine=62, what="tlib"
        )
        build_mod.validate_output_data(
            host_elf, domain="host", target_machine=183, host_machine=62, what="hbl"
        )
        build_mod.validate_output_data(
            host_archive, domain="host", target_machine=183, host_machine=62, what="hlib"
        )
        with self.assertRaisesRegex(build_mod.BuildError, "wrong architecture output"):
            build_mod.validate_output_data(
                host_elf, domain="target", target_machine=183, host_machine=62, what="tbl"
            )
        with self.assertRaisesRegex(build_mod.BuildError, "wrong architecture"):
            build_mod.validate_output_data(
                host_archive, domain="target", target_machine=183, host_machine=62, what="tlib"
            )
        with self.assertRaisesRegex(build_mod.BuildError, "wrong architecture"):
            build_mod.validate_output_data(
                target_elf, domain="host", target_machine=183, host_machine=62, what="hbl"
            )
        with self.assertRaisesRegex(build_mod.BuildError, "wrong architecture"):
            build_mod.validate_output_data(
                target_archive, domain="host", target_machine=183, host_machine=62, what="hlib"
            )

    def test_tar_source_allows_directories_but_rejects_links(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            good = tmp / "good.tar"
            with tarfile.open(good, "w") as tar:
                directory = tarfile.TarInfo("pkg-1.0/lib")
                directory.type = tarfile.DIRTYPE
                directory.mode = 0o755
                tar.addfile(directory)
                data = b"int main(void) { return 0; }\n"
                member = tarfile.TarInfo("pkg-1.0/lib/a.c")
                member.size = len(data)
                member.mode = 0o644
                tar.addfile(member, io.BytesIO(data))
            dest = tmp / "extracted"
            build_mod._safe_extract_tar(good, dest)
            self.assertEqual((dest / "pkg-1.0/lib/a.c").read_bytes(), b"int main(void) { return 0; }\n")

            linked = tmp / "linked.tar"
            with tarfile.open(linked, "w") as tar:
                link = tarfile.TarInfo("pkg-1.0/link")
                link.type = tarfile.SYMTYPE
                link.linkname = "/etc/passwd"
                tar.addfile(link)
            with self.assertRaisesRegex(build_mod.BuildError, "unsupported member"):
                build_mod._safe_extract_tar(linked, tmp / "linked-out")

    def test_curl_recipe_declares_mbedtls_static_cli(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        package_dir, recipe, _source = build_mod.load_recipe(ROOT / "packages", "curl")
        self.assertEqual(recipe["version"], "8.24.0")
        self.assertEqual([out["name"] for out in recipe["outputs"]], ["curl"])
        self.assertIn("mbedtls-dev", recipe["target_deps"])
        files = {spec["path"]: spec for spec in recipe["outputs"][0]["files"]}
        self.assertEqual(files["/bin/curl"]["mode"], "0755")
        flags = (package_dir / "config" / "curl-configure.flags").read_text(encoding="utf-8")
        for required in (
            "--disable-shared",
            "--enable-static",
            "--with-ca-bundle=/etc/ssl/certs/ca-certificates.crt",
            "--disable-ipv6",
            "--disable-threaded-resolver",
        ):
            self.assertIn(required, flags)
        self.assertIn("--disable-ftp", flags)
        build_mk = (package_dir / "build.mk").read_text(encoding="utf-8")
        self.assertIn("-static-pie", build_mk)
        self.assertIn("--no-dynamic-linker", build_mk)
        self.assertIn("--with-mbedtls=", build_mk)

    def test_pcre2_and_ag_recipes_declare_dynamic_cli_and_target_dep(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        pcre2_dir, pcre2_recipe, _ = build_mod.load_recipe(ROOT / "packages", "pcre2")
        self.assertEqual([out["name"] for out in pcre2_recipe["outputs"]], ["pcre2-dev"])
        pcre2_files = {spec["path"]: spec for spec in pcre2_recipe["outputs"][0]["files"]}
        self.assertIn("/usr/lib/libpcre2-8.a", pcre2_files)
        self.assertIn("/usr/include/pcre2.h", pcre2_files)
        self.assertIn("SUPPORT_PCRE2_8", (pcre2_dir / "config" / "config.h").read_text(encoding="utf-8"))

        ag_dir, ag_recipe, _ = build_mod.load_recipe(ROOT / "packages", "ag")
        self.assertEqual([out["name"] for out in ag_recipe["outputs"]], ["ag"])
        self.assertIn("pcre2-dev", ag_recipe["target_deps"])
        ag_files = {spec["path"]: spec for spec in ag_recipe["outputs"][0]["files"]}
        self.assertEqual(ag_files["/bin/ag"]["mode"], "0755")
        ag_build_mk = (ag_dir / "build.mk").read_text(encoding="utf-8")
        self.assertIn("user-dynamic.mk", ag_build_mk)
        self.assertIn("OS01_DYNAMIC_LDFLAGS", ag_build_mk)
        self.assertIn("libpcre2-8.a", ag_build_mk)

    def test_domain_swapped_output_build_is_rejected(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import build as build_mod  # noqa: E402

        host_machine = build_mod._host_machine()
        if host_machine == 62:
            target, abi, target_machine = "aarch64-none-elf", "aarch64-aapcs", 183
        else:
            target, abi, target_machine = "x86_64-unknown-none", "x86_64-sysv", 62
        for domain, payload_machine in (
            ("target", host_machine),
            ("host", target_machine),
        ):
            with self.subTest(domain=domain):
                with tempfile.TemporaryDirectory() as td:
                    tmp = Path(td)
                    sdk_json = make_sdk(
                        tmp, target=target, abi=abi, machine=target_machine
                    )
                    packages = tmp / "packages"
                    pkg = packages / f"swap-{domain}"
                    pkg.mkdir(parents=True)
                    sources = tmp / "sources"
                    sources.mkdir(parents=True)
                    write_tar(
                        sources / "payload.tar",
                        {"payload.elf": fake_elf(payload_machine)},
                    )
                    archive_sha = sha((sources / "payload.tar").read_bytes())
                    (pkg / "build.mk").write_text(
                        "payload:\n"
                        "\tmkdir -p $(OUT_DIR)\n"
                        "\tcp $(SRC_DIR)/payload.elf $(OUT_DIR)/payload.elf\n"
                    )
                    (pkg / "source.json").write_text(
                        json.dumps(
                            {
                                "name": f"swap-{domain}",
                                "os01_path": "thirdpart/swap",
                                "source": {
                                    "kind": "archive",
                                    "url": "https://example.invalid/payload.tar",
                                    "sha256": archive_sha,
                                },
                            }
                        )
                        + "\n"
                    )
                    (pkg / "recipe.json").write_text(
                        json.dumps(
                            {
                                "name": f"swap-{domain}",
                                "version": "1.0.0",
                                "revision": 1,
                                "source_sha256": archive_sha,
                                "sources": ["source.json", "recipe.json", "build.mk"],
                                "outputs": [
                                    {
                                        "name": "payload",
                                        "domain": domain,
                                        "files": [
                                            {
                                                "from": "payload.elf",
                                                "path": "/usr/lib/libpayload.a",
                                                "mode": "0644",
                                            }
                                        ],
                                    }
                                ],
                            }
                        )
                        + "\n"
                    )
                    out = tmp / "out" / domain
                    proc = self._run(
                        "--sdk", str(sdk_json),
                        "--package", f"swap-{domain}",
                        "--packages-root", str(packages),
                        "--sources-dir", str(sources),
                        "--output-dir", str(out),
                        "--host-cc", "cc",
                        "--host-ar", "ar",
                    )
                    self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn(
                        "wrong architecture", (proc.stderr + proc.stdout).lower()
                    )
                    self.assertFalse((out / "candidate.json").exists())

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(BUILD), *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

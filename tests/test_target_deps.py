#!/usr/bin/env python3
"""Tests for CURL-4 locked target dependency injection and cache keys."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import threading
import http.server
import urllib.parse
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN_ROOT = ROOT.parent.parent if ROOT.parent.name == ".worktrees" else ROOT
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build as build_mod  # noqa: E402
import export as export_mod  # noqa: E402
import pkg_cache  # noqa: E402

BUILD = ROOT / "build.py"
REAL_CANDIDATES = MAIN_ROOT / "build" / "candidates"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_tar(path: Path, members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(members):
            data = members[name]
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    payload = buf.getvalue()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return payload


def fake_elf(machine: int) -> bytes:
    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4] = 2
    header[5] = 1
    header[6] = 1
    header[16:18] = (1).to_bytes(2, "little")
    header[18:20] = machine.to_bytes(2, "little")
    return bytes(header)


def fake_ar(member_name: str, body: bytes) -> bytes:
    header = (
        f"{member_name:<16}"
        f"{0:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(body):<10}`\n"
    ).encode("ascii")
    pad = b"\n" if (len(body) & 1) else b""
    return b"!<arch>\n" + header + body + pad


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
    archive_bytes = write_tar(archive, members)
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
        "archive_sha256": sha(archive_bytes),
        "linker_script": "usr/lib/user-pie.ld",
        "files": sorted(members),
    }
    sdk_json = sdk_dir / "sdk.json"
    sdk_json.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    return sdk_json


def make_dep_candidate(
    root: Path,
    *,
    profile: str,
    target: str,
    abi: str,
    machine: int,
    header_text: bytes = b"#define MBEDTLS_TEST_VER 1\n",
) -> tuple[Path, str]:
    cand_dir = root / "cands" / profile / "mbedtls"
    lib_bytes = fake_ar("ver.o", fake_elf(machine))
    members = {
        "usr/include/mbedtls/version.h": header_text,
        "usr/lib/libmbedtls.a": lib_bytes,
    }
    staging = cand_dir / "staging"
    staged_files = []
    for rel, data in sorted(members.items()):
        stage_rel = f"mbedtls-dev/{rel}"
        out = staging / stage_rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        staged_files.append(
            {
                "mode": "0644",
                "path": f"/{rel}",
                "sha256": sha(data),
                "size": len(data),
                "stage": stage_rel,
            }
        )
    tar_bytes = write_tar(root / "tmp.tar", members)
    digest = sha(tar_bytes)
    cand = {
        "format": 1,
        "name": "mbedtls",
        "version": "3.6.2",
        "revision": 1,
        "target": target,
        "abi": abi,
        "arch": "x86_64" if machine == 62 else "aarch64",
        "outputs": {
            "mbedtls-dev": {
                "digest": digest,
                "domain": "target",
                "requires": ["libc-dev"],
                "files": staged_files,
            }
        },
    }
    (cand_dir / "candidate.json").write_text(json.dumps(cand, indent=2, sort_keys=True) + "\n")
    return cand_dir.parent, digest


def make_consumer_pkg(root: Path, digests: dict[str, str]) -> tuple[Path, Path]:
    packages = root / "packages"
    pkg = packages / "depconsumer"
    pkg.mkdir(parents=True, exist_ok=True)
    sources = root / "sources"
    src_archive = sources / "depconsumer-src.tar"
    src_bytes = write_tar(src_archive, {"src/hello.c": b"int main(void) { return 0; }\n"})
    src_sha = sha(src_bytes)
    (pkg / "build.mk").write_text(
        ".PHONY: depconsumer\n"
        "depconsumer:\n"
        "\t@test -f \"$(DEPS_ROOT)/usr/include/mbedtls/version.h\"\n"
        "\t@test -f \"$(DEPS_ROOT)/usr/lib/libmbedtls.a\"\n"
        "\t@mkdir -p \"$(OUT_DIR)\"\n"
        "\t@cp \"$(DEPS_ROOT)/usr/include/mbedtls/version.h\" \"$(OUT_DIR)/version.h\"\n"
    )
    (pkg / "source.json").write_text(
        json.dumps(
            {
                "name": "depconsumer",
                "os01_path": "thirdpart/depconsumer",
                "source": {
                    "kind": "archive",
                    "url": "https://example.invalid/depconsumer-src.tar",
                    "sha256": src_sha,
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
                "name": "depconsumer",
                "version": "1.0.0",
                "revision": 1,
                "source_sha256": src_sha,
                "sources": ["source.json", "recipe.json", "build.mk"],
                "patches": [],
                "build_requires": ["host:clang", "target:libc-dev", "target:mbedtls-dev"],
                "target_deps": {
                    "mbedtls-dev": {
                        "package": "mbedtls",
                        "digests": digests,
                    }
                },
                "outputs": [
                    {
                        "name": "depconsumer",
                        "target": "depconsumer",
                        "domain": "target",
                        "files": [
                            {
                                "from": "version.h",
                                "path": "/usr/share/depconsumer/version.h",
                                "mode": "0644",
                            }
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


class _TinyStaticServer:
    def __init__(self, objects: dict[str, bytes]) -> None:
        self.objects = objects

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_HEAD(self) -> None:  # noqa: N802
                rel = urllib.parse.urlparse(self.path).path.lstrip("/")
                self.send_response(200 if rel in objects else 404)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                rel = urllib.parse.urlparse(self.path).path.lstrip("/")
                if rel in objects:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(objects[rel])
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _TinyStaticServer:
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class TargetDepsTest(unittest.TestCase):
    def test_validate_target_deps_rejects_bad_schema(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packages, _ = make_consumer_pkg(root, {"x86_64-clang": "a" * 64})
            recipe_path = packages / "depconsumer" / "recipe.json"
            raw = json.loads(recipe_path.read_text())
            raw["target_deps"]["mbedtls-dev"]["digests"]["x86_64-clang"] = "not-a-sha"
            with self.assertRaisesRegex(export_mod.ExportError, "64-hex sha256"):
                export_mod._validate_recipe(packages / "depconsumer", raw)

    def test_inject_missing_digest_and_arch_mismatch_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk_x86 = make_sdk(root, target="x86_64-unknown-none", abi="x86_64-sysv", machine=62)
            deps_x86, dig_x86 = make_dep_candidate(
                root, profile="x86_64-clang", target="x86_64-unknown-none", abi="x86_64-sysv", machine=62
            )
            deps_a64, dig_a64 = make_dep_candidate(
                root, profile="aarch64-clang", target="aarch64-none-elf", abi="aarch64-aapcs", machine=183
            )
            packages, sources = make_consumer_pkg(
                root, {"x86_64-clang": dig_x86, "aarch64-clang": dig_a64}
            )
            out = root / "out"

            # Valid injection succeeds and records dep_digests.
            proc = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--deps-dir", str(deps_x86),
                    "--output-dir", str(out),
                ],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            cand = json.loads((out / "candidate.json").read_text())
            self.assertEqual(cand["dep_digests"], {"mbedtls-dev": dig_x86})

            # Missing dependency fails.
            proc_missing = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--output-dir", str(root / "out-missing"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc_missing.returncode, 0)
            self.assertIn("missing target dependency", proc_missing.stderr)

            # Wrong architecture candidate fails.
            proc_arch = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--deps-dir", str(deps_a64),
                    "--output-dir", str(root / "out-arch"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc_arch.returncode, 0)
            self.assertIn("wrong architecture dependency", proc_arch.stderr)

            # Digest mismatch fails.
            bad_lock = root / "bad-lock.json"
            bad_lock.write_text(json.dumps({"mbedtls-dev": "0" * 64}))
            proc_dig = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--deps-dir", str(deps_x86),
                    "--dep-lock", str(bad_lock),
                    "--output-dir", str(root / "out-dig"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc_dig.returncode, 0)
            self.assertIn("digest mismatch", proc_dig.stderr)

    def test_raw_object_wrong_arch_archive_fails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sdk_x86 = make_sdk(root, target="x86_64-unknown-none", abi="x86_64-sysv", machine=62)
            # Construct a content-addressed object whose digest matches the lock,
            # but whose embedded archive contains an aarch64 ELF object.
            tar_bytes = write_tar(
                root / "bad.tar",
                {
                    "usr/include/mbedtls/version.h": b"#define V 1\n",
                    "usr/lib/libmbedtls.a": fake_ar("ver.o", fake_elf(183)),
                },
            )
            bad_dig = sha(tar_bytes)
            obj_dir = root / "objcache" / "objects" / "sha256"
            obj_dir.mkdir(parents=True, exist_ok=True)
            (obj_dir / bad_dig).write_bytes(tar_bytes)
            packages, sources = make_consumer_pkg(root, {"x86_64-clang": bad_dig})
            proc = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--deps-dir", str(root / "objcache"),
                    "--output-dir", str(root / "out"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("wrong architecture archive member", proc.stderr)

    def test_cache_key_tracks_dep_digests(self) -> None:
        base_kwargs = dict(
            package="depconsumer",
            recipe_digest="1" * 64,
            source_digest="2" * 64,
            sdk_sha256="3" * 64,
            target="x86_64-unknown-none",
            abi="x86_64-sysv",
            platform="x86_64-uefi",
        )
        # Empty/None dep_digests stays identical to legacy key computation.
        self.assertEqual(
            pkg_cache.compute_input_key(**base_kwargs),
            pkg_cache.compute_input_key(**base_kwargs, dep_digests={}),
        )
        key_a = pkg_cache.compute_input_key(**base_kwargs, dep_digests={"mbedtls-dev": "a" * 64})
        key_b = pkg_cache.compute_input_key(**base_kwargs, dep_digests={"mbedtls-dev": "b" * 64})
        self.assertNotEqual(key_a, key_b)
        self.assertNotEqual(key_a, pkg_cache.compute_input_key(**base_kwargs))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dig_a = "a" * 64
            dig_b = "b" * 64
            packages, _ = make_consumer_pkg(root, {"x86_64-clang": dig_a})
            sdk = {
                "profile": "x86_64-clang",
                "target": "x86_64-unknown-none",
                "abi": "x86_64-sysv",
                "archive_sha256": "3" * 64,
            }
            info_a = pkg_cache.compute_package_input(
                packages_root=packages, package="depconsumer", sdk=sdk, platform="x86_64-uefi"
            )
            out_digest = "c" * 64
            record = {
                "format": 1,
                "input_key": info_a["input_key"],
                "sdk_sha256": sdk["archive_sha256"],
                "recipe_digest": info_a["recipe_digest"],
                "source_digest": info_a["source_digest"],
                "dep_digests": {"mbedtls-dev": dig_a},
                "outputs": {"depconsumer": {"digest": out_digest}},
            }
            objects = {
                f"pkg-cache/by-key/x86_64-clang/depconsumer/{info_a['input_key']}.json": json.dumps(record).encode(),
                f"pkg-cache/objects/sha256/{out_digest}": b"tar",
            }
            with _TinyStaticServer(objects) as srv:
                # Repeated lookup with fixed inputs hits cache.
                hit1, _ = pkg_cache.check_cache_hit(
                    packages_root=packages, package="depconsumer", sdk=sdk,
                    platform="x86_64-uefi", base_url=srv.base_url,
                )
                hit2, _ = pkg_cache.check_cache_hit(
                    packages_root=packages, package="depconsumer", sdk=sdk,
                    platform="x86_64-uefi", base_url=srv.base_url,
                )
                self.assertTrue(hit1)
                self.assertTrue(hit2)

                # Updating dependency digest misses cache (forces rebuild).
                hit_b, miss_info = pkg_cache.check_cache_hit(
                    packages_root=packages, package="depconsumer", sdk=sdk,
                    platform="x86_64-uefi", base_url=srv.base_url,
                    dep_digests={"mbedtls-dev": dig_b},
                )
                self.assertFalse(hit_b)
                self.assertNotEqual(miss_info["input_key"], info_a["input_key"])

    @unittest.skipUnless(
        (REAL_CANDIDATES / "x86_64-clang" / "mbedtls" / "candidate.json").is_file()
        and (REAL_CANDIDATES / "aarch64-clang" / "mbedtls" / "candidate.json").is_file(),
        "real dual-arch mbedtls-dev candidates not present",
    )
    def test_real_dual_arch_mbedtls_dev_injection(self) -> None:
        digests: dict[str, str] = {}
        for profile in ("x86_64-clang", "aarch64-clang"):
            cand = json.loads((REAL_CANDIDATES / profile / "mbedtls" / "candidate.json").read_text())
            digests[profile] = cand["outputs"]["mbedtls-dev"]["digest"]

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            packages, sources = make_consumer_pkg(root, digests)
            specs = [
                ("x86_64-clang", "x86_64-unknown-none", "x86_64-sysv", 62),
                ("aarch64-clang", "aarch64-none-elf", "aarch64-aapcs", 183),
            ]
            for profile, target, abi, machine in specs:
                sdk = make_sdk(root, target=target, abi=abi, machine=machine)
                out = root / f"out-{profile}"
                proc = subprocess.run(
                    [
                        sys.executable, str(BUILD),
                        "--sdk", str(sdk),
                        "--package", "depconsumer",
                        "--packages-root", str(packages),
                        "--sources-dir", str(sources),
                        "--deps-dir", str(REAL_CANDIDATES / profile),
                        "--output-dir", str(out),
                    ],
                    capture_output=True, text=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                cand = json.loads((out / "candidate.json").read_text())
                self.assertEqual(cand["dep_digests"], {"mbedtls-dev": digests[profile]})

            # Cross-arch real mbedtls-dev injection must fail.
            sdk_x86 = make_sdk(root, target="x86_64-unknown-none", abi="x86_64-sysv", machine=62)
            proc_cross = subprocess.run(
                [
                    sys.executable, str(BUILD),
                    "--sdk", str(sdk_x86),
                    "--package", "depconsumer",
                    "--packages-root", str(packages),
                    "--sources-dir", str(sources),
                    "--deps-dir", str(REAL_CANDIDATES / "aarch64-clang"),
                    "--output-dir", str(root / "out-cross"),
                ],
                capture_output=True, text=True,
            )
            self.assertNotEqual(proc_cross.returncode, 0)
            self.assertIn("wrong architecture dependency", proc_cross.stderr)


if __name__ == "__main__":
    unittest.main()

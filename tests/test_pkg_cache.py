#!/usr/bin/env python3
"""Unit tests for pkg_cache.py."""

from __future__ import annotations

import hashlib
import http.server
import json
import re
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import build as build_mod  # noqa: E402
import export as export_mod  # noqa: E402
import pkg_cache  # noqa: E402


class _MockPkgCacheServer:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.generations: dict[str, int] = {}
        # Object metadata seen on the last write of each object (e.g. cacheControl).
        self.upload_meta: dict[str, dict[str, str]] = {}
        store = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_HEAD(self) -> None:  # noqa: N802
                rel = urllib.parse.urlparse(self.path).path.lstrip("/")
                if rel in store.objects:
                    self.send_response(200)
                else:
                    self.send_response(404)
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                api_prefix = "/storage/v1/b/craton-repo/o/"
                if parsed.path.startswith(api_prefix):
                    if self.headers.get("Authorization") != "Bearer tok":
                        self.send_response(401)
                        self.end_headers()
                        return
                    name = urllib.parse.unquote(parsed.path[len(api_prefix):])
                    if name not in store.objects:
                        self.send_response(404)
                        self.end_headers()
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    if qs.get("alt") == ["media"]:
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(store.objects[name])
                    else:
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(
                            json.dumps({"name": name, "generation": str(store.generations[name])}).encode("utf-8")
                        )
                    return

                rel = parsed.path.lstrip("/")
                if rel in store.objects:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(store.objects[rel])
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != "Bearer tok":
                    self.send_response(401)
                    self.end_headers()
                    return
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                upload_type = qs.get("uploadType", ["media"])[0]
                meta: dict[str, str] = {}
                if upload_type == "multipart":
                    m = re.search(r"boundary=([^;]+)", self.headers.get("Content-Type", ""))
                    if m is None:
                        self.send_response(400)
                        self.end_headers()
                        return
                    boundary = m.group(1).encode("utf-8")
                    open_delim = b"--" + boundary + b"\r\n"
                    close_delim = b"\r\n--" + boundary + b"--"
                    if not (body.startswith(open_delim) and body.endswith(close_delim + b"\r\n")):
                        self.send_response(400)
                        self.end_headers()
                        return
                    inner = body[len(open_delim) : -len(close_delim) - 2]
                    raw_parts = inner.split(b"\r\n--" + boundary + b"\r\n")
                    if len(raw_parts) < 2:
                        self.send_response(400)
                        self.end_headers()
                        return
                    meta_headers, meta_payload = raw_parts[0].split(b"\r\n\r\n", 1)
                    if b"application/json" not in meta_headers.split(b"\r\n")[0].lower():
                        self.send_response(400)
                        self.end_headers()
                        return
                    media_headers, media_payload = raw_parts[1].split(b"\r\n\r\n", 1)
                    if b"application/json" not in media_headers.split(b"\r\n")[0].lower():
                        self.send_response(400)
                        self.end_headers()
                        return
                    meta = json.loads(meta_payload.decode("utf-8"))
                    name = meta["name"]
                    data = media_payload
                else:
                    name = qs["name"][0]
                    data = body
                if_gen = qs.get("ifGenerationMatch", [None])[0]
                cur_gen = store.generations.get(name, 0)
                if if_gen is not None and int(if_gen) != cur_gen:
                    self.send_response(412)
                    self.end_headers()
                    return
                store.objects[name] = data
                store.upload_meta[name] = meta
                store.generations[name] = cur_gen + 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"name": name, "generation": str(store.generations[name])}).encode("utf-8"))

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _MockPkgCacheServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class PkgCacheTests(unittest.TestCase):
    def _make_candidate(self, tmp: Path) -> tuple[Path, dict[str, str]]:
        pkg_dir = ROOT / "packages" / "dte"
        recipe_digest = export_mod.export_digest(pkg_dir)
        sdk = {
            "profile": "x86_64-clang",
            "target": "x86_64-unknown-none",
            "abi": "x86_64-sysv",
            "toolchain": "clang 18",
            "archive_sha256": "a" * 64,
        }
        cand_dir = tmp / "cand" / "dte"
        bin_data = b"\x7fELFfake-dte"
        stage_file = cand_dir / "staging" / "dte" / "bin" / "dte"
        stage_file.parent.mkdir(parents=True)
        stage_file.write_bytes(bin_data)
        expected_tar_digest = build_mod._output_archive_digest([("bin/dte", bin_data, 0o755)])
        cand = {
            "format": 1,
            "name": "dte",
            "version": "1.11.1",
            "revision": 1,
            "recipe_commit": "1" * 40,
            "recipe_digest": recipe_digest,
            "sdk": sdk,
            "arch": "x86_64",
            "outputs": {
                "dte": {
                    "domain": "target",
                    "requires": ["libc-dev"],
                    "digest": expected_tar_digest,
                    "files": [
                        {
                            "path": "/bin/dte",
                            "stage": "dte/bin/dte",
                            "sha256": hashlib.sha256(bin_data).hexdigest(),
                            "size": len(bin_data),
                            "mode": "0755",
                        }
                    ],
                }
            },
        }
        (cand_dir / "candidate.json").write_text(json.dumps(cand), encoding="utf-8")
        return cand_dir, sdk

    def test_miss_publish_hit_and_update_latest(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockPkgCacheServer() as srv:
            cand_dir, sdk = self._make_candidate(Path(td))
            hit1, info1 = pkg_cache.check_cache_hit(
                packages_root=ROOT / "packages",
                package="dte",
                sdk=sdk,
                platform="x86_64-uefi",
                base_url=srv.url,
            )
            self.assertFalse(hit1)
            self.assertEqual(info1["status"], "miss")

            pub = pkg_cache.publish_package(
                candidate_dir=cand_dir,
                packages_root=ROOT / "packages",
                platform="x86_64-uefi",
                bucket="craton-repo",
                api_root=srv.url,
                token="tok",
            )
            self.assertEqual(pub["record"]["package"], "dte")

            # Re-checking must hit without rebuilding!
            hit2, info2 = pkg_cache.check_cache_hit(
                packages_root=ROOT / "packages",
                package="dte",
                sdk=sdk,
                platform="x86_64-uefi",
                base_url=srv.url,
            )
            self.assertTrue(hit2)
            self.assertEqual(info2["record"]["input_key"], pub["record"]["input_key"])

            # Idempotent re-publish succeeds
            pub2 = pkg_cache.publish_package(
                candidate_dir=cand_dir,
                packages_root=ROOT / "packages",
                platform="x86_64-uefi",
                bucket="craton-repo",
                api_root=srv.url,
                token="tok",
            )
            for st in pub2["objects"].values():
                self.assertEqual(st, "exists-verified")

            # Latest pointer updates cleanly (twice, testing generation bump)
            u1 = pkg_cache.update_latest_pointer(
                packages_root=ROOT / "packages",
                sdk=sdk,
                platform="x86_64-uefi",
                bucket="craton-repo",
                base_url=srv.url,
                api_root=srv.url,
                token="tok",
                packages=["dte"],
            )
            self.assertEqual(u1["status"], "updated")
            ver_key = "pkg-cache/by-version/x86_64-clang/dte/1.11.1.json"
            # Mutable pointers must ship no-cache so consumers never see stale
            # copies from GCS edge caches after an overwrite.
            self.assertEqual(srv.upload_meta[ver_key].get("cacheControl"), "no-cache")
            self.assertEqual(pub["version_pointer"], {"object": ver_key, "status": "updated"})
            self.assertIn(ver_key, srv.objects)
            ver_doc = json.loads(srv.objects[ver_key].decode("utf-8"))
            self.assertEqual(ver_doc["input_key"], pub["record"]["input_key"])
            self.assertEqual(ver_doc["version"], "1.11.1")

            u2 = pkg_cache.update_latest_pointer(
                packages_root=ROOT / "packages",
                sdk=sdk,
                platform="x86_64-uefi",
                bucket="craton-repo",
                base_url=srv.url,
                api_root=srv.url,
                token="tok",
                packages=["dte"],
            )
            self.assertEqual(u2["status"], "updated")
            self.assertEqual(u2["version_pointers"].get(ver_key), "updated")

            # Rebuilding the same upstream version with a newer SDK updates by-version in place.
            cand_json = json.loads((cand_dir / "candidate.json").read_text(encoding="utf-8"))
            cand_json["sdk"]["archive_sha256"] = "b" * 64
            (cand_dir / "candidate.json").write_text(json.dumps(cand_json), encoding="utf-8")
            pub3 = pkg_cache.publish_package(
                candidate_dir=cand_dir,
                packages_root=ROOT / "packages",
                platform="x86_64-uefi",
                bucket="craton-repo",
                api_root=srv.url,
                token="tok",
            )
            self.assertNotEqual(pub3["record"]["input_key"], pub["record"]["input_key"])
            ver_doc2 = json.loads(srv.objects[ver_key].decode("utf-8"))
            self.assertEqual(ver_doc2["input_key"], pub3["record"]["input_key"])
            self.assertEqual(ver_doc2["sdk_sha256"], "b" * 64)


if __name__ == "__main__":
    unittest.main()

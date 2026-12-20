#!/usr/bin/env python3
"""Unit tests for gcs_candidates.py using a local mock GCS HTTP server."""

from __future__ import annotations

import http.server
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gcs_candidates  # noqa: E402


class _MockGCSServer:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.upload_order: list[str] = []
        store = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != "Bearer test-token":
                    self.send_response(401)
                    self.end_headers()
                    return
                parsed = urllib.parse.urlparse(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                name = qs["name"][0]
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                if qs.get("ifGenerationMatch") == ["0"] and name in store.objects:
                    self.send_response(412)
                    self.end_headers()
                    self.wfile.write(b"precondition failed")
                    return
                store.objects[name] = body
                store.upload_order.append(name)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"name": name}).encode("utf-8"))

            def do_GET(self) -> None:  # noqa: N802
                if self.headers.get("Authorization") != "Bearer test-token":
                    self.send_response(401)
                    self.end_headers()
                    return
                parsed = urllib.parse.urlparse(self.path)
                prefix = "/storage/v1/b/craton-repo/o/"
                if not parsed.path.startswith(prefix):
                    self.send_response(404)
                    self.end_headers()
                    return
                name = urllib.parse.unquote(parsed.path[len(prefix):])
                if name not in store.objects:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(store.objects[name])

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _MockGCSServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class GcsCandidatesTests(unittest.TestCase):
    def _make_fixture(self, tmp: Path) -> tuple[Path, Path]:
        cand_dir = tmp / "candidates" / "x86_64-clang"
        pkg_dir = cand_dir / "dte"
        (pkg_dir / "staging" / "bin").mkdir(parents=True)
        (pkg_dir / "staging" / "bin" / "dte").write_bytes(b"\x7fELFdummy")
        (pkg_dir / "candidate.json").write_text(
            json.dumps({"name": "dte", "version": "1.11.1"}), encoding="utf-8"
        )
        manifest_path = tmp / "candidate-manifest.json"
        manifest = {
            "format": 1,
            "recipes_commit": "a" * 40,
            "sdk_sha256": "b" * 64,
            "target": "x86_64-unknown-none",
            "arch": "x86_64",
            "platform": "x86_64-uefi",
            "abi": "x86_64-sysv",
            "profile": "x86_64-clang",
            "packages": {"dte": {"version": "1.11.1"}},
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return manifest_path, cand_dir

    def test_deterministic_tar_gz(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            _, cand_dir = self._make_fixture(Path(td))
            first = gcs_candidates.build_deterministic_tar_gz(cand_dir)
            second = gcs_candidates.build_deterministic_tar_gz(cand_dir)
            self.assertEqual(first, second)

    def test_publish_order_and_idempotent_retry(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockGCSServer() as gcs:
            manifest_path, cand_dir = self._make_fixture(Path(td))
            res1 = gcs_candidates.publish_candidates(
                manifest_path=manifest_path,
                candidates_dir=cand_dir,
                bucket="craton-repo",
                api_root=gcs.url,
                token="test-token",
            )
            prefix = f"candidates/{'a' * 40}/x86_64-clang/{'b' * 64}"
            self.assertEqual(res1["prefix"], prefix)
            self.assertEqual(
                gcs.upload_order,
                [
                    f"{prefix}/candidate-packages.tar.gz",
                    f"{prefix}/candidate-manifest.json",
                    f"{prefix}/candidate-bundle.json",
                ],
            )
            res2 = gcs_candidates.publish_candidates(
                manifest_path=manifest_path,
                candidates_dir=cand_dir,
                bucket="craton-repo",
                api_root=gcs.url,
                token="test-token",
            )
            self.assertEqual(
                res2["objects"],
                {
                    f"{prefix}/candidate-packages.tar.gz": "exists-verified",
                    f"{prefix}/candidate-manifest.json": "exists-verified",
                    f"{prefix}/candidate-bundle.json": "exists-verified",
                },
            )

    def test_conflict_on_mismatched_existing_object(self) -> None:
        with tempfile.TemporaryDirectory() as td, _MockGCSServer() as gcs:
            manifest_path, cand_dir = self._make_fixture(Path(td))
            prefix = f"candidates/{'a' * 40}/x86_64-clang/{'b' * 64}"
            gcs.objects[f"{prefix}/candidate-manifest.json"] = b'{"tampered": true}\n'
            with self.assertRaises(gcs_candidates.CandidatePublishError):
                gcs_candidates.publish_candidates(
                    manifest_path=manifest_path,
                    candidates_dir=cand_dir,
                    bucket="craton-repo",
                    api_root=gcs.url,
                    token="test-token",
                )


if __name__ == "__main__":
    unittest.main()

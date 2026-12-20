#!/usr/bin/env python3
"""Publish isolated package candidate bundles to GCS under immutable prefixes.

Object layout under ``gs://<bucket>/candidates/``:
  candidates/<recipes_commit>/<profile>/<sdk_sha256>/
    candidate-packages.tar.gz   (deterministic archive of build/candidates/<profile>)
    candidate-manifest.json     (candidate_manifest.py output, bound to sdk archive_sha256)
    candidate-bundle.json       (commit marker uploaded last, binding archive + manifest digests)

Uploads use ``ifGenerationMatch=0`` (create-only).  If an object already exists
(HTTP 412), the script fetches the existing bytes and succeeds only if their
SHA-256 matches the local payload; any digest mismatch fails closed.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class CandidatePublishError(RuntimeError):
    pass


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_hex(value: Any, length: int) -> bool:
    return (
        isinstance(value, str)
        and len(value) == length
        and all(ch in "0123456789abcdef" for ch in value)
    )


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise CandidatePublishError("candidate manifest must be a JSON object")
    if manifest.get("format") != 1:
        raise CandidatePublishError(f"unsupported candidate manifest format: {manifest.get('format')!r}")
    for key in ("profile", "target", "arch", "platform", "abi"):
        val = manifest.get(key)
        if not isinstance(val, str) or not val or "/" in val or ".." in val:
            raise CandidatePublishError(f"invalid manifest {key}: {val!r}")
    if not _is_hex(manifest.get("recipes_commit"), 40):
        raise CandidatePublishError(f"invalid recipes_commit: {manifest.get('recipes_commit')!r}")
    if not _is_hex(manifest.get("sdk_sha256"), 64):
        raise CandidatePublishError(f"invalid sdk_sha256: {manifest.get('sdk_sha256')!r}")
    pkgs = manifest.get("packages")
    if not isinstance(pkgs, dict) or not pkgs:
        raise CandidatePublishError("candidate manifest must list at least one package")
    return manifest


def build_deterministic_tar_gz(candidates_dir: Path) -> bytes:
    """Pack a candidate package tree into a deterministic .tar.gz byte stream."""
    root = candidates_dir.resolve()
    if not root.is_dir():
        raise CandidatePublishError(f"candidates directory not found: {root}")

    entries: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for dname in dirnames:
            entries.append(base / dname)
        for fname in filenames:
            entries.append(base / fname)

    if not any(p.name == "candidate.json" for p in entries):
        raise CandidatePublishError(f"no candidate.json found under {root}")

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for path in entries:
            rel = path.relative_to(root).as_posix()
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise CandidatePublishError(f"unsafe relative path: {rel!r}")
            st = path.lstat()
            if path.is_symlink():
                info = tarfile.TarInfo(name=rel)
                info.type = tarfile.SYMTYPE
                info.linkname = os.readlink(path)
                info.mode = 0o777
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                tf.addfile(info)
            elif path.is_dir():
                info = tarfile.TarInfo(name=rel)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                tf.addfile(info)
            elif path.is_file():
                data = path.read_bytes()
                info = tarfile.TarInfo(name=rel)
                info.type = tarfile.REGTYPE
                info.size = len(data)
                info.mode = 0o755 if (st.st_mode & 0o111) else 0o644
                info.mtime = 0
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                tf.addfile(info, io.BytesIO(data))
            else:
                raise CandidatePublishError(f"unsupported non-regular file in candidates dir: {path}")

    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    return gz_buf.getvalue()


def _gcs_request(
    url: str,
    *,
    method: str = "GET",
    token: str,
    data: bytes | None = None,
    content_type: str | None = None,
    timeout: int = 120,
) -> tuple[int, bytes]:
    headers = {"Authorization": f"Bearer {token}"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise CandidatePublishError(f"GCS request failed ({method} {url}): {exc}") from exc


def upload_immutable_object(
    *,
    api_root: str,
    bucket: str,
    object_name: str,
    data: bytes,
    content_type: str,
    token: str,
) -> str:
    """Create a GCS object with ifGenerationMatch=0; verify digest on 412."""
    bucket_q = urllib.parse.quote(bucket, safe="")
    query = urllib.parse.urlencode(
        {
            "uploadType": "media",
            "name": object_name,
            "ifGenerationMatch": "0",
        }
    )
    upload_url = f"{api_root.rstrip('/')}/upload/storage/v1/b/{bucket_q}/o?{query}"
    status, body = _gcs_request(
        upload_url,
        method="POST",
        token=token,
        data=data,
        content_type=content_type,
    )
    if status in (200, 201):
        return "uploaded"
    if status != 412:
        raise CandidatePublishError(
            f"GCS upload failed for gs://{bucket}/{object_name} (HTTP {status}): {body.decode('utf-8', errors='replace')[:500]}"
        )

    # Object already exists: verify byte-for-byte identity before treating as idempotent.
    obj_q = urllib.parse.quote(object_name, safe="")
    download_url = f"{api_root.rstrip('/')}/storage/v1/b/{bucket_q}/o/{obj_q}?alt=media"
    dl_status, existing = _gcs_request(download_url, method="GET", token=token)
    if dl_status != 200:
        raise CandidatePublishError(
            f"GCS object gs://{bucket}/{object_name} already exists (HTTP 412) "
            f"and could not be verified (HTTP {dl_status})"
        )
    expected_sha = _sha256_bytes(data)
    actual_sha = _sha256_bytes(existing)
    if actual_sha != expected_sha:
        raise CandidatePublishError(
            f"immutable conflict for gs://{bucket}/{object_name}: "
            f"existing sha256 {actual_sha} != local {expected_sha}"
        )
    return "exists-verified"


def publish_candidates(
    *,
    manifest_path: Path,
    candidates_dir: Path,
    bucket: str,
    prefix: str = "candidates",
    api_root: str = "https://storage.googleapis.com",
    token: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    manifest_bytes = manifest_path.read_bytes()
    manifest = _validate_manifest(json.loads(manifest_bytes.decode("utf-8")))
    archive_bytes = build_deterministic_tar_gz(candidates_dir)

    recipes_commit = manifest["recipes_commit"]
    profile = manifest["profile"]
    sdk_sha256 = manifest["sdk_sha256"]

    clean_prefix = prefix.strip("/")
    base_prefix = f"{clean_prefix}/{recipes_commit}/{profile}/{sdk_sha256}"

    bundle = {
        "format": 1,
        "recipes_commit": recipes_commit,
        "profile": profile,
        "sdk_sha256": sdk_sha256,
        "target": manifest["target"],
        "arch": manifest["arch"],
        "platform": manifest["platform"],
        "abi": manifest["abi"],
        "manifest": "candidate-manifest.json",
        "manifest_sha256": _sha256_bytes(manifest_bytes),
        "archive": "candidate-packages.tar.gz",
        "archive_sha256": _sha256_bytes(archive_bytes),
        "archive_size": len(archive_bytes),
        "packages": sorted(manifest["packages"].keys()),
    }
    bundle_bytes = (json.dumps(bundle, indent=2, sort_keys=True) + "\n").encode("utf-8")

    # Upload archive and manifest before the bundle commit marker.
    uploads = [
        (f"{base_prefix}/candidate-packages.tar.gz", archive_bytes, "application/gzip"),
        (f"{base_prefix}/candidate-manifest.json", manifest_bytes, "application/json"),
        (f"{base_prefix}/candidate-bundle.json", bundle_bytes, "application/json"),
    ]

    results: dict[str, str] = {}
    if dry_run:
        for obj_name, _, _ in uploads:
            results[obj_name] = "dry-run"
    else:
        auth_token = token or os.environ.get("GCS_ACCESS_TOKEN") or ""
        if not auth_token:
            raise CandidatePublishError("GCS_ACCESS_TOKEN is required when --dry-run is not set")
        for obj_name, payload, ctype in uploads:
            results[obj_name] = upload_immutable_object(
                api_root=api_root,
                bucket=bucket,
                object_name=obj_name,
                data=payload,
                content_type=ctype,
                token=auth_token,
            )

    return {
        "bucket": bucket,
        "prefix": base_prefix,
        "bundle": bundle,
        "objects": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish OS01 candidate package trees to GCS")
    sub = parser.add_subparsers(dest="cmd", required=True)

    pub = sub.add_parser("publish", help="Pack and upload candidate manifest + package tree")
    pub.add_argument("--manifest", required=True, type=Path, help="Path to candidate-manifest.json")
    pub.add_argument("--candidates-dir", required=True, type=Path, help="Path to build/candidates/<profile>")
    pub.add_argument("--bucket", default=os.environ.get("GCS_BUCKET", "craton-repo"), help="Target GCS bucket")
    pub.add_argument("--prefix", default="candidates", help="Bucket object prefix (default: candidates)")
    pub.add_argument("--api-root", default="https://storage.googleapis.com", help="GCS JSON API root")
    pub.add_argument("--dry-run", action="store_true", help="Build bundle and print summary without uploading")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "publish":
            summary = publish_candidates(
                manifest_path=args.manifest,
                candidates_dir=args.candidates_dir,
                bucket=args.bucket,
                prefix=args.prefix,
                api_root=args.api_root,
                dry_run=args.dry_run,
            )
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0
    except CandidatePublishError as exc:
        print(f"gcs_candidates: error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

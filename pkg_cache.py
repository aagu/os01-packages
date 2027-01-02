#!/usr/bin/env python3
"""Per-package content-addressed GCS cache for OS01 external packages.

Layout under ``gs://<bucket>/pkg-cache/``:
  pkg-cache/objects/sha256/<output_digest>
      Immutable deterministic USTAR archive for one package output (exact same
      byte format stored in OS01's local ``~/.cache/os01/objects/sha256/``).
  pkg-cache/by-key/<profile>/<package>/<input_key>.json
      Immutable per-package build record keyed ONLY by this package's own
      inputs (recipe_digest, source_digest, sdk_sha256, target, abi, platform)
      — independent of the repository-wide recipes_commit so unchanged packages
      are never rebuilt or retired.
  pkg-cache/by-version/<profile>/<package>/<version>.json
      Mutable pointer mapping an upstream package version to its latest
      verified by-key record and output digests (consumed by OS01 version-pinned
      ``config/packages.lock`` format 3).
  pkg-cache/latest/<profile>.json
      Lightweight mutable pointer mapping each package to its latest verified
      by-key record and output digests (consumed by ``make pkg-lock-sync``).
"""

from __future__ import annotations

import argparse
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

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import export as export_mod  # noqa: E402


class PkgCacheError(RuntimeError):
    pass


class RevisionConflictError(PkgCacheError):
    pass


PROFILE_PLATFORMS = {
    "x86_64-clang": "x86_64-uefi",
    "aarch64-clang": "qemu-virt",
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _source_digest(package_dir: Path) -> str:
    src_path = package_dir / "source.json"
    if not src_path.is_file():
        raise PkgCacheError(f"missing source.json: {src_path}")
    data = json.loads(src_path.read_text(encoding="utf-8"))
    src = data.get("source")
    if not isinstance(src, dict):
        raise PkgCacheError(f"source.json missing 'source' object: {src_path}")
    return _sha256_bytes(_canonical_json(src))


def _resolve_recipe_dep_digests(package_dir: Path, profile: str) -> dict[str, str]:
    recipe_path = package_dir / "recipe.json"
    if not recipe_path.is_file():
        return {}
    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    raw_deps = recipe.get("target_deps") or {}
    if not raw_deps:
        return {}
    if not isinstance(raw_deps, dict):
        raise PkgCacheError(f"target_deps must be an object in {recipe_path}")
    resolved: dict[str, str] = {}
    for dep_name in sorted(raw_deps):
        spec = raw_deps[dep_name]
        digests = (spec or {}).get("digests") or {}
        if profile not in digests:
            raise PkgCacheError(
                f"target dependency {dep_name!r} in {recipe_path} missing digest for profile {profile!r}"
            )
        digest = digests[profile]
        if not isinstance(digest, str) or len(digest) != 64:
            raise PkgCacheError(
                f"target dependency {dep_name!r} in {recipe_path} has invalid sha256 digest {digest!r}"
            )
        resolved[dep_name] = digest
    return resolved


def compute_input_key(
    *,
    package: str,
    recipe_digest: str,
    source_digest: str,
    sdk_sha256: str,
    target: str,
    abi: str,
    platform: str,
    dep_digests: dict[str, str] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "format": 1,
        "package": package,
        "recipe_digest": recipe_digest,
        "source_digest": source_digest,
        "sdk_sha256": sdk_sha256,
        "target": target,
        "abi": abi,
        "platform": platform,
    }
    if dep_digests:
        payload["dep_digests"] = dict(sorted(dep_digests.items()))
    return _sha256_bytes(_canonical_json(payload))


def compute_package_input(
    *,
    packages_root: Path,
    package: str,
    sdk: dict[str, Any],
    platform: str,
    dep_digests: dict[str, str] | None = None,
) -> dict[str, Any]:
    pkg_dir = (packages_root / package).resolve()
    if not pkg_dir.is_dir():
        raise PkgCacheError(f"package directory not found: {pkg_dir}")
    recipe_digest = export_mod.export_digest(pkg_dir)
    source_digest = _source_digest(pkg_dir)
    resolved_deps = (
        dict(sorted(dep_digests.items()))
        if dep_digests is not None
        else _resolve_recipe_dep_digests(pkg_dir, sdk["profile"])
    )
    input_key = compute_input_key(
        package=package,
        recipe_digest=recipe_digest,
        source_digest=source_digest,
        sdk_sha256=sdk["archive_sha256"],
        target=sdk["target"],
        abi=sdk["abi"],
        platform=platform,
        dep_digests=resolved_deps,
    )
    info: dict[str, Any] = {
        "package": package,
        "profile": sdk["profile"],
        "target": sdk["target"],
        "abi": sdk["abi"],
        "platform": platform,
        "sdk_sha256": sdk["archive_sha256"],
        "recipe_digest": recipe_digest,
        "source_digest": source_digest,
        "input_key": input_key,
    }
    if resolved_deps:
        info["dep_digests"] = resolved_deps
    return info


def build_output_tar(staging_root: Path, output_name: str, files: list[dict[str, Any]]) -> bytes:
    """Build deterministic USTAR bytes matching build.py & OS01 materialize.py."""
    entries: list[tuple[str, bytes, int]] = []
    for spec in files:
        stage = spec.get("stage")
        if not isinstance(stage, str):
            raise PkgCacheError(f"output {output_name} file missing stage path")
        src = staging_root / stage
        if not src.is_file():
            raise PkgCacheError(f"staged file missing: {src}")
        data = src.read_bytes()
        expected = spec.get("sha256")
        if not isinstance(expected, str) or _sha256_bytes(data) != expected:
            raise PkgCacheError(f"staged file digest mismatch for {stage}")
        mode = int(spec.get("mode", "0644"), 8)
        dest = spec.get("path")
        if not isinstance(dest, str) or not dest.startswith("/") or ".." in Path(dest).parts:
            raise PkgCacheError(f"invalid destination path {dest!r} in {output_name}")
        entries.append((dest.lstrip("/"), data, mode))

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data, mode in sorted(entries, key=lambda item: item[0]):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = mode
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _http_request(
    url: str,
    *,
    method: str = "GET",
    token: str | None = None,
    data: bytes | None = None,
    content_type: str | None = None,
    timeout: int = 120,
) -> tuple[int, bytes]:
    headers: dict[str, str] = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except urllib.error.URLError as exc:
        raise PkgCacheError(f"HTTP {method} {url} failed: {exc}") from exc


def _public_object_url(base_url: str, object_name: str) -> str:
    return f"{base_url.rstrip('/')}/{object_name.lstrip('/')}"


def check_cache_hit(
    *,
    packages_root: Path,
    package: str,
    sdk: dict[str, Any],
    platform: str,
    base_url: str,
    prefix: str = "pkg-cache",
    dep_digests: dict[str, str] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Return (hit, record_or_info). Verifies by-key record and every output object."""
    info = compute_package_input(
        packages_root=packages_root,
        package=package,
        sdk=sdk,
        platform=platform,
        dep_digests=dep_digests,
    )
    clean = prefix.strip("/")
    key_obj = f"{clean}/by-key/{info['profile']}/{package}/{info['input_key']}.json"
    status, body = _http_request(_public_object_url(base_url, key_obj), method="GET")
    if status != 200:
        return False, {"status": "miss", "reason": f"by-key HTTP {status}", **info}

    try:
        record = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, {"status": "miss", "reason": f"corrupt by-key json: {exc}", **info}

    expected_deps = info.get("dep_digests")
    if (
        record.get("format") != 1
        or record.get("input_key") != info["input_key"]
        or record.get("sdk_sha256") != info["sdk_sha256"]
        or record.get("recipe_digest") != info["recipe_digest"]
        or record.get("source_digest") != info["source_digest"]
        or (expected_deps and record.get("dep_digests") != expected_deps)
    ):
        return False, {"status": "miss", "reason": "by-key metadata mismatch", **info}

    outputs = record.get("outputs") or {}
    if not outputs:
        return False, {"status": "miss", "reason": "empty outputs in by-key record", **info}

    for out_name, out_meta in outputs.items():
        digest = out_meta.get("digest")
        if not isinstance(digest, str) or len(digest) != 64:
            return False, {"status": "miss", "reason": f"invalid digest for {out_name}", **info}
        obj_url = _public_object_url(base_url, f"{clean}/objects/sha256/{digest}")
        head_status, _ = _http_request(obj_url, method="HEAD")
        if head_status != 200:
            return False, {
                "status": "miss",
                "reason": f"missing object {digest} for {out_name} (HTTP {head_status})",
                **info,
            }

    return True, {"status": "hit", "record": record, **info}


def upload_immutable(
    *,
    api_root: str,
    bucket: str,
    object_name: str,
    data: bytes,
    content_type: str,
    token: str,
) -> str:
    bucket_q = urllib.parse.quote(bucket, safe="")
    query = urllib.parse.urlencode(
        {"uploadType": "media", "name": object_name, "ifGenerationMatch": "0"}
    )
    url = f"{api_root.rstrip('/')}/upload/storage/v1/b/{bucket_q}/o?{query}"
    status, body = _http_request(
        url, method="POST", token=token, data=data, content_type=content_type
    )
    if status in (200, 201):
        return "uploaded"
    if status != 412:
        raise PkgCacheError(
            f"GCS upload failed for gs://{bucket}/{object_name} (HTTP {status}): "
            f"{body.decode('utf-8', errors='replace')[:400]}"
        )
    obj_q = urllib.parse.quote(object_name, safe="")
    dl_url = f"{api_root.rstrip('/')}/storage/v1/b/{bucket_q}/o/{obj_q}?alt=media"
    dl_status, existing = _http_request(dl_url, method="GET", token=token)
    if dl_status != 200:
        raise PkgCacheError(f"failed to verify existing gs://{bucket}/{object_name} (HTTP {dl_status})")
    if _sha256_bytes(existing) != _sha256_bytes(data):
        raise PkgCacheError(
            f"immutable conflict on gs://{bucket}/{object_name}: "
            f"existing {_sha256_bytes(existing)} != local {_sha256_bytes(data)}"
        )
    return "exists-verified"


def upload_mutable(
    *,
    api_root: str,
    bucket: str,
    object_name: str,
    data: bytes,
    content_type: str,
    token: str,
) -> str:
    """Optimistically replace a mutable pointer (e.g. pkg-cache/latest/<profile>.json).

    Mutable pointers are uploaded with ``cacheControl: no-cache``: GCS serves
    public objects with ``Cache-Control: public, max-age=3600`` by default, and
    overwriting an object does not purge cached copies, so consumers could read
    a stale pointer for up to an hour after each rewrite.
    """
    bucket_q = urllib.parse.quote(bucket, safe="")
    obj_q = urllib.parse.quote(object_name, safe="")
    meta_url = f"{api_root.rstrip('/')}/storage/v1/b/{bucket_q}/o/{obj_q}"
    status, body = _http_request(meta_url, method="GET", token=token)
    if status == 200:
        gen = str(json.loads(body.decode("utf-8"))["generation"])
    elif status == 404:
        gen = "0"
    else:
        raise PkgCacheError(f"failed to read generation for {object_name} (HTTP {status})")

    boundary = "os01-pkg-cache-multipart-boundary"
    metadata = json.dumps({"name": object_name, "cacheControl": "no-cache"}).encode("utf-8")
    multipart_body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
            metadata,
            f"\r\n--{boundary}\r\n".encode(),
            f"Content-Type: {content_type}\r\n\r\n".encode(),
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    query = urllib.parse.urlencode({"uploadType": "multipart", "ifGenerationMatch": gen})
    up_url = f"{api_root.rstrip('/')}/upload/storage/v1/b/{bucket_q}/o?{query}"
    up_status, up_body = _http_request(
        up_url,
        method="POST",
        token=token,
        data=multipart_body,
        content_type=f"multipart/related; boundary={boundary}",
    )
    if up_status not in (200, 201):
        raise PkgCacheError(
            f"GCS pointer update failed for gs://{bucket}/{object_name} (HTTP {up_status}): "
            f"{up_body.decode('utf-8', errors='replace')[:400]}"
        )
    return "updated"


def _load_license(package: str, packages_root: Path) -> str:
    recipe_path = packages_root / package / "recipe.json"
    if recipe_path.is_file():
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        if isinstance(recipe.get("license"), str) and recipe["license"]:
            return recipe["license"]
    licenses_path = packages_root.parent / "licenses.json"
    if licenses_path.is_file():
        lmap = json.loads(licenses_path.read_text(encoding="utf-8"))
        pkgs = lmap.get("packages") if isinstance(lmap.get("packages"), dict) else lmap
        if isinstance(pkgs, dict) and isinstance(pkgs.get(package), str):
            return pkgs[package]
    return "UNKNOWN"



def _parse_channel_current_snapshot(text: str) -> str | None:
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == "snapshot" and v.strip():
                return v.strip()
    return None


def _parse_index_v2_published(text: str) -> set[tuple[str, str]]:
    published: set[tuple[str, str]] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if len(cols) >= 3:
            published.add((cols[0].strip(), cols[1].strip()))
    return published


def check_published_revision_conflict(
    *,
    candidate_dir: Path,
    platform: str,
    repo_base_url: str,
    prefix: str = "pkg-cache",
    channels: tuple[str, ...] | list[str] = ("stable", "testing"),
) -> dict[str, Any]:
    """Guard against publishing changed target/noarch outputs under an already-published upstream revision.

    Checks published ``INDEX.v2`` in the specified channels (default ``stable``, ``testing``)
    and compares against the pure-upstream baseline in ``pkg-cache/by-version/`` (falling back
    to ``pkg-cache/latest/<profile>.json``) so OS01 ``packaging_revision`` offsets do not cause
    false positives.
    """
    cand_json_path = candidate_dir / "candidate.json"
    if not cand_json_path.is_file():
        raise PkgCacheError(f"candidate.json not found in {candidate_dir}")
    cand = json.loads(cand_json_path.read_text(encoding="utf-8"))
    package = cand["name"]
    version = str(cand["version"])
    revision = int(cand["revision"])
    arch = cand["arch"]
    sdk = cand["sdk"]
    profile = sdk["profile"]
    abi = sdk["abi"]
    outputs = cand.get("outputs") or {}
    target_outputs = {
        out_name: out_spec
        for out_name, out_spec in sorted(outputs.items())
        if out_spec.get("domain", "target") in ("target", "noarch")
    }
    if not target_outputs:
        return {"status": "ok", "reason": "no-target-outputs", "package": package}

    checked_channels: list[str] = []
    published_hits: set[str] = set()
    for ch in channels:
        ch_clean = ch.strip()
        if not ch_clean:
            continue
        cur_obj = f"channels/{ch_clean}/{arch}/{platform}/{abi}/current"
        status, body = _http_request(_public_object_url(repo_base_url, cur_obj), method="GET")
        if status == 404:
            continue
        if status != 200:
            raise PkgCacheError(
                f"failed to fetch channel pointer {cur_obj} from {repo_base_url} (HTTP {status})"
            )
        snap = _parse_channel_current_snapshot(body.decode("utf-8", errors="replace"))
        if not snap:
            continue
        idx_obj = f"snapshots/{snap}/{arch}/{platform}/{abi}/INDEX.v2"
        idx_status, idx_body = _http_request(_public_object_url(repo_base_url, idx_obj), method="GET")
        if idx_status == 404:
            continue
        if idx_status != 200:
            raise PkgCacheError(
                f"failed to fetch published index {idx_obj} from {repo_base_url} (HTTP {idx_status})"
            )
        checked_channels.append(ch_clean)
        pub_pairs = _parse_index_v2_published(idx_body.decode("utf-8", errors="replace"))
        for out_name in target_outputs:
            if (out_name, version) in pub_pairs:
                published_hits.add(out_name)

    if not published_hits:
        return {
            "status": "ok",
            "reason": "not-published",
            "package": package,
            "version": version,
            "revision": revision,
            "checked_channels": checked_channels,
        }

    clean = prefix.strip("/")
    baseline: dict[str, Any] | None = None
    baseline_source = ""
    ver_obj = f"{clean}/by-version/{profile}/{package}/{version}.json"
    ver_status, ver_body = _http_request(_public_object_url(repo_base_url, ver_obj), method="GET")
    if ver_status == 200:
        try:
            doc = json.loads(ver_body.decode("utf-8"))
            if isinstance(doc, dict) and str(doc.get("version")) == version and "revision" in doc:
                baseline = doc
                baseline_source = ver_obj
        except (UnicodeDecodeError, json.JSONDecodeError):
            baseline = None
    elif ver_status != 404:
        raise PkgCacheError(f"failed to fetch baseline {ver_obj} (HTTP {ver_status})")

    if baseline is None:
        latest_obj = f"{clean}/latest/{profile}.json"
        lat_status, lat_body = _http_request(_public_object_url(repo_base_url, latest_obj), method="GET")
        if lat_status == 200:
            try:
                lat_doc = json.loads(lat_body.decode("utf-8"))
                entry = (lat_doc.get("packages") or {}).get(package)
                if isinstance(entry, dict) and str(entry.get("version")) == version and "revision" in entry:
                    baseline = entry
                    baseline_source = latest_obj
            except (UnicodeDecodeError, json.JSONDecodeError):
                baseline = None
        elif lat_status != 404:
            raise PkgCacheError(f"failed to fetch fallback baseline {latest_obj} (HTTP {lat_status})")

    if baseline is None:
        print(
            f"pkg_cache: warning: {package} {version} is published in {checked_channels} "
            f"but no upstream baseline found in {ver_obj} or latest/{profile}.json; skipping revision check",
            file=sys.stderr,
        )
        return {
            "status": "warn",
            "reason": "no-upstream-baseline",
            "package": package,
            "version": version,
            "revision": revision,
            "published_outputs": sorted(published_hits),
            "checked_channels": checked_channels,
        }

    base_rev = int(baseline["revision"])
    if revision < base_rev:
        raise RevisionConflictError(
            f"revision regression for {package} {version} on {profile}: "
            f"candidate revision {revision} < published baseline revision {base_rev} "
            f"(source: {baseline_source}); bump revision in packages/{package}/recipe.json"
        )
    if revision > base_rev:
        return {
            "status": "ok",
            "reason": "revision-bumped",
            "package": package,
            "version": version,
            "baseline_revision": base_rev,
            "candidate_revision": revision,
            "baseline_source": baseline_source,
            "checked_channels": checked_channels,
        }

    base_outputs = baseline.get("outputs") or {}
    mismatches: list[str] = []
    for out_name, out_spec in target_outputs.items():
        new_digest = out_spec.get("digest")
        old_meta = base_outputs.get(out_name) or {}
        old_digest = old_meta.get("digest")
        if old_digest != new_digest:
            mismatches.append(f"{out_name} (published={old_digest} != candidate={new_digest})")
    if mismatches:
        raise RevisionConflictError(
            f"published revision conflict for {package} {version} revision {revision} on {profile}: "
            f"output digest changed without bumping revision: {', '.join(mismatches)}; "
            f"bump revision in packages/{package}/recipe.json"
        )

    return {
        "status": "ok",
        "reason": "unchanged",
        "package": package,
        "version": version,
        "revision": revision,
        "baseline_source": baseline_source,
        "checked_channels": checked_channels,
    }


def publish_package(
    *,
    candidate_dir: Path,
    packages_root: Path,
    platform: str,
    bucket: str,
    prefix: str = "pkg-cache",
    api_root: str = "https://storage.googleapis.com",
    token: str | None = None,
    dry_run: bool = False,
    repo_base_url: str | None = None,
    channels: tuple[str, ...] | list[str] = ("stable", "testing"),
    skip_published_check: bool = False,
) -> dict[str, Any]:
    cand_json_path = candidate_dir / "candidate.json"
    if not cand_json_path.is_file():
        raise PkgCacheError(f"candidate.json not found in {candidate_dir}")
    cand = json.loads(cand_json_path.read_text(encoding="utf-8"))
    package = cand["name"]
    sdk = cand["sdk"]
    staging = candidate_dir / "staging"
    src_digest = _source_digest(packages_root / package)
    dep_digests_raw = cand.get("dep_digests") or {}
    dep_digests = dict(sorted(dep_digests_raw.items())) if dep_digests_raw else {}
    input_key = compute_input_key(
        package=package,
        recipe_digest=cand["recipe_digest"],
        source_digest=src_digest,
        sdk_sha256=sdk["archive_sha256"],
        target=sdk["target"],
        abi=sdk["abi"],
        platform=platform,
        dep_digests=dep_digests,
    )

    if repo_base_url and not skip_published_check:
        check_published_revision_conflict(
            candidate_dir=candidate_dir,
            platform=platform,
            repo_base_url=repo_base_url,
            prefix=prefix,
            channels=channels,
        )

    clean = prefix.strip("/")
    auth_token = ""
    if not dry_run:
        auth_token = token or os.environ.get("GCS_ACCESS_TOKEN") or ""
        if not auth_token:
            raise PkgCacheError("GCS_ACCESS_TOKEN is required when --dry-run is not set")

    outputs_meta: dict[str, Any] = {}
    uploaded: dict[str, str] = {}
    for out_name, out_spec in sorted((cand.get("outputs") or {}).items()):
        tar_bytes = build_output_tar(staging, out_name, out_spec.get("files") or [])
        digest = _sha256_bytes(tar_bytes)
        if digest != out_spec.get("digest"):
            raise PkgCacheError(
                f"output {out_name} tar digest {digest} != candidate.json {out_spec.get('digest')}"
            )
        obj_name = f"{clean}/objects/sha256/{digest}"
        if dry_run:
            uploaded[obj_name] = "dry-run"
        else:
            uploaded[obj_name] = upload_immutable(
                api_root=api_root,
                bucket=bucket,
                object_name=obj_name,
                data=tar_bytes,
                content_type="application/x-tar",
                token=auth_token,
            )
        outputs_meta[out_name] = {
            "digest": digest,
            "size": len(tar_bytes),
            "domain": out_spec.get("domain", "target"),
            "requires": list(out_spec.get("requires", [])),
        }

    record = {
        "format": 1,
        "package": package,
        "profile": sdk["profile"],
        "target": sdk["target"],
        "arch": cand["arch"],
        "platform": platform,
        "abi": sdk["abi"],
        "sdk_sha256": sdk["archive_sha256"],
        "version": cand["version"],
        "revision": cand["revision"],
        "license": _load_license(package, packages_root),
        "recipe_commit": cand["recipe_commit"],
        "recipe_digest": cand["recipe_digest"],
        "source_digest": src_digest,
        "input_key": input_key,
        "outputs": outputs_meta,
    }
    if dep_digests:
        record["dep_digests"] = dep_digests
    record_bytes = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    key_obj = f"{clean}/by-key/{sdk['profile']}/{package}/{input_key}.json"
    if dry_run:
        uploaded[key_obj] = "dry-run"
    else:
        uploaded[key_obj] = upload_immutable(
            api_root=api_root,
            bucket=bucket,
            object_name=key_obj,
            data=record_bytes,
            content_type="application/json",
            token=auth_token,
        )

    ver_obj = f"{clean}/by-version/{sdk['profile']}/{package}/{cand['version']}.json"
    if dry_run:
        ver_status = "dry-run"
    else:
        ver_status = upload_mutable(
            api_root=api_root,
            bucket=bucket,
            object_name=ver_obj,
            data=record_bytes,
            content_type="application/json",
            token=auth_token,
        )

    return {
        "record": record,
        "objects": uploaded,
        "version_pointer": {"object": ver_obj, "status": ver_status},
    }


def update_latest_pointer(
    *,
    packages_root: Path,
    sdk: dict[str, Any],
    platform: str,
    bucket: str,
    base_url: str,
    prefix: str = "pkg-cache",
    api_root: str = "https://storage.googleapis.com",
    token: str | None = None,
    packages: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Assemble pkg-cache/latest/<profile>.json from all packages' verified by-key records."""
    pkg_names = (
        sorted(packages)
        if packages
        else sorted(p.parent.name for p in packages_root.glob("*/recipe.json"))
    )
    resolved_pkgs: dict[str, Any] = {}
    for name in pkg_names:
        hit, info = check_cache_hit(
            packages_root=packages_root,
            package=name,
            sdk=sdk,
            platform=platform,
            base_url=base_url,
            prefix=prefix,
        )
        if not hit:
            raise PkgCacheError(
                f"cannot update latest pointer: package {name!r} missing from pkg-cache ({info.get('reason')})"
            )
        resolved_pkgs[name] = info["record"]

    latest = {
        "format": 1,
        "profile": sdk["profile"],
        "target": sdk["target"],
        "abi": sdk["abi"],
        "platform": platform,
        "sdk_sha256": sdk["archive_sha256"],
        "packages": resolved_pkgs,
    }
    clean = prefix.strip("/")
    obj_name = f"{clean}/latest/{sdk['profile']}.json"
    payload = (json.dumps(latest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    version_pointers: dict[str, str] = {}
    if dry_run:
        status = "dry-run"
        for name, rec in sorted(resolved_pkgs.items()):
            ver_obj = f"{clean}/by-version/{sdk['profile']}/{name}/{rec['version']}.json"
            version_pointers[ver_obj] = "dry-run"
    else:
        auth_token = token or os.environ.get("GCS_ACCESS_TOKEN") or ""
        if not auth_token:
            raise PkgCacheError("GCS_ACCESS_TOKEN is required when --dry-run is not set")
        for name, rec in sorted(resolved_pkgs.items()):
            ver_obj = f"{clean}/by-version/{sdk['profile']}/{name}/{rec['version']}.json"
            rec_payload = (json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8")
            version_pointers[ver_obj] = upload_mutable(
                api_root=api_root,
                bucket=bucket,
                object_name=ver_obj,
                data=rec_payload,
                content_type="application/json",
                token=auth_token,
            )
        status = upload_mutable(
            api_root=api_root,
            bucket=bucket,
            object_name=obj_name,
            data=payload,
            content_type="application/json",
            token=auth_token,
        )
    return {
        "object": obj_name,
        "status": status,
        "packages": sorted(resolved_pkgs.keys()),
        "version_pointers": version_pointers,
    }


def _load_sdk_json(path: Path) -> dict[str, Any]:
    sdk = json.loads(path.read_text(encoding="utf-8"))
    for key in ("profile", "target", "abi", "archive_sha256"):
        if not isinstance(sdk.get(key), str) or not sdk[key]:
            raise PkgCacheError(f"sdk.json missing {key}")
    return sdk


def _resolve_platform(profile: str, platform_arg: str | None) -> str:
    if platform_arg:
        return platform_arg
    if profile in PROFILE_PLATFORMS:
        return PROFILE_PLATFORMS[profile]
    raise PkgCacheError(f"cannot infer platform for profile {profile!r}; pass --platform")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-package content-addressed GCS cache for os01-packages")
    sub = parser.add_subparsers(dest="cmd", required=True)

    chk = sub.add_parser("check-hit", help="Check whether a package build already exists in GCS pkg-cache")
    chk.add_argument("--sdk", required=True, type=Path)
    chk.add_argument("--package", required=True)
    chk.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    chk.add_argument("--platform", default=None)
    chk.add_argument("--base-url", default="https://storage.googleapis.com/craton-repo")
    chk.add_argument("--prefix", default="pkg-cache")

    pub = sub.add_parser("publish-package", help="Upload one built package's output tars and by-key record")
    pub.add_argument("--candidate-dir", required=True, type=Path)
    pub.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    pub.add_argument("--platform", default=None)
    pub.add_argument("--bucket", default=os.environ.get("GCS_BUCKET", "craton-repo"))
    pub.add_argument("--prefix", default="pkg-cache")
    pub.add_argument("--api-root", default="https://storage.googleapis.com")
    pub.add_argument("--repo-base-url", default=None)
    pub.add_argument("--channels", default="stable,testing")
    pub.add_argument("--skip-published-check", action="store_true")
    pub.add_argument("--dry-run", action="store_true")

    revchk = sub.add_parser(
        "check-revision-conflict",
        help="Check candidate outputs against published INDEX.v2 and upstream pkg-cache baseline",
    )
    revchk.add_argument("--candidate-dir", required=True, type=Path)
    revchk.add_argument("--platform", default=None)
    revchk.add_argument("--repo-base-url", default="https://storage.googleapis.com/craton-repo")
    revchk.add_argument("--prefix", default="pkg-cache")
    revchk.add_argument("--channels", default="stable,testing")

    upd = sub.add_parser("update-latest", help="Update pkg-cache/latest/<profile>.json pointer")
    upd.add_argument("--sdk", required=True, type=Path)
    upd.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    upd.add_argument("--platform", default=None)
    upd.add_argument("--bucket", default=os.environ.get("GCS_BUCKET", "craton-repo"))
    upd.add_argument("--base-url", default=None)
    upd.add_argument("--prefix", default="pkg-cache")
    upd.add_argument("--api-root", default="https://storage.googleapis.com")
    upd.add_argument("--packages", nargs="*", default=None)
    upd.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.cmd == "check-hit":
            sdk = _load_sdk_json(args.sdk)
            plat = _resolve_platform(sdk["profile"], args.platform)
            hit, info = check_cache_hit(
                packages_root=args.packages_root,
                package=args.package,
                sdk=sdk,
                platform=plat,
                base_url=args.base_url,
                prefix=args.prefix,
            )
            print(json.dumps(info, indent=2, sort_keys=True))
            return 0 if hit else 2

        if args.cmd == "check-revision-conflict":
            cand = json.loads((args.candidate_dir / "candidate.json").read_text(encoding="utf-8"))
            plat = _resolve_platform(cand["sdk"]["profile"], args.platform)
            channels = [c.strip() for c in args.channels.split(",") if c.strip()]
            res = check_published_revision_conflict(
                candidate_dir=args.candidate_dir,
                platform=plat,
                repo_base_url=args.repo_base_url,
                prefix=args.prefix,
                channels=channels,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0

        if args.cmd == "publish-package":
            cand = json.loads((args.candidate_dir / "candidate.json").read_text(encoding="utf-8"))
            plat = _resolve_platform(cand["sdk"]["profile"], args.platform)
            channels = [c.strip() for c in args.channels.split(",") if c.strip()]
            res = publish_package(
                candidate_dir=args.candidate_dir,
                packages_root=args.packages_root,
                platform=plat,
                bucket=args.bucket,
                prefix=args.prefix,
                api_root=args.api_root,
                dry_run=args.dry_run,
                repo_base_url=args.repo_base_url,
                channels=channels,
                skip_published_check=args.skip_published_check,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0

        if args.cmd == "update-latest":
            sdk = _load_sdk_json(args.sdk)
            plat = _resolve_platform(sdk["profile"], args.platform)
            base_url = args.base_url or f"https://storage.googleapis.com/{args.bucket}"
            res = update_latest_pointer(
                packages_root=args.packages_root,
                sdk=sdk,
                platform=plat,
                bucket=args.bucket,
                base_url=base_url,
                prefix=args.prefix,
                api_root=args.api_root,
                packages=args.packages,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0
    except PkgCacheError as exc:
        print(f"pkg_cache: error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Deterministic export of a declared package recipe export tree."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tarfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
PATCH_RE = re.compile(r"^(\d+)-")


OUTPUT_DOMAINS = ("target", "host", "noarch")


class ExportError(ValueError):
    pass


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_rel_path(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ExportError(f"{field}: path must be a non-empty string")
    if "\\" in value or value.startswith("/") or "\x00" in value:
        raise ExportError(f"{field}: path {value!r} escapes the package root")
    path = Path(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ExportError(f"{field}: path {value!r} escapes the package root")
    return path.as_posix()


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ExportError(f"cannot read {path}: {exc}") from exc


def _validate_source_json(package_dir: Path, recipe: dict[str, Any]) -> None:
    source_path = package_dir / "source.json"
    if not source_path.is_file():
        raise ExportError("source.json is missing")
    data = _read_json(source_path)
    name = recipe.get("name")
    if data.get("name") != name:
        raise ExportError(f"source.json name {data.get('name')!r} does not match recipe {name!r}")
    src = data.get("source")
    if not isinstance(src, dict):
        raise ExportError("source.json source must be an object")
    kind = src.get("kind")
    if kind in ("archive", "file"):
        digest = src.get("sha256")
        if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
            raise ExportError(f"source.json {kind} sha256 is invalid")
        expected = recipe.get("source_sha256")
        if expected is None:
            raise ExportError(f"{kind} recipe must declare source_sha256")
        if not isinstance(expected, str) or not SHA_RE.fullmatch(expected):
            raise ExportError("recipe source_sha256 is invalid")
        if expected != digest:
            raise ExportError(f"source {kind} digest mismatch: recipe {expected} != source.json {digest}")
    elif kind == "git":
        commit = src.get("commit")
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ExportError("source.json git commit is invalid")
    else:
        raise ExportError(f"unsupported source kind {kind!r}")


def _validate_patches(package_dir: Path, recipe: dict[str, Any]) -> None:
    patches = recipe.get("patches", [])
    if not isinstance(patches, list):
        raise ExportError("patches must be a list")
    seen: list[tuple[int, str]] = []
    for item in patches:
        if not isinstance(item, dict):
            raise ExportError("patch entry must be an object")
        rel = _validate_rel_path(item.get("file"), "patches.file")
        if not rel.startswith("patches/"):
            raise ExportError(f"patch {rel!r} must live under patches/")
        path = package_dir / rel
        if not path.is_file():
            raise ExportError(f"declared patch is missing: {rel}")
        digest = item.get("sha256")
        if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
            raise ExportError(f"patch {rel!r} has invalid sha256")
        actual = _sha256_file(path)
        if actual != digest:
            raise ExportError(f"patch digest mismatch for {rel}: recipe {digest} != file {actual}")
        match = PATCH_RE.match(path.name)
        if not match:
            raise ExportError(f"patch {rel!r} lacks an ascending numeric prefix")
        seen.append((int(match.group(1)), path.name))
    for (prev_num, prev_name), (num, name) in zip(seen, seen[1:]):
        if num <= prev_num:
            raise ExportError(f"patch order is not ascending: {prev_name} before {name}")


def _validate_outputs(recipe: dict[str, Any]) -> None:
    outputs = recipe.get("outputs")
    if not isinstance(outputs, list) or not outputs:
        raise ExportError("recipe must declare at least one output")
    names: set[str] = set()
    for out in outputs:
        if not isinstance(out, dict):
            raise ExportError("output entry must be an object")
        name = out.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ExportError("output missing name")
        if name in names:
            raise ExportError(f"duplicate output name {name!r}")
        names.add(name)
        files = out.get("files")
        if not isinstance(files, list) or not files:
            raise ExportError(f"output {name!r} must declare files")
        domain = out.get("domain", "target")
        if domain not in OUTPUT_DOMAINS:
            raise ExportError(f"output {name!r} has invalid domain {domain!r}")
        for spec in files:
            if not isinstance(spec, dict):
                raise ExportError(f"output {name!r} file entry must be an object")
            _validate_rel_path(spec.get("from"), f"outputs[{name}].files.from")
            dest = spec.get("path")
            if not isinstance(dest, str) or not dest.startswith("/") or ".." in Path(dest).parts:
                raise ExportError(f"output {name!r} has invalid destination path {dest!r}")


def _validate_target_deps(recipe: dict[str, Any]) -> None:
    target_deps = recipe.get("target_deps")
    if target_deps is None:
        return
    if not isinstance(target_deps, dict):
        raise ExportError("target_deps must be an object")
    for dep_name, spec in target_deps.items():
        if not isinstance(dep_name, str) or not dep_name.strip() or "/" in dep_name or ".." in dep_name:
            raise ExportError(f"target_deps key {dep_name!r} is invalid")
        if not isinstance(spec, dict):
            raise ExportError(f"target_deps[{dep_name!r}] must be an object")
        pkg = spec.get("package")
        if not isinstance(pkg, str) or not pkg.strip() or "/" in pkg or ".." in pkg:
            raise ExportError(f"target_deps[{dep_name!r}].package is invalid")
        digests = spec.get("digests")
        if not isinstance(digests, dict) or not digests:
            raise ExportError(f"target_deps[{dep_name!r}].digests must be a non-empty object")
        for profile, digest in digests.items():
            if not isinstance(profile, str) or not profile.strip():
                raise ExportError(f"target_deps[{dep_name!r}].digests has invalid profile {profile!r}")
            if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
                raise ExportError(
                    f"target_deps[{dep_name!r}].digests[{profile!r}] must be a 64-hex sha256"
                )


def _validate_recipe(package_dir: Path, recipe: Any) -> dict[str, Any]:
    if not isinstance(recipe, dict):
        raise ExportError("recipe.json must be an object")
    name = recipe.get("name")
    if not isinstance(name, str) or name != package_dir.name:
        raise ExportError(f"recipe name {name!r} does not match package directory {package_dir.name!r}")
    if not isinstance(recipe.get("version"), str) or not recipe["version"].strip():
        raise ExportError("recipe missing version")
    revision = recipe.get("revision")
    if not isinstance(revision, int) or isinstance(revision, bool) or revision <= 0:
        raise ExportError("recipe revision must be a positive integer")
    sources = recipe.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ExportError("recipe must declare sources")
    normalized = [_validate_rel_path(src, "sources") for src in sources]
    for required in ("source.json", "recipe.json", "build.mk"):
        if required not in normalized:
            raise ExportError(f"recipe sources must declare {required}")
    _validate_source_json(package_dir, recipe)
    _validate_patches(package_dir, recipe)
    _validate_outputs(recipe)
    _validate_target_deps(recipe)
    return recipe


def _collect_files(package_dir: Path, recipe: dict[str, Any]) -> list[str]:
    declared: set[str] = set()
    for src in recipe["sources"]:
        rel = _validate_rel_path(src, "sources")
        path = package_dir / rel
        if path.is_symlink():
            raise ExportError(f"symlink not allowed in export sources: {rel}")
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_symlink():
                    raise ExportError(f"symlink not allowed in export sources: {child.relative_to(package_dir).as_posix()}")
                if child.is_file():
                    try:
                        child.resolve().relative_to(package_dir.resolve())
                    except ValueError as exc:
                        raise ExportError(f"path escapes package root: {rel}") from exc
                    declared.add(child.relative_to(package_dir).as_posix())
        elif path.is_file():
            try:
                path.resolve().relative_to(package_dir.resolve())
            except ValueError as exc:
                raise ExportError(f"path escapes package root: {rel}") from exc
            declared.add(rel)
        else:
            raise ExportError(f"declared source is missing: {rel}")
    actual = {
        p.relative_to(package_dir).as_posix()
        for p in package_dir.rglob("*")
        if p.is_file()
    }
    undeclared = sorted(actual - declared)
    if undeclared:
        raise ExportError("undeclared file(s) in package directory: " + ", ".join(undeclared))
    return sorted(declared)


def export_digest(package_dir: Path) -> str:
    package_dir = package_dir.resolve()
    recipe = _validate_recipe(package_dir, _read_json(package_dir / "recipe.json"))
    files = _collect_files(package_dir, recipe)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for rel in files:
            data = (package_dir / rel).read_bytes()
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    return hashlib.sha256(buf.getvalue()).hexdigest()


def export_package(package_dir: Path, output_path: Path) -> str:
    package_dir = package_dir.resolve()
    recipe = _validate_recipe(package_dir, _read_json(package_dir / "recipe.json"))
    files = _collect_files(package_dir, recipe)
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_name(output_path.name + ".tmp")
    with tmp.open("wb") as raw:
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for rel in files:
                data = (package_dir / rel).read_bytes()
                info = tarfile.TarInfo(name=rel)
                info.size = len(data)
                info.mtime = 0
                info.mode = 0o644
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                tar.addfile(info, io.BytesIO(data))
    os.replace(tmp, output_path)
    return _sha256_file(output_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    args = parser.parse_args(argv)
    package_dir = args.packages_root / args.package
    if not package_dir.is_dir():
        print(f"export: unknown package {args.package!r}", file=sys.stderr)
        return 2
    try:
        digest = export_package(package_dir, args.output)
    except ExportError as exc:
        print(f"export: ERROR: {exc}", file=sys.stderr)
        return 1
    print(digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())

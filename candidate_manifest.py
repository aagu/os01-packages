#!/usr/bin/env python3
"""Emit a candidate manifest for one SDK digest from isolated build outputs.

Each package entry binds the current recipe export digest, upstream source
identity, license and the candidate's declared identity.  The manifest is
intended to be produced only by a trusted build job; public pull requests run
recipe checks and isolated builder tests without release credentials.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import export as export_mod  # noqa: E402

TARGET_ARCH = {
    "x86_64-unknown-none": "x86_64",
    "aarch64-none-elf": "aarch64",
}
TARGET_PLATFORM = {
    "x86_64-unknown-none": "x86_64-uefi",
    "aarch64-none-elf": "qemu-virt",
}


class ManifestError(RuntimeError):
    pass


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"cannot read {what} {path}: {exc}") from exc


def source_digest(package_dir: Path) -> str:
    source_doc = _read_json(package_dir / "source.json", "source.json")
    recipe = _read_json(package_dir / "recipe.json", "recipe.json")
    if not isinstance(recipe, dict):
        raise ManifestError(f"{package_dir}: recipe.json must be an object")
    try:
        export_mod._validate_recipe(package_dir, recipe)
    except export_mod.ExportError as exc:
        raise ManifestError(f"{package_dir}: invalid recipe: {exc}") from exc
    src = source_doc.get("source")
    if not isinstance(src, dict):
        raise ManifestError(f"{package_dir}: source.json missing source object")
    canonical = json.dumps(src, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return _sha256_bytes(canonical)


def _git_head(root: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ManifestError(f"cannot determine recipe repository commit: {exc}") from exc
    commit = proc.stdout.strip()
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ManifestError(f"invalid recipe repository commit {commit!r}")
    return commit


def load_sdk(path: Path) -> dict[str, Any]:
    sdk = _read_json(path, "SDK manifest")
    if not isinstance(sdk, dict):
        raise ManifestError("SDK manifest must be a JSON object")
    for key in ("profile", "target", "abi", "archive_sha256"):
        if not isinstance(sdk.get(key), str) or not sdk[key]:
            raise ManifestError(f"SDK manifest missing/invalid {key}")
    if sdk["target"] not in TARGET_ARCH:
        raise ManifestError(f"unsupported SDK target {sdk['target']!r}")
    sha = sdk["archive_sha256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise ManifestError("SDK manifest archive_sha256 is invalid")
    return sdk


def _licenses_map(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    data = _read_json(path, "licenses.json")
    if not isinstance(data, dict):
        raise ManifestError("licenses.json must be an object")
    result: dict[str, str] = {}
    for name, value in data.items():
        if not isinstance(name, str) or not isinstance(value, str) or not value.strip():
            raise ManifestError(f"licenses.json invalid entry for {name!r}")
        result[name] = value
    return result


def package_license(package_dir: Path, name: str, licenses: dict[str, str]) -> str:
    recipe = _read_json(package_dir / "recipe.json", "recipe.json")
    value = recipe.get("license") if isinstance(recipe, dict) else None
    if not isinstance(value, str) or not value.strip():
        value = licenses.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"package {name}: recipe/license map does not declare a license")
    return value


def collect_candidates(
    *,
    packages_root: Path,
    candidates_root: Path,
    sdk: dict[str, Any],
) -> list[tuple[Path, dict[str, Any]]]:
    selected: list[tuple[Path, dict[str, Any]]] = []
    if not candidates_root.is_dir():
        return selected
    for path in sorted(candidates_root.glob("*/*/candidate.json")):
        candidate = _read_json(path, "candidate.json")
        if not isinstance(candidate, dict):
            raise ManifestError(f"{path}: candidate must be an object")
        csdk = candidate.get("sdk")
        if not isinstance(csdk, dict):
            raise ManifestError(f"{path}: candidate missing sdk")
        if (
            csdk.get("profile") != sdk["profile"]
            or csdk.get("target") != sdk["target"]
            or csdk.get("abi") != sdk["abi"]
            or csdk.get("archive_sha256") != sdk["archive_sha256"]
        ):
            continue
        name = candidate.get("name")
        if not isinstance(name, str) or not name:
            raise ManifestError(f"{path}: candidate missing name")
        package_dir = packages_root / name
        if not package_dir.is_dir():
            raise ManifestError(f"candidate package directory missing: {package_dir}")
        selected.append((package_dir, candidate))
    selected.sort(key=lambda item: item[1]["name"])
    return selected


def build_manifest(
    *,
    packages_root: Path,
    candidates_root: Path,
    sdk_path: Path,
    recipes_commit: str | None = None,
    platform: str | None = None,
    licenses_path: Path | None = None,
    repo_root: Path = ROOT,
) -> dict[str, Any]:
    sdk = load_sdk(sdk_path)
    arch = TARGET_ARCH[sdk["target"]]
    plat = platform or sdk.get("platform") or TARGET_PLATFORM[sdk["target"]]
    if not isinstance(plat, str) or not plat:
        raise ManifestError("platform must be a non-empty string")
    commit = recipes_commit or _git_head(repo_root)
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ManifestError(f"invalid recipes_commit {commit!r}")
    licenses = _licenses_map(licenses_path if licenses_path is not None else repo_root / "licenses.json")
    candidates = collect_candidates(
        packages_root=packages_root,
        candidates_root=candidates_root,
        sdk=sdk,
    )
    if not candidates:
        raise ManifestError(
            f"no candidates match SDK profile={sdk['profile']} target={sdk['target']} "
            f"abi={sdk['abi']} archive_sha256={sdk['archive_sha256']}"
        )
    packages: dict[str, Any] = {}
    for package_dir, candidate in candidates:
        name = candidate["name"]
        if name in packages:
            raise ManifestError(f"duplicate candidate for package {name}")
        recipe = _read_json(package_dir / "recipe.json", "recipe.json")
        if not isinstance(recipe, dict):
            raise ManifestError(f"{package_dir}: recipe.json must be an object")
        try:
            recipe_digest = export_mod.export_digest(package_dir)
        except export_mod.ExportError as exc:
            raise ManifestError(f"{name}: cannot digest recipe: {exc}") from exc
        src_digest = source_digest(package_dir)
        if candidate.get("name") != recipe.get("name"):
            raise ManifestError(f"{name}: candidate name does not match recipe name")
        if candidate.get("version") != recipe.get("version") or candidate.get("revision") != recipe.get("revision"):
            raise ManifestError(f"{name}: candidate version/revision does not match recipe")
        if candidate.get("recipe_digest") != recipe_digest:
            raise ManifestError(f"{name}: candidate recipe_digest is stale")
        if candidate.get("recipe_commit") != commit:
            raise ManifestError(
                f"{name}: candidate recipe_commit {candidate.get('recipe_commit')!r} "
                f"does not match {commit!r}"
            )
        if candidate.get("target") != sdk["target"] or candidate.get("abi") != sdk["abi"]:
            raise ManifestError(f"{name}: candidate target/abi does not match SDK")
        if candidate.get("arch") != arch:
            raise ManifestError(f"{name}: candidate arch does not match SDK target")
        license_name = package_license(package_dir, name, licenses)
        packages[name] = {
            "name": name,
            "version": recipe["version"],
            "revision": recipe["revision"],
            "recipe_digest": recipe_digest,
            "source_digest": src_digest,
            "license": license_name,
        }
    return {
        "format": 1,
        "recipes_commit": commit,
        "sdk_sha256": sdk["archive_sha256"],
        "target": sdk["target"],
        "arch": arch,
        "platform": plat,
        "abi": sdk["abi"],
        "profile": sdk["profile"],
        "packages": packages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    parser.add_argument("--candidates-root", type=Path, default=ROOT / "build" / "candidates")
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--recipes-commit", default=None)
    parser.add_argument("--platform", default=None)
    parser.add_argument("--licenses", type=Path, default=None)
    args = parser.parse_args(argv)
    try:
        manifest = build_manifest(
            packages_root=args.packages_root.resolve(),
            candidates_root=args.candidates_root.resolve(),
            sdk_path=args.sdk.resolve(),
            recipes_commit=args.recipes_commit,
            platform=args.platform,
            licenses_path=args.licenses.resolve() if args.licenses else None,
        )
    except (ManifestError, export_mod.ExportError, OSError) as exc:
        print(f"candidate-manifest: ERROR: {exc}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_name(args.out.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(args.out)
    print(
        f"candidate-manifest: {len(manifest['packages'])} package(s) "
        f"profile={manifest['profile']} sdk={manifest['sdk_sha256']} -> {args.out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

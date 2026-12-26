#!/usr/bin/env python3
"""Fetch verified upstream sources declared by package source.json files.

Used by trusted CI jobs before invoking build.py.  Ordinary pull request checks
do not need network access or this helper.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_archive(src: dict, out_dir: Path) -> Path:
    url = src["url"]
    expected = src["sha256"]
    name = Path(urlparse(url).path).name or expected
    dest_dir = out_dir / "archive"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / name
    if dest.is_file() and sha256_file(dest) == expected:
        return dest
    tmp = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(url, timeout=120) as resp, tmp.open("wb") as handle:
        shutil.copyfileobj(resp, handle)
    actual = sha256_file(tmp)
    if actual != expected:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{url}: archive digest mismatch {actual} != {expected}")
    tmp.replace(dest)
    return dest


def fetch_git(name: str, src: dict, out_dir: Path) -> Path:
    url = src["url"]
    commit = src["commit"]
    dest = out_dir / "git" / name
    if dest.is_dir():
        head = subprocess.run(
            ["git", "-C", str(dest), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        if head == commit:
            return dest
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "clone", "--quiet", url, str(dest)], check=True)
    subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", commit], check=True)
    head = subprocess.run(
        ["git", "-C", str(dest), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    if head != commit:
        raise RuntimeError(f"{name}: checked out {head}, expected {commit}")
    return dest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    ap.add_argument("--out", type=Path, default=ROOT / "build" / "sources")
    ap.add_argument("--packages", nargs="*", default=None)
    args = ap.parse_args(argv)
    names = args.packages
    if not names:
        names = sorted(p.parent.name for p in args.packages_root.glob("*/recipe.json"))
    try:
        for name in names:
            package_dir = args.packages_root / name
            source = json.loads((package_dir / "source.json").read_text(encoding="utf-8"))
            src = source["source"]
            if src["kind"] in ("archive", "file"):
                path = fetch_archive(src, args.out)
            elif src["kind"] == "git":
                path = fetch_git(name, src, args.out)
            else:
                raise RuntimeError(f"{name}: unsupported source kind {src['kind']!r}")
            print(f"fetch-sources: {name} -> {path}")
    except (OSError, RuntimeError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"fetch-sources: ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

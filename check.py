"""Validate source pins offline, optionally against an OS01 Git checkout."""
import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def check(path, checkout):
    data = json.loads(path.read_text())
    name = path.parent.name
    dest = data["os01_path"]
    src = data["source"]
    if data["name"] != name or not re.fullmatch(r"thirdpart/[a-z0-9][a-z0-9._-]*", dest):
        raise ValueError(f"{name}: invalid name or path")
    if not re.fullmatch(r"https://[^/\s]+/\S+", src["url"]):
        raise ValueError(f"{name}: invalid source URL")
    key, length = {"git": ("commit", 40), "archive": ("sha256", 64), "file": ("sha256", 64)}[src["kind"]]
    if not re.fullmatch("[0-9a-f]{%d}" % length, src[key]):
        raise ValueError(f"{name}: invalid {key}")

    def git(*args):
        return subprocess.check_output(["git", "-C", checkout, *args], text=True).strip()

    # External recipes are authoritative; only legacy packages are compared
    # against the old OS01 submodule/manifest paths.
    legacy = not (path.parent / "recipe.json").exists()
    if checkout and legacy:
        if key == "commit":
            url = git("config", "--blob", "HEAD:.gitmodules", "--get", f"submodule.{dest}.url")
            pin = git("rev-parse", f"HEAD:{dest}")
        else:
            manifest = git("show", f"HEAD:thirdpart/{name}.manifest")
            fields = dict(re.findall(r"^(\w+)\s*:=\s*(\S+)", manifest, re.M))
            url, pin = (fields[f"{name.upper()}_{k}"] for k in ("URL", "SHA256"))
            if fields[f"{name.upper()}_SOURCE"] != dest:
                raise ValueError(f"{name}: source path differs from OS01 HEAD")
        if (url, pin) != (src["url"], src[key]):
            raise ValueError(f"{name}: source differs from OS01 HEAD")
    print(name, src[key], "legacy" if legacy else "external")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--os01", type=Path)
    args = parser.parse_args()
    paths = sorted((ROOT / "packages").glob("*/source.json"))
    if not paths:
        parser.error("no source records")
    for path in paths:
        try:
            check(path, args.os01)
        except (KeyError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
            parser.error(f"{path}: {exc}")

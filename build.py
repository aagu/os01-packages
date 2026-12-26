#!/usr/bin/env python3
"""Build one package recipe against a minimal target SDK.

The builder is intentionally independent of the OS01 checkout: it consumes
only the recipe tree, a verified upstream source input, and a verified SDK
archive/manifest.  All compilation happens in a private temporary tree and a
candidate directory is published atomically only after every output succeeds.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import export as export_mod  # noqa: E402


class BuildError(RuntimeError):
    pass


ARCHES = {
    "x86_64-unknown-none": {
        "arch": "x86_64",
        "abi": "x86_64-sysv",
        "elf_machine": 62,
        "flags": "-fPIE -mcmodel=small -mno-red-zone",
    },
    "aarch64-none-elf": {
        "arch": "aarch64",
        "abi": "aarch64-aapcs",
        "elf_machine": 183,
        "flags": "-fPIE",
    },
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot read {what} {path}: {exc}") from exc


def _elf_machine(data: bytes, what: str) -> int:
    if len(data) < 20 or data[:4] != b"\x7fELF":
        raise BuildError(f"{what}: not an ELF file")
    if data[5] == 1:
        endian = "little"
    elif data[5] == 2:
        endian = "big"
    else:
        raise BuildError(f"{what}: unsupported ELF byte order")
    return int.from_bytes(data[18:20], endian)


HOST_MACHINES = {
    "x86_64": 62,
    "amd64": 62,
    "aarch64": 183,
    "arm64": 183,
}


def _host_machine() -> int:
    machine = platform.machine().lower()
    if machine not in HOST_MACHINES:
        raise BuildError(f"unsupported host architecture: {machine!r}")
    return HOST_MACHINES[machine]


def _validate_archive(data: bytes, expected_machine: int, what: str) -> None:
    """Validate that every ELF member of a SysV ar archive matches one machine."""
    if not data.startswith(b"!<arch>\n"):
        raise BuildError(f"{what}: invalid archive header")
    offset = 8
    found = 0
    while offset + 60 <= len(data):
        header = data[offset:offset + 60]
        if header[58:60] != b"`\n":
            raise BuildError(f"{what}: malformed archive member header")
        raw_name = header[0:16].decode("ascii", errors="replace").strip()
        raw_size = header[48:58].decode("ascii", errors="replace").strip()
        try:
            size = int(raw_size)
        except ValueError as exc:
            raise BuildError(f"{what}: invalid archive member size {raw_size!r}") from exc
        body_start = offset + 60
        body_end = body_start + size
        if body_end > len(data):
            raise BuildError(f"{what}: truncated archive member {raw_name!r}")
        body = data[body_start:body_end]
        if raw_name not in ("/", "//", "/SYM64/", "__.SYMDEF", "__.SYMDEF SORTED"):
            if body[:4] == b"\x7fELF":
                actual = _elf_machine(body, f"{what}({raw_name})")
                if actual != expected_machine:
                    raise BuildError(
                        f"wrong architecture archive member for {what}: {raw_name} has ELF "
                        f"machine {actual}, expected {expected_machine}"
                    )
                found += 1
        offset = body_end + (size & 1)
    if offset != len(data):
        raise BuildError(f"{what}: trailing bytes in archive")
    if found == 0:
        raise BuildError(f"{what}: archive contains no ELF members")


def validate_output_data(
    data: bytes,
    *,
    domain: str,
    target_machine: int,
    host_machine: int,
    what: str,
) -> None:
    """Reject host archives in target outputs, vice versa, and binaries in noarch outputs."""
    if domain == "noarch":
        if data[:4] == b"\x7fELF" or data.startswith(b"!<arch>\n"):
            raise BuildError(
                f"noarch output {what} must not contain ELF binaries or static archives"
            )
        return
    expected = host_machine if domain == "host" else target_machine
    if data[:4] == b"\x7fELF":
        actual = _elf_machine(data, what)
        if actual != expected:
            raise BuildError(
                f"wrong architecture output for {what}: expected ELF machine {expected}, got {actual}"
            )
    elif data.startswith(b"!<arch>\n"):
        _validate_archive(data, expected, what)


def resolve_host_toolchain(args: Any) -> tuple[str, str]:
    raw_cc = getattr(args, "host_cc", None) or os.environ.get("HOST_CC") or "cc"
    raw_ar = getattr(args, "host_ar", None) or os.environ.get("HOST_AR") or "ar"
    host_cc = shutil.which(raw_cc)
    if not host_cc:
        raise BuildError(f"host toolchain compiler not found: {raw_cc}")
    host_ar = shutil.which(raw_ar)
    if not host_ar:
        raise BuildError(f"host toolchain archiver not found: {raw_ar}")
    return host_cc, host_ar


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, what: str) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=900,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BuildError(f"{what} failed to start: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stdout + "\n" + proc.stderr).strip()
        if len(detail) > 4000:
            detail = detail[-4000:]
        raise BuildError(f"{what} failed (exit {proc.returncode}):\n{detail}")
    return proc


# ── Recipe / SDK / source validation ───────────────────────────────────────

def load_recipe(packages_root: Path, name: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    package_dir = (packages_root / name).resolve()
    if not package_dir.is_dir():
        raise BuildError(f"package directory not found: {package_dir}")
    recipe_raw = _read_json(package_dir / "recipe.json", "recipe.json")
    try:
        recipe = export_mod._validate_recipe(package_dir, recipe_raw)
    except export_mod.ExportError as exc:
        raise BuildError(f"invalid recipe for {name}: {exc}") from exc
    source = _read_json(package_dir / "source.json", "source.json")
    return package_dir, recipe, source


def load_sdk(sdk_path: Path) -> dict[str, Any]:
    sdk_path = sdk_path.resolve()
    if not sdk_path.is_file():
        raise BuildError(f"SDK manifest not found: {sdk_path}")
    manifest = _read_json(sdk_path, "SDK manifest")
    if not isinstance(manifest, dict):
        raise BuildError("SDK manifest must be a JSON object")
    for key in ("profile", "target", "abi", "toolchain", "archive", "archive_sha256", "linker_script", "files"):
        if key not in manifest:
            raise BuildError(f"SDK manifest missing {key!r}")
    target = manifest["target"]
    if target not in ARCHES:
        raise BuildError(f"unsupported SDK target/architecture: {target!r}")
    if manifest["abi"] != ARCHES[target]["abi"]:
        raise BuildError(
            f"SDK ABI mismatch for target {target}: expected {ARCHES[target]['abi']}, got {manifest['abi']!r}"
        )
    archive_rel = manifest["archive"]
    if not isinstance(archive_rel, str) or Path(archive_rel).is_absolute() or ".." in Path(archive_rel).parts:
        raise BuildError("SDK archive path must be relative to sdk.json")
    archive = (sdk_path.parent / archive_rel).resolve()
    try:
        archive.relative_to(sdk_path.parent.resolve())
    except ValueError as exc:
        raise BuildError("SDK archive path escapes sdk.json directory") from exc
    if not archive.is_file():
        raise BuildError(f"SDK archive not found: {archive}")
    expected_sha = manifest["archive_sha256"]
    if not isinstance(expected_sha, str) or len(expected_sha) != 64:
        raise BuildError("SDK archive_sha256 is invalid")
    actual_sha = _sha256_file(archive)
    if actual_sha != expected_sha:
        raise BuildError(f"SDK archive digest mismatch: expected {expected_sha}, got {actual_sha}")
    return {**manifest, "_path": sdk_path, "_archive": archive}


def extract_sdk(sdk: dict[str, Any], dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(sdk["_archive"], "r:") as tar:
            members = tar.getmembers()
            listed = set(sdk["files"]) if isinstance(sdk["files"], list) else set()
            names = set()
            for member in members:
                if not member.isfile():
                    raise BuildError(f"SDK archive contains non-regular member: {member.name}")
                if member.name.startswith("/") or ".." in Path(member.name).parts or "\\" in member.name:
                    raise BuildError(f"SDK archive member escapes root: {member.name}")
                names.add(member.name)
            if listed and not listed.issubset(names):
                missing = sorted(listed - names)
                raise BuildError(f"SDK archive is missing declared files: {missing[:5]}")
            for member in members:
                target = dest / member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise BuildError(f"cannot read SDK archive member: {member.name}")
                target.write_bytes(source.read())
                os.chmod(target, member.mode & 0o777 or 0o644)
    except tarfile.TarError as exc:
        raise BuildError(f"invalid SDK archive: {exc}") from exc

    for required in ("usr/lib/crt0.o", "usr/lib/libc.a", "usr/lib/libm.a"):
        if not (dest / required).is_file():
            raise BuildError(f"SDK is missing {required}")
    link_script = sdk["linker_script"]
    if not isinstance(link_script, str) or not (dest / link_script).is_file():
        raise BuildError(f"SDK is missing linker script {link_script!r}")
    expected_machine = ARCHES[sdk["target"]]["elf_machine"]
    actual_machine = _elf_machine((dest / "usr/lib/crt0.o").read_bytes(), "SDK crt0.o")
    if actual_machine != expected_machine:
        raise BuildError(
            f"wrong architecture SDK: target {sdk['target']} expects ELF machine {expected_machine}, "
            f"but crt0.o has machine {actual_machine}"
        )
    return dest


def resolve_toolchain(sdk: dict[str, Any], cc_arg: str | None, ar_arg: str | None) -> tuple[str, str]:
    cc_raw = cc_arg or os.environ.get("CC") or "clang"
    ar_raw = ar_arg or os.environ.get("AR") or "llvm-ar"
    cc = shutil.which(cc_raw)
    if not cc:
        raise BuildError(f"toolchain compiler not found: {cc_raw}")
    ar = shutil.which(ar_raw)
    if not ar:
        raise BuildError(f"toolchain archiver not found: {ar_raw}")
    proc = _run([cc, "--version"], what="toolchain compiler --version")
    expected = sdk.get("toolchain")
    if not isinstance(expected, str) or not expected:
        raise BuildError("SDK manifest does not record a toolchain identity")
    if expected not in proc.stdout:
        raise BuildError(
            f"toolchain mismatch: SDK expects {expected!r}, but {cc} reports {proc.stdout.splitlines()[0]!r}"
        )
    return cc, ar


def _safe_extract_zip(archive: Path, dest: Path) -> None:
    try:
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                name = info.filename
                if name.endswith("/"):
                    continue
                if name.startswith("/") or "\\" in name or ".." in Path(name).parts:
                    raise BuildError(f"source archive member escapes root: {name}")
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    shutil.copyfileobj(src, out)
    except zipfile.BadZipFile as exc:
        raise BuildError(f"invalid source zip archive: {exc}") from exc


def _safe_extract_tar(archive: Path, dest: Path) -> None:
    try:
        with tarfile.open(archive, "r:*") as tar:
            for member in tar.getmembers():
                if member.name.startswith("/") or "\\" in member.name or ".." in Path(member.name).parts:
                    raise BuildError(f"source archive member escapes root: {member.name}")
                if member.isdir():
                    (dest / member.name).mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise BuildError(f"source archive contains unsupported member: {member.name}")
                target = dest / member.name
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise BuildError(f"cannot read source archive member: {member.name}")
                target.write_bytes(source.read())
                os.chmod(target, member.mode & 0o777 or 0o644)
    except tarfile.TarError as exc:
        raise BuildError(f"invalid source tar archive: {exc}") from exc


def _git_head(path: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _git_clean(path: Path) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and not proc.stdout.strip()


def _find_archive(sources_dir: Path, url: str, expected_sha: str) -> Path:
    parsed = Path(urlparse(url).path)
    basename = parsed.name
    candidates = [
        sources_dir / basename,
        sources_dir / expected_sha,
        sources_dir / (expected_sha + parsed.suffix),
        sources_dir / "archive" / basename,
        sources_dir / "archive" / expected_sha,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise BuildError(
        f"verified upstream archive not found for {url!r}; expected one of "
        f"{[str(c) for c in candidates[:3]]} with sha256 {expected_sha}"
    )


def prepare_source(
    *,
    package_dir: Path,
    name: str,
    recipe: dict[str, Any],
    source_doc: dict[str, Any],
    work: Path,
    sources_dir: Path,
    source_dir: Path | None,
) -> Path:
    src = source_doc.get("source")
    if not isinstance(src, dict):
        raise BuildError("source.json missing source object")
    kind = src.get("kind")
    source_root = work / "source"
    source_root.mkdir(parents=True, exist_ok=True)

    if kind == "file":
        expected_sha = src.get("sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            raise BuildError("file source missing sha256")
        raw_file: Path | None = None
        if source_dir is not None:
            if source_dir.is_file():
                raw_file = source_dir
            else:
                raise BuildError("--source-dir for a file package must point to the file")
        else:
            raw_file = _find_archive(sources_dir, str(src.get("url", "")), expected_sha)
        actual_sha = _sha256_file(raw_file)
        if actual_sha != expected_sha:
            raise BuildError(
                f"source file digest mismatch for {name}: expected {expected_sha}, got {actual_sha}"
            )
        dest_name = Path(urlparse(str(src.get("url", ""))).path).name or raw_file.name
        shutil.copy2(raw_file, source_root / dest_name)
    elif kind == "archive":
        expected_sha = src.get("sha256")
        if not isinstance(expected_sha, str) or len(expected_sha) != 64:
            raise BuildError("archive source missing sha256")
        archive: Path | None = None
        if source_dir is not None:
            if source_dir.is_file():
                archive = source_dir
            else:
                raise BuildError("--source-dir for an archive package must point to the archive file")
        else:
            archive = _find_archive(sources_dir, str(src.get("url", "")), expected_sha)
        actual_sha = _sha256_file(archive)
        if actual_sha != expected_sha:
            raise BuildError(
                f"source archive digest mismatch for {name}: expected {expected_sha}, got {actual_sha}"
            )
        if zipfile.is_zipfile(archive):
            _safe_extract_zip(archive, source_root)
        else:
            _safe_extract_tar(archive, source_root)
    elif kind == "git":
        pinned = src.get("commit")
        if not isinstance(pinned, str) or len(pinned) != 40:
            raise BuildError("git source missing commit")
        candidate: Path | None = source_dir
        if candidate is None:
            for path in (sources_dir / "git" / name, sources_dir / name):
                if path.is_dir():
                    candidate = path
                    break
        if candidate is None or not candidate.is_dir():
            raise BuildError(
                f"verified git source tree not found for {name}; expected {sources_dir / 'git' / name} "
                f"or --source-dir with commit {pinned}"
            )
        head = _git_head(candidate)
        if head is None:
            raise BuildError(f"git source {candidate} has no git metadata; cannot verify commit {pinned}")
        if head != pinned:
            raise BuildError(f"git source commit mismatch for {name}: expected {pinned}, got {head}")
        if not _git_clean(candidate):
            raise BuildError(f"git source {candidate} has uncommitted changes; refusing to build")
        shutil.copytree(candidate, source_root, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))
    else:
        raise BuildError(f"unsupported source kind {kind!r}")

    # Apply recipe patches in declared order to the private source copy.
    for item in recipe.get("patches", []):
        rel = item["file"]
        patch_path = package_dir / rel
        expected = item["sha256"]
        actual = _sha256_file(patch_path)
        if actual != expected:
            raise BuildError(f"patch digest mismatch for {rel}: expected {expected}, got {actual}")
        _run(
            ["patch", "--batch", "--forward", "-p1", "-d", str(source_root), "-i", str(patch_path)],
            what=f"apply patch {rel}",
        )

    if kind == "git":
        src_dir = source_root / "src"
        return src_dir if src_dir.is_dir() else source_root
    entries = sorted(p for p in source_root.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return source_root


# ── Build / staging / candidate ────────────────────────────────────────────

def _make_env() -> dict[str, str]:
    allowed = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.setdefault("PATH", "/usr/bin:/bin")
    return env


def _build_output_archive(files: list[tuple[str, bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data, mode in sorted(files, key=lambda item: item[0]):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = 0
            info.mode = mode
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _output_archive_digest(files: list[tuple[str, bytes, int]]) -> str:
    return _sha256_bytes(_build_output_archive(files))


def resolve_target_deps(
    recipe: dict[str, Any],
    profile: str,
    *,
    dep_lock_path: Path | None = None,
) -> list[dict[str, str]]:
    """Resolve locked target dependencies for ``profile``."""
    raw_deps = recipe.get("target_deps") or {}
    overrides: dict[str, Any] = {}
    if dep_lock_path is not None:
        overrides = _read_json(dep_lock_path, "dep-lock")
        if not isinstance(overrides, dict):
            raise BuildError("dep-lock must be a JSON object")

    resolved: list[dict[str, str]] = []
    for dep_name in sorted(raw_deps):
        spec = raw_deps[dep_name]
        package = spec["package"]
        if dep_name in overrides:
            ov = overrides[dep_name]
            if isinstance(ov, str):
                digest = ov
            elif isinstance(ov, dict):
                digest = ov.get("digest", "")
                if "package" in ov:
                    package = ov["package"]
            else:
                raise BuildError(f"invalid dep-lock entry for {dep_name!r}")
        else:
            digests = spec.get("digests") or {}
            if profile not in digests:
                raise BuildError(
                    f"target dependency {dep_name!r} has no locked digest for profile {profile!r}"
                )
            digest = digests[profile]
        if not isinstance(digest, str) or len(digest) != 64:
            raise BuildError(f"target dependency {dep_name!r} has invalid sha256 digest {digest!r}")
        resolved.append({"name": dep_name, "package": package, "digest": digest})
    return resolved


def _load_dep_tar_from_candidate(
    cand_dir: Path,
    *,
    dep_name: str,
    sdk: dict[str, Any],
    expected_digest: str,
) -> bytes:
    cand = _read_json(cand_dir / "candidate.json", f"dependency candidate {dep_name}")
    if not isinstance(cand, dict):
        raise BuildError(f"dependency {dep_name!r}: candidate.json must be an object")
    if cand.get("target") != sdk["target"] or cand.get("abi") != sdk["abi"]:
        raise BuildError(
            f"wrong architecture dependency {dep_name!r}: candidate is "
            f"{cand.get('target')}/{cand.get('abi')}, expected {sdk['target']}/{sdk['abi']}"
        )
    outputs = cand.get("outputs") or {}
    if dep_name not in outputs:
        raise BuildError(f"dependency candidate {cand_dir} does not contain output {dep_name!r}")
    out_spec = outputs[dep_name]
    if out_spec.get("domain", "target") not in ("target", "noarch"):
        raise BuildError(
            f"wrong domain for target dependency {dep_name!r}: got {out_spec.get('domain')!r}"
        )
    declared_digest = out_spec.get("digest")
    if declared_digest != expected_digest:
        raise BuildError(
            f"dependency digest mismatch for {dep_name!r}: "
            f"candidate declares {declared_digest}, locked {expected_digest}"
        )
    staging = cand_dir / "staging"
    tar_inputs: list[tuple[str, bytes, int]] = []
    for file_spec in out_spec.get("files") or []:
        stage_rel = file_spec.get("stage")
        dest = file_spec.get("path")
        if not isinstance(stage_rel, str) or not isinstance(dest, str) or not dest.startswith("/") or ".." in Path(dest).parts:
            raise BuildError(f"invalid file entry in dependency {dep_name!r}")
        src_path = staging / stage_rel
        if not src_path.is_file():
            raise BuildError(f"missing staged file {src_path} for dependency {dep_name!r}")
        data = src_path.read_bytes()
        if _sha256_bytes(data) != file_spec.get("sha256"):
            raise BuildError(f"staged file digest mismatch for {dep_name!r}:{dest}")
        mode = int(file_spec.get("mode", "0644"), 8)
        tar_inputs.append((dest.lstrip("/"), data, mode))
    tar_bytes = _build_output_archive(tar_inputs)
    actual_digest = _sha256_bytes(tar_bytes)
    if actual_digest != expected_digest:
        raise BuildError(
            f"dependency archive digest mismatch for {dep_name!r}: "
            f"computed {actual_digest}, locked {expected_digest}"
        )
    return tar_bytes


def _find_dep_tar(
    dep: dict[str, str],
    *,
    sdk: dict[str, Any],
    deps_dirs: list[Path],
) -> bytes:
    dep_name = dep["name"]
    package = dep["package"]
    expected_digest = dep["digest"]
    for base in deps_dirs:
        cand_candidates = [base / package, base]
        for cand_dir in cand_candidates:
            if (cand_dir / "candidate.json").is_file():
                cand = _read_json(cand_dir / "candidate.json", f"dependency candidate {dep_name}")
                if isinstance(cand, dict) and dep_name in (cand.get("outputs") or {}):
                    return _load_dep_tar_from_candidate(
                        cand_dir,
                        dep_name=dep_name,
                        sdk=sdk,
                        expected_digest=expected_digest,
                    )
        for obj_path in (base / "objects" / "sha256" / expected_digest, base / expected_digest):
            if obj_path.is_file():
                tar_bytes = obj_path.read_bytes()
                actual_digest = _sha256_bytes(tar_bytes)
                if actual_digest != expected_digest:
                    raise BuildError(
                        f"dependency object digest mismatch for {dep_name!r}: "
                        f"got {actual_digest}, locked {expected_digest}"
                    )
                return tar_bytes
    raise BuildError(
        f"missing target dependency {dep_name!r} (package={package}, digest={expected_digest})"
    )


def _extract_dep_tar(
    tar_bytes: bytes,
    deps_root: Path,
    *,
    dep_name: str,
    target_machine: int,
    host_machine: int,
) -> None:
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
            for member in tar.getmembers():
                if not member.isfile():
                    raise BuildError(
                        f"dependency {dep_name!r} contains non-regular member: {member.name}"
                    )
                if member.name.startswith("/") or "\\" in member.name or ".." in Path(member.name).parts:
                    raise BuildError(
                        f"dependency {dep_name!r} member escapes root: {member.name}"
                    )
                source = tar.extractfile(member)
                if source is None:
                    raise BuildError(f"cannot read member {member.name} from dependency {dep_name!r}")
                data = source.read()
                validate_output_data(
                    data,
                    domain="target",
                    target_machine=target_machine,
                    host_machine=host_machine,
                    what=f"dependency {dep_name}:{member.name}",
                )
                dest = deps_root / member.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                os.chmod(dest, member.mode & 0o777 or 0o644)
    except tarfile.TarError as exc:
        raise BuildError(f"invalid dependency archive for {dep_name!r}: {exc}") from exc


def materialize_target_deps(
    *,
    recipe: dict[str, Any],
    sdk: dict[str, Any],
    deps_root: Path,
    deps_dirs: list[Path],
    target_machine: int,
    host_machine: int,
    dep_lock_path: Path | None = None,
) -> dict[str, str]:
    deps_root.mkdir(parents=True, exist_ok=True)
    resolved = resolve_target_deps(recipe, sdk["profile"], dep_lock_path=dep_lock_path)
    dep_digests: dict[str, str] = {}
    for dep in resolved:
        tar_bytes = _find_dep_tar(dep, sdk=sdk, deps_dirs=deps_dirs)
        _extract_dep_tar(
            tar_bytes,
            deps_root,
            dep_name=dep["name"],
            target_machine=target_machine,
            host_machine=host_machine,
        )
        dep_digests[dep["name"]] = dep["digest"]
    return dep_digests


def build_candidate(args: argparse.Namespace) -> dict[str, Any]:
    package_dir, recipe, source_doc = load_recipe(Path(args.packages_root).resolve(), args.package)
    sdk = load_sdk(Path(args.sdk))
    arch = ARCHES[sdk["target"]]

    output_dir = (
        Path(args.output_dir).resolve()
        if args.output_dir
        else (ROOT / "build" / "candidates" / sdk["profile"] / args.package).resolve()
    )
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    temp_work = Path(tempfile.mkdtemp(prefix=f".{args.package}.work.", dir=output_dir.parent))
    temp_final = Path(tempfile.mkdtemp(prefix=f".{args.package}.candidate.", dir=output_dir.parent))
    try:
        sdk_root = extract_sdk(sdk, temp_work / "sdk")
        cc, ar = resolve_toolchain(sdk, args.cc, args.ar)
        host_machine = _host_machine()
        deps_dirs = [Path(p).resolve() for p in (getattr(args, "deps_dir", None) or [])]
        dep_lock_path = Path(args.dep_lock).resolve() if getattr(args, "dep_lock", None) else None
        deps_root = temp_work / "deps"
        dep_digests = materialize_target_deps(
            recipe=recipe,
            sdk=sdk,
            deps_root=deps_root,
            deps_dirs=deps_dirs,
            target_machine=arch["elf_machine"],
            host_machine=host_machine,
            dep_lock_path=dep_lock_path,
        )
        has_host_output = any(
            spec.get("domain", "target") == "host" for spec in recipe["outputs"]
        )
        if has_host_output:
            host_cc, host_ar = resolve_host_toolchain(args)
        else:
            host_cc = getattr(args, "host_cc", None) or os.environ.get("HOST_CC") or "cc"
            host_ar = getattr(args, "host_ar", None) or os.environ.get("HOST_AR") or "ar"
        sources_dir = Path(args.sources_dir).resolve() if args.sources_dir else ROOT / "build" / "sources"
        source_dir = Path(args.source_dir).resolve() if args.source_dir else None
        src_dir = prepare_source(
            package_dir=package_dir,
            name=args.package,
            recipe=recipe,
            source_doc=source_doc,
            work=temp_work,
            sources_dir=sources_dir,
            source_dir=source_dir,
        )
        out_dir = temp_work / "out"
        out_dir.mkdir(parents=True, exist_ok=True)

        env = _make_env()
        make_cmd = [
            "make",
            "--no-print-directory",
            f"-j{max(1, os.cpu_count() or 1)}",
            "-f",
            str(package_dir / "build.mk"),
            f"SDK_ROOT={sdk_root}",
            f"DEPS_ROOT={deps_root}",
            f"SRC_DIR={src_dir}",
            f"OUT_DIR={out_dir}",
            f"CC={cc}",
            f"AR={ar}",
            f"HOST_CC={host_cc}",
            f"HOST_AR={host_ar}",
            f"TARGET={sdk['target']}",
            f"ARCH_FLAGS={arch['flags']}",
            f"PKG_NAME={args.package}",
        ]
        # Build outputs in declared order (e.g. sqlite3-dev before sqlite3).
        for spec in recipe["outputs"]:
            _run([*make_cmd, spec["name"]], cwd=temp_work, env=env, what=f"make output {spec['name']}")
            for file_spec in spec["files"]:
                built = out_dir / file_spec["from"]
                if not built.is_file():
                    raise BuildError(
                        f"output {spec['name']} did not produce declared file {file_spec['from']}"
                    )

        staging = temp_final / "staging"
        staging.mkdir(parents=True, exist_ok=True)
        outputs_manifest: dict[str, Any] = {}
        for spec in recipe["outputs"]:
            out_name = spec["name"]
            staged_files: list[dict[str, Any]] = []
            tar_inputs: list[tuple[str, bytes, int]] = []
            for file_spec in spec["files"]:
                dest = file_spec["path"]
                if not isinstance(dest, str) or not dest.startswith("/") or ".." in Path(dest).parts:
                    raise BuildError(f"invalid declared destination path: {dest!r}")
                mode_str = file_spec.get("mode", "0644")
                try:
                    mode = int(mode_str, 8)
                except (TypeError, ValueError) as exc:
                    raise BuildError(f"invalid file mode {mode_str!r} for {dest}") from exc
                built = out_dir / file_spec["from"]
                data = built.read_bytes()
                domain = spec.get("domain", "target")
                validate_output_data(
                    data,
                    domain=domain,
                    target_machine=arch["elf_machine"],
                    host_machine=host_machine,
                    what=f"output {out_name}:{dest}",
                )
                rel_dest = dest.lstrip("/")
                stage_rel = f"{out_name}/{rel_dest}"
                target = staging / stage_rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                os.chmod(target, mode)
                tar_inputs.append((rel_dest, data, mode))
                staged_files.append(
                    {
                        "path": dest,
                        "stage": stage_rel,
                        "sha256": _sha256_bytes(data),
                        "size": len(data),
                        "mode": f"{mode:04o}",
                    }
                )
            digest = _output_archive_digest(tar_inputs)
            outputs_manifest[out_name] = {
                "target": spec.get("target"),
                "domain": spec.get("domain", "target"),
                "requires": list(spec.get("requires", [])),
                "digest": digest,
                "files": staged_files,
            }

        try:
            recipe_commit = subprocess.run(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise BuildError("cannot determine recipe repository commit (independent build needs git metadata)") from exc
        try:
            recipe_digest = export_mod.export_digest(package_dir)
        except export_mod.ExportError as exc:
            raise BuildError(f"cannot digest recipe {args.package}: {exc}") from exc

        candidate = {
            "format": 1,
            "name": recipe["name"],
            "version": recipe["version"],
            "revision": recipe["revision"],
            "recipe_commit": recipe_commit,
            "recipe_digest": recipe_digest,
            "source": source_doc["source"],
            "patches": recipe.get("patches", []),
            "build_requires": recipe.get("build_requires", []),
            "sdk": {
                "profile": sdk["profile"],
                "target": sdk["target"],
                "abi": sdk["abi"],
                "toolchain": sdk["toolchain"],
                "archive_sha256": sdk["archive_sha256"],
            },
            "target": sdk["target"],
            "abi": sdk["abi"],
            "arch": arch["arch"],
            "toolchain": sdk["toolchain"],
            "outputs": outputs_manifest,
        }
        if dep_digests:
            candidate["dep_digests"] = dep_digests
        (temp_final / "candidate.json").write_text(
            json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        if output_dir.exists():
            shutil.rmtree(output_dir)
        os.replace(temp_final, output_dir)
        return {"candidate": candidate, "output_dir": str(output_dir)}
    finally:
        shutil.rmtree(temp_work, ignore_errors=True)
        if temp_final.exists():
            shutil.rmtree(temp_final, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", required=True, type=Path)
    parser.add_argument("--package", required=True)
    parser.add_argument("--packages-root", type=Path, default=ROOT / "packages")
    parser.add_argument("--sources-dir", type=Path, default=None)
    parser.add_argument("--source-dir", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--cc", default=None)
    parser.add_argument("--ar", default=None)
    parser.add_argument("--host-cc", default=None)
    parser.add_argument("--host-ar", default=None)
    parser.add_argument("--deps-dir", action="append", default=[], type=Path)
    parser.add_argument("--dep-lock", default=None, type=Path)
    args = parser.parse_args(argv)
    try:
        result = build_candidate(args)
    except (BuildError, export_mod.ExportError, OSError) as exc:
        print(f"build: ERROR: {exc}", file=sys.stderr)
        return 1
    candidate = result["candidate"]
    print(
        f"build: {candidate['name']} {candidate['version']} rev {candidate['revision']} "
        f"target={candidate['target']} -> {result['output_dir']}"
    )
    for name, out in candidate["outputs"].items():
        print(f"  output {name} digest={out['digest']} files={len(out['files'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Build and verify the curated public-review repository tree.

The source checkout remains untouched. The destination must be absent or
empty, which makes the operation reversible and prevents accidental mixing
with historical files or another repository.
"""

from __future__ import annotations

import argparse
import ctypes
import datetime as dt
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "configs/public_repository_manifest.json"
MAX_RETAINED_VERIFICATION_STAGES = 2

sys.path.insert(0, str(ROOT / "src"))
from agronomy_agent.publication_privacy import require_public_paths


def _try_clone(source: Path, target: Path) -> bool:
    """APFS clones share immutable extents, never a writable inode."""
    if sys.platform != "darwin":
        return False
    try:
        clone = ctypes.CDLL(None, use_errno=True).clonefile
        clone.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int]
        clone.restype = ctypes.c_int
        return clone(os.fsencode(source), os.fsencode(target), 0) == 0
    except (AttributeError, OSError):
        return False


def _copy_independent(source: Path, target: Path) -> None:
    # clonefile falls back on other filesystems/platforms. Both paths produce
    # independently writable files; the package inventory still hashes bytes.
    if _try_clone(source, target):
        shutil.copystat(source, target)
    else:
        shutil.copy2(source, target)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _relative(path: Path) -> str:
    return path.resolve().relative_to(ROOT.resolve()).as_posix()


def _excluded(relative: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(relative, pattern) for pattern in patterns)


def _contains_literal(path: Path, literal: str) -> bool:
    return bool(_find_literals(path, [literal]))


def _find_literals(path: Path, literals: list[str]) -> list[str]:
    needles = [(lit, lit.encode("utf-8")) for lit in literals if lit]
    if not needles:
        return []
    max_overlap = max(len(needle) for _, needle in needles) - 1
    found: set[str] = set()
    overlap = b""
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            value = overlap + block
            for lit, needle in needles:
                if lit not in found and needle in value:
                    found.add(lit)
            if len(found) == len(needles):
                break
            overlap = value[-max_overlap:] if max_overlap > 0 else b""
    return [lit for lit, _ in needles if lit in found]


def _build_timestamp() -> str:
    source_epoch = os.getenv("SOURCE_DATE_EPOCH")
    value = (
        dt.datetime.fromtimestamp(int(source_epoch), tz=dt.UTC)
        if source_epoch
        else dt.datetime.now(dt.UTC)
    )
    return value.replace(microsecond=0).isoformat()


def _collect(manifest: dict[str, Any]) -> list[Path]:
    exclusions = [str(value) for value in manifest.get("exclude_globs") or []]
    files: set[Path] = set()
    for value in manifest.get("paths") or []:
        path = (ROOT / str(value)).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"public repository input is missing: {value}")
        files.add(path)
    for value in manifest.get("trees") or []:
        tree = (ROOT / str(value)).resolve()
        if not tree.is_dir():
            raise FileNotFoundError(f"public repository tree is missing: {value}")
        for path in tree.rglob("*"):
            if path.is_file() and not path.is_symlink():
                relative = _relative(path)
                if not _excluded(relative, exclusions):
                    files.add(path.resolve())
    for pattern in manifest.get("globs") or []:
        matched = [path.resolve() for path in ROOT.glob(str(pattern)) if path.is_file()]
        if not matched:
            raise FileNotFoundError(f"public repository glob matched no files: {pattern}")
        files.update(matched)
    return sorted(files, key=_relative)


def _validate_scope(files: list[Path], manifest: dict[str, Any]) -> None:
    maximum = int(manifest.get("maximum_file_bytes") or 99_000_000)
    total_budget = manifest.get("maximum_total_bytes")
    if total_budget is not None and (type(total_budget) is not int or total_budget < 0):
        raise ValueError("maximum_total_bytes must be a non-negative integer")
    forbidden = [str(value) for value in manifest.get("forbidden_release_prefixes") or []]
    exceptions = [str(value) for value in manifest.get("allowed_forbidden_prefix_exceptions") or []]
    prefix_budgets = manifest.get("maximum_prefix_bytes") or {}
    if not isinstance(prefix_budgets, dict):
        raise ValueError("maximum_prefix_bytes must be an object when provided")
    normalized_prefix_budgets: dict[str, int] = {}
    for prefix, value in prefix_budgets.items():
        prefix_text = str(prefix)
        if not prefix_text or Path(prefix_text).is_absolute() or ".." in Path(prefix_text).parts:
            raise ValueError(f"unsafe maximum_prefix_bytes key: {prefix!r}")
        try:
            budget = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"maximum_prefix_bytes value must be an integer for {prefix_text}") from exc
        if budget < 0:
            raise ValueError(f"maximum_prefix_bytes value must be non-negative for {prefix_text}")
        normalized_prefix_budgets[prefix_text] = budget
    require_public_paths(files, root=ROOT)
    errors: list[str] = []
    if total_budget is not None:
        total_bytes = sum(path.stat().st_size for path in files)
        if total_bytes > total_budget:
            errors.append(f"total_oversized:{total_bytes}:{total_budget}")
    forbidden_literals = [
        str(value) for value in manifest.get("forbidden_content_literals") or []
    ]
    forbidden_content_exceptions = {
        str(value) for value in manifest.get("allowed_forbidden_content_paths") or []
    }
    prefix_bytes = {prefix: 0 for prefix in normalized_prefix_budgets}
    literal_targets: list[tuple[Path, str]] = []
    for path in files:
        relative = _relative(path)
        size = path.stat().st_size
        if size > maximum:
            errors.append(f"oversized:{relative}:{size}")
        for prefix in prefix_bytes:
            if relative.startswith(prefix):
                prefix_bytes[prefix] += size
        for prefix in forbidden:
            if relative.startswith(prefix) and not any(relative.startswith(value) for value in exceptions):
                errors.append(f"forbidden_prefix:{relative}")
        if relative not in forbidden_content_exceptions and forbidden_literals:
            literal_targets.append((path, relative))
    if literal_targets:
        from concurrent.futures import ThreadPoolExecutor

        def _scan_one(item: tuple[Path, str]) -> list[str]:
            p, rel = item
            return [f"forbidden_content:{rel}:{lit}" for lit in _find_literals(p, forbidden_literals)]

        if len(literal_targets) <= 4:
            for item in literal_targets:
                errors.extend(_scan_one(item))
        else:
            with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
                for found_errors in pool.map(_scan_one, literal_targets):
                    errors.extend(found_errors)
    for prefix, total_bytes in prefix_bytes.items():
        if total_bytes > normalized_prefix_budgets[prefix]:
            errors.append(
                f"prefix_oversized:{prefix}:{total_bytes}:{normalized_prefix_budgets[prefix]}"
            )
    if errors:
        raise ValueError("invalid public repository scope: " + ", ".join(errors[:20]))


def _regenerate_runtime_manifest(destination: Path) -> None:
    """Bind the generated manifest to the curated tree, not the source checkout."""

    builder_path = destination / "scripts/build_edge_runtime_manifest.py"
    if not builder_path.is_file():
        return
    destination_src = str(destination / "src")
    inserted_path = destination_src not in sys.path
    previous_bytecode_policy = sys.dont_write_bytecode
    if inserted_path:
        sys.path.insert(0, destination_src)
    # This import runs against a generated release tree.  Suppressing bytecode
    # prevents the verifier itself from adding unreceipted ``__pycache__``
    # files to that tree.
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(
            "_public_edge_runtime_manifest_builder",
            builder_path,
        )
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load runtime manifest builder: {builder_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        runtime_manifest = module.build_manifest(destination)
    finally:
        sys.dont_write_bytecode = previous_bytecode_policy
        if inserted_path:
            sys.path.remove(destination_src)
    output = destination / "container/runtime_manifest.json"
    output.write_text(json.dumps(runtime_manifest, indent=2) + "\n", encoding="utf-8")


def _validate_destination_inventory(destination: Path, expected: set[str]) -> None:
    """Fail closed if release generation creates files outside the receipt."""

    actual = {
        path.relative_to(destination).as_posix()
        for path in destination.rglob("*")
        if path.is_file() and not path.is_symlink()
    }
    unexpected = sorted(actual - expected)
    missing = sorted(expected - actual)
    if unexpected or missing:
        raise RuntimeError(
            "public release inventory drifted before receipt generation: "
            f"unexpected={unexpected[:20]}, missing={missing[:20]}"
        )


def build(destination: Path, manifest_path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "open_agronomy_agent.public_repository_manifest.v1":
        raise ValueError("unsupported public repository manifest schema")
    destination = destination.resolve()
    if destination == ROOT.resolve() or ROOT.resolve().is_relative_to(destination):
        raise ValueError("destination must not contain the source repository")
    if destination.exists() and any(destination.iterdir()):
        raise ValueError(f"destination must be absent or empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    files = _collect(manifest)
    _validate_scope(files, manifest)

    for source in files:
        relative = _relative(source)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        _copy_independent(source, target)
    _regenerate_runtime_manifest(destination)
    _validate_destination_inventory(destination, {_relative(source) for source in files})

    require_public_paths([destination / _relative(source) for source in files], root=destination)
    rel_targets = [(_relative(source), destination / _relative(source)) for source in files]
    if len(rel_targets) <= 4:
        records = [
            {"path": rel, "bytes": target.stat().st_size, "sha256": _sha256(target)}
            for rel, target in rel_targets
        ]
    else:
        from concurrent.futures import ThreadPoolExecutor

        def _record_one(item: tuple[str, Path]) -> dict[str, Any]:
            rel, target = item
            return {"path": rel, "bytes": target.stat().st_size, "sha256": _sha256(target)}

        with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
            records = list(pool.map(_record_one, rel_targets))
    total_bytes = sum(int(row["bytes"]) for row in records)

    receipt = {
        "schema_version": "open_agronomy_agent.public_repository_receipt.v1",
        "release_id": manifest["release_id"],
        "built_at": _build_timestamp(),
        "manifest_path": _relative(manifest_path),
        "manifest_sha256": _sha256(manifest_path),
        "file_count": len(records),
        "total_bytes": total_bytes,
        "files": records,
    }
    receipt_path = destination / "PUBLIC_RELEASE_RECEIPT.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    receipt["receipt_sha256"] = _sha256(receipt_path)
    return receipt


def check_scope(manifest_path: Path = DEFAULT_MANIFEST) -> dict[str, Any]:
    """Validate and hash the source selection without creating a package tree."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != "open_agronomy_agent.public_repository_manifest.v1":
        raise ValueError("unsupported public repository manifest schema")
    files = _collect(manifest)
    _validate_scope(files, manifest)
    records = [{"path": _relative(path), "bytes": path.stat().st_size,
                "sha256": _sha256(path)} for path in files]
    return {"schema_version": "open_agronomy_agent.public_repository_scope_check.v1",
            "release_id": manifest["release_id"], "status": "pass",
            "materialized": False, "manifest_sha256": _sha256(manifest_path),
            "file_count": len(records), "total_bytes": sum(row["bytes"] for row in records),
            "files": records}


def verify(manifest_path: Path, receipt_path: Path) -> dict[str, Any]:
    """Retire a successful owned stage; retain failures for bounded inspection."""
    if receipt_path.exists() or receipt_path.is_symlink():
        raise FileExistsError("verification receipt must be new")
    scope = check_scope(manifest_path)
    stage_root = ROOT / "outputs/public-repository-verification"
    if stage_root.resolve() != stage_root.absolute():
        raise ValueError("verification stage root must not contain symlinks")
    if receipt_path.resolve().is_relative_to(stage_root):
        raise ValueError("verification receipt must be outside the stage root")
    stage_root.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(stage_root / ".verification.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another public package verification is active") from error
        if receipt_path.exists() or receipt_path.is_symlink():
            raise FileExistsError("verification receipt must be new")
        if len(list(stage_root.glob("stage-*"))) >= MAX_RETAINED_VERIFICATION_STAGES:
            raise ValueError("retained verification stage limit reached; inspect existing stages")
        # Admit the ordinary-copy fallback on the staging volume. This is not
        # a reservation against other applications using the same volume.
        if shutil.disk_usage(stage_root).free < scope["total_bytes"] + 1024 ** 3:
            raise ValueError("verification requires package bytes plus a 1 GiB free floor")
        return _verify_stage(stage_root, manifest_path, receipt_path, scope)


def _verify_stage(
    stage_root: Path, manifest_path: Path, receipt_path: Path, scope: dict[str, Any],
) -> dict[str, Any]:
    stage = Path(tempfile.mkdtemp(prefix="stage-", dir=stage_root))
    receipt = {"schema_version": "open_agronomy_agent.public_repository_verification.v1",
               "stage_path": str(stage), "manifest_sha256": scope["manifest_sha256"]}
    try:
        built = build(stage, manifest_path)
        if built["manifest_sha256"] != scope["manifest_sha256"] or any(
            _sha256(ROOT / row["path"]) != row["sha256"] for row in scope["files"]
        ):
            raise ValueError("public source changed during materialization")
        selected = {row["path"] for row in scope["files"]}
        derived = {"container/runtime_manifest.json"} if "scripts/build_edge_runtime_manifest.py" in selected else set()
        _validate_destination_inventory(stage, selected | {"PUBLIC_RELEASE_RECEIPT.json"})
        for row in scope["files"]:
            if row["path"] not in derived and _sha256(stage / row["path"]) != row["sha256"]:
                raise ValueError("materialized file differs from pinned public source")
        for row in built["files"]:
            if _sha256(stage / row["path"]) != row["sha256"]:
                raise ValueError("materialized package changed during verification")
        if _sha256(stage / "PUBLIC_RELEASE_RECEIPT.json") != built["receipt_sha256"]:
            raise ValueError("materialized package receipt changed during verification")
        receipt.update(status="pass", stage_state="retired", package=built,
                       derived_paths=sorted(derived & selected))
        shutil.rmtree(stage)  # Only the fresh stage owned by this invocation.
    except BaseException as error:
        receipt.update(status="failed", stage_state="retained", error_type=type(error).__name__)
        try:
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            with receipt_path.open("x", encoding="utf-8") as handle:
                json.dump(receipt, handle, indent=2); handle.write("\n")
        except OSError as receipt_error:
            error.add_note(f"Could not write verification receipt: {receipt_error}; stage: {stage}")
        raise
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with receipt_path.open("x", encoding="utf-8") as handle:
        json.dump(receipt, handle, indent=2); handle.write("\n")
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--destination", type=Path)
    mode.add_argument("--check", action="store_true", help="Validate/hash public source selection without materialization.")
    mode.add_argument("--verify", action="store_true", help="Verify an owned temporary stage, retiring success and retaining failure.")
    parser.add_argument("--receipt", type=Path, help="New receipt path, required for --verify.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--print-files", action="store_true")
    args = parser.parse_args()
    if args.verify and args.receipt is None:
        parser.error("--verify requires --receipt")
    if args.receipt and not args.verify:
        parser.error("--receipt is supported only with --verify")
    receipt = (verify(args.manifest.resolve(), args.receipt.resolve()) if args.verify else
               check_scope(args.manifest.resolve()) if args.check else
               build(args.destination, args.manifest.resolve()))
    output = receipt if args.print_files else {
        key: value for key, value in receipt.items() if key != "files"
    }
    print(json.dumps(output, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

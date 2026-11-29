"""Archive packaging and hardened restore orchestration for local workspace backups."""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from agronomy_agent.server.storage.backup import (
    DB_SNAPSHOT_NAME,
    create_backup,
    restore_backup,
    validate_backup,
)

WORKSPACE_RESTORE_RECEIPT_SCHEMA = "open_agronomy_agent.workspace_restore_receipt.v1"
MAX_WORKSPACE_BACKUP_UPLOAD_BYTES = 256 * 1024 * 1024  # 256 MiB
MAX_WORKSPACE_BACKUP_UNCOMPRESSED_BYTES = 512 * 1024 * 1024  # 512 MiB
MAX_WORKSPACE_BACKUP_ENTRIES = 10_000
_CHUNK_BYTES = 64 * 1024


class WorkspaceBackupError(ValueError):
    """Fail-closed validation error for workspace backup or restore operations."""

    def __init__(self, message: str, *, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


def create_workspace_backup_zip(
    *,
    store: Any,
    db_path: Path,
    artifact_root: Path,
) -> tuple[Path, Path, str]:
    """Create a verified local backup archive in a temporary staging directory.

    Returns ``(staging_dir, zip_path, download_filename)``. Caller owns cleanup
    of ``staging_dir`` (typically via ``BackgroundTasks`` after streaming).
    """
    artifact_root.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix="open-agronomy-backup-"))
    try:
        backup_root = staging_dir / "stage"
        backup_root.mkdir(mode=0o700)
        timestamp = dt.datetime.now(dt.UTC).strftime("%Y%m%d-%H%M%S")
        filename = f"open-agronomy-backup-{timestamp}.zip"
        backup_result = store.run_under_lock(
            lambda: create_backup(
                db_path=db_path,
                artifact_root=artifact_root,
                backup_root=backup_root,
                backup_id=f"workspace-{timestamp}",
            )
        )
        zip_path = staging_dir / filename
        _zip_directory(backup_result.backup_dir, zip_path)
        zip_path.chmod(0o600)
        return staging_dir, zip_path, filename
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def restore_workspace_backup_zip(
    *,
    store: Any,
    db_path: Path,
    artifact_root: Path,
    zip_path: Path,
    max_uncompressed_bytes: int | None = None,
    max_entries: int | None = None,
) -> dict[str, Any]:
    """Validate and atomically restore a backup ``.zip`` into the live workspace."""
    resolved_max_bytes = (
        MAX_WORKSPACE_BACKUP_UNCOMPRESSED_BYTES if max_uncompressed_bytes is None else max_uncompressed_bytes
    )
    resolved_max_entries = MAX_WORKSPACE_BACKUP_ENTRIES if max_entries is None else max_entries
    with tempfile.TemporaryDirectory(prefix="open-agronomy-restore-") as tmp_root_str:
        tmp_root = Path(tmp_root_str).resolve()
        extract_root = tmp_root / "extracted"
        extract_root.mkdir(mode=0o700)
        _safe_extract_zip(
            zip_path,
            extract_root,
            max_uncompressed_bytes=resolved_max_bytes,
            max_entries=resolved_max_entries,
        )
        try:
            manifest = validate_backup(extract_root)
        except (FileNotFoundError, ValueError, KeyError, OSError) as exc:
            raise WorkspaceBackupError(f"Invalid workspace backup archive: {exc}", status_code=422) from exc

        _verify_sqlite_snapshot(extract_root / DB_SNAPSHOT_NAME)

        artifact_root.mkdir(parents=True, exist_ok=True)
        try:
            receipt = store.replace_database_and_reconnect(
                lambda: restore_backup(
                    backup_dir=extract_root,
                    target_db_path=db_path,
                    target_artifact_root=artifact_root,
                    overwrite=True,
                )
            )
        except (FileNotFoundError, FileExistsError, ValueError, KeyError, sqlite3.Error) as exc:
            raise WorkspaceBackupError(f"Workspace restore failed validation: {exc}", status_code=422) from exc

        counts = _workspace_counts(store)
        return {
            "schema_version": WORKSPACE_RESTORE_RECEIPT_SCHEMA,
            "restored": True,
            "backup_id": manifest.get("backup_id"),
            "backup_created_at_unix": manifest.get("created_at_unix"),
            "counts": counts,
            "restore_transform": receipt.get("restore_transform"),
        }


def _zip_directory(source_dir: Path, zip_path: Path) -> None:
    source_dir = source_dir.resolve()
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(source_dir.rglob("*")):
            if path.is_symlink():
                raise WorkspaceBackupError(f"Symlinks are not permitted in workspace backups: {path.name}")
            rel = path.relative_to(source_dir).as_posix()
            if path.is_dir():
                dir_info = zipfile.ZipInfo(f"{rel}/")
                dir_info.external_attr = (stat.S_IFDIR | 0o700) << 16
                archive.writestr(dir_info, b"")
            elif path.is_file():
                archive.write(path, arcname=rel)


def _validate_zip_member_path(raw_name: str) -> tuple[Path, bool]:
    if not raw_name or "\x00" in raw_name:
        raise WorkspaceBackupError("Backup archive contains an empty or NUL path", status_code=400)
    normalized = raw_name.replace("\\", "/")
    is_dir = normalized.endswith("/")
    stripped = normalized.rstrip("/")
    if not stripped:
        raise WorkspaceBackupError("Backup archive contains a root path entry", status_code=400)
    if normalized.startswith("/") or stripped.startswith("/"):
        raise WorkspaceBackupError(f"Backup archive contains an absolute path: {raw_name}", status_code=400)
    parts = stripped.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkspaceBackupError(f"Backup archive contains an unsafe path: {raw_name}", status_code=400)
    if ":" in parts[0]:
        raise WorkspaceBackupError(f"Backup archive contains a drive-qualified path: {raw_name}", status_code=400)
    return Path(*parts), is_dir


def _safe_extract_zip(
    zip_path: Path,
    extract_root: Path,
    *,
    max_uncompressed_bytes: int,
    max_entries: int,
) -> None:
    extract_root = extract_root.resolve()
    try:
        archive = zipfile.ZipFile(zip_path, mode="r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise WorkspaceBackupError("Uploaded file is not a valid ZIP archive", status_code=400) from exc

    with archive:
        infos = archive.infolist()
        if not infos:
            raise WorkspaceBackupError("Backup archive is empty", status_code=400)
        if len(infos) > max_entries:
            raise WorkspaceBackupError("Backup archive exceeds maximum allowed file count", status_code=400)

        seen_paths: set[str] = set()
        declared_total = 0
        for info in infos:
            mode = stat.S_IFMT(info.external_attr >> 16)
            if mode == stat.S_IFLNK:
                raise WorkspaceBackupError(
                    f"Backup archive contains a forbidden symlink entry: {info.filename}",
                    status_code=400,
                )
            if mode not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise WorkspaceBackupError(
                    f"Backup archive contains an unsupported special file entry: {info.filename}",
                    status_code=400,
                )
            rel_path, is_dir = _validate_zip_member_path(info.filename)
            if is_dir and mode == stat.S_IFREG:
                raise WorkspaceBackupError(f"Malformed directory entry in backup archive: {info.filename}", status_code=400)
            key = rel_path.as_posix()
            if key in seen_paths:
                raise WorkspaceBackupError(f"Duplicate path in backup archive: {key}", status_code=400)
            seen_paths.add(key)
            if not is_dir:
                if info.file_size < 0:
                    raise WorkspaceBackupError("Backup archive contains a negative file size", status_code=400)
                declared_total += info.file_size
                if declared_total > max_uncompressed_bytes:
                    raise WorkspaceBackupError("Backup archive exceeds maximum uncompressed size", status_code=400)

        total_written = 0
        for info in infos:
            rel_path, is_dir = _validate_zip_member_path(info.filename)
            target = (extract_root / rel_path).resolve()
            if target != extract_root and extract_root not in target.parents:
                raise WorkspaceBackupError(
                    f"Backup archive entry escapes extraction directory: {info.filename}",
                    status_code=400,
                )
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            # Ensure no ancestor created inside extract_root is a symlink.
            for ancestor in (target, *target.parents):
                if ancestor == extract_root:
                    break
                if ancestor.is_symlink():
                    raise WorkspaceBackupError(
                        f"Symlink detected in extraction target: {info.filename}",
                        status_code=400,
                    )
            try:
                with archive.open(info, mode="r") as src, os.fdopen(
                    os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                    "wb",
                ) as dst:
                    while True:
                        chunk = src.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_uncompressed_bytes:
                            raise WorkspaceBackupError(
                                "Backup archive exceeds maximum uncompressed size during extraction",
                                status_code=400,
                            )
                        dst.write(chunk)
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                if isinstance(exc, WorkspaceBackupError):
                    raise
                raise WorkspaceBackupError(f"Backup archive could not be extracted safely: {exc}", status_code=400) from exc


def _verify_sqlite_snapshot(snapshot_path: Path) -> None:
    if not snapshot_path.is_file():
        raise WorkspaceBackupError("Backup archive is missing SQLite database snapshot", status_code=422)
    conn = sqlite3.connect(f"file:{snapshot_path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA quick_check(1)").fetchone()
        if not row or str(row[0]).lower() != "ok":
            raise WorkspaceBackupError("Backup SQLite snapshot failed integrity check", status_code=422)
    except sqlite3.Error as exc:
        raise WorkspaceBackupError(f"Backup SQLite snapshot is unreadable or corrupt: {exc}", status_code=422) from exc
    finally:
        conn.close()


def _workspace_counts(store: Any) -> dict[str, int]:
    counts = {"farms": 0, "fields": 0, "records": 0, "sessions": 0, "turns": 0}
    with store._cursor() as cursor:
        existing_tables = {
            row[0]
            for row in cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        queries = {
            "farms": ("farms", "SELECT COUNT(*) FROM farms WHERE archived = 0"),
            "fields": ("phase4_field_contexts", "SELECT COUNT(*) FROM phase4_field_contexts WHERE deleted_at IS NULL"),
            "records": ("phase4_field_events", "SELECT COUNT(*) FROM phase4_field_events"),
            "sessions": ("sessions", "SELECT COUNT(*) FROM sessions"),
            "turns": ("turns", "SELECT COUNT(*) FROM turns"),
        }
        for key, (table, sql) in queries.items():
            if table in existing_tables:
                row = cursor.execute(sql).fetchone()
                counts[key] = int(row[0]) if row else 0
    return counts

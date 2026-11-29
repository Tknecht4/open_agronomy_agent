"""Managed local installation, verification, and removal of offline spatial data packs.

Packs are installed into the per-user application data directory
(``<app_data_dir>/spatial-packs/<profile_id>``) rather than inside the Git
checkout or ephemeral ``outputs/`` directories, so verified packs persist across
code updates and cache cleanups.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import sys
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

from agronomy_agent.geospatial.source_integrity import local_layer_integrity
from agronomy_agent.paths import repo_path
from agronomy_agent.server.services import geospatial_service

_LOG = logging.getLogger(__name__)

SPATIAL_PACKS_SCHEMA_VERSION = "open_agronomy_agent.spatial_packs.v1"
PACK_MANIFEST_SCHEMA_VERSION = "open_agronomy_agent.offline_spatial_pack.v2"
INSTALL_RECEIPT_SCHEMA_VERSION = "open_agronomy_agent.offline_spatial_install_receipt.v1"
DEFAULT_PROFILE_MANIFEST = "data/manifests/offline_spatial_profiles_v1.json"

_PROFILE_METADATA: dict[str, dict[str, str]] = {
    "prairie-dss-v1": {
        "label": "Prairie Detailed Soil Survey (AB / SK / MB)",
        "description": (
            "Offline Alberta, Saskatchewan, and Manitoba Detailed Soil Survey (DSS v3) "
            "polygons for field soil-landscape context."
        ),
    },
    "field-location-v1": {
        "label": "Canada & U.S. Administrative Boundaries",
        "description": (
            "Offline Canadian provinces and municipalities, Alberta municipal districts, "
            "and U.S. states and counties for local field location lookup."
        ),
    },
    "canada-context-boundaries-v1": {
        "label": "Canadian Field-Context Boundaries",
        "description": (
            "Offline Statistics Canada provinces and territories, Census Agricultural Regions, "
            "and AAFC terrestrial ecoregions for regional map context."
        ),
    },
}

_FALLBACK_LAYER_LABELS: dict[str, str] = {
    "ca_statcan_2021_provinces_territories": "Statistics Canada Provinces and Territories (2021 Census)",
    "ca_statcan_2021_census_subdivisions": "Statistics Canada Census Subdivisions (2021 Census)",
    "ab_municipal_districts": "Alberta Municipal Districts and Counties",
    "us_tiger_2026_states": "U.S. Census TIGER States (2026)",
    "us_tiger_2026_counties": "U.S. Census TIGER Counties (2026)",
}


class SpatialPackError(RuntimeError):
    """Base error for spatial data pack management."""


class SpatialPackNotFoundError(SpatialPackError):
    """Requested spatial pack profile is not declared in the canonical catalog."""


class SpatialPackOfflineError(SpatialPackError):
    """Network download attempted while offline mode is active."""


class SpatialPackConflictError(SpatialPackError):
    """Concurrent or conflicting pack operation."""


class SpatialPackUnmanagedError(SpatialPackError):
    """Attempted to mutate a pack controlled by an external override path."""


class SpatialPackInstallError(SpatialPackError):
    """Operator-readable spatial pack installation failure."""


SetupCommandRunner = Callable[[list[str], dict[str, str]], subprocess.CompletedProcess[str]]


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _canonical_json_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _file_stat_identity(path: Path) -> tuple[Any, ...]:
    try:
        status = path.stat()
        return (str(path.resolve()), status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)
    except OSError:
        return (str(path), None)


def _display_safe_path(path: Path) -> str:
    """Format a local path with ``~`` when inside the user's home directory."""
    try:
        resolved = path.expanduser().resolve()
        home = Path.home().resolve()
        if resolved == home:
            return "~"
        if resolved.is_relative_to(home):
            return f"~/{resolved.relative_to(home).as_posix()}"
        return str(resolved)
    except OSError:
        return str(path)


def _nearest_existing_directory(path: Path) -> Path:
    candidate = path
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    if not candidate.is_dir():
        raise SpatialPackInstallError(f"Storage location parent is not a directory: {_display_safe_path(path)}")
    return candidate


def _is_within(child: Path, parent: Path) -> bool:
    try:
        return child.expanduser().resolve().is_relative_to(parent.expanduser().resolve())
    except OSError:
        return False


def _default_command_runner(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _extract_setup_error(completed: subprocess.CompletedProcess[str]) -> str:
    for stream in (completed.stdout, completed.stderr):
        text = (stream or "").strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
            if isinstance(payload, dict) and payload.get("error"):
                return str(payload["error"])
        except json.JSONDecodeError:
            pass
    stderr = (completed.stderr or "").strip()
    if stderr:
        return stderr.splitlines()[-1][:300]
    stdout = (completed.stdout or "").strip()
    if stdout:
        return stdout.splitlines()[-1][:300]
    return f"Spatial pack setup exited with status {completed.returncode}."


class SpatialPackManager:
    """Manage durable spatial data packs inside ``<app_data_dir>/spatial-packs/``."""

    def __init__(
        self,
        *,
        app_data_dir: Path,
        profile_manifest_path: Path | None = None,
        command_runner: SetupCommandRunner | None = None,
        setup_script_path: Path | None = None,
    ) -> None:
        self.app_data_dir = app_data_dir.expanduser().resolve()
        self.spatial_packs_root = (self.app_data_dir / "spatial-packs").resolve()
        self.profile_manifest_path = (
            profile_manifest_path.expanduser().resolve()
            if profile_manifest_path is not None
            else repo_path(DEFAULT_PROFILE_MANIFEST).resolve()
        )
        self.setup_script_path = (
            setup_script_path.expanduser().resolve()
            if setup_script_path is not None
            else repo_path("scripts/setup_offline_data.py").resolve()
        )
        self._command_runner = command_runner or _default_command_runner
        self._lock = threading.Lock()
        self._active_profile_id: str | None = None
        self._jobs: dict[str, dict[str, Any]] = {}
        self._verified_at: dict[str, str] = {}
        self._inspection_cache: OrderedDict[tuple[Any, ...], dict[str, Any]] = OrderedDict()

    def _load_profiles(self) -> list[dict[str, Any]]:
        payload = json.loads(self.profile_manifest_path.read_text(encoding="utf-8"))
        profiles = payload.get("profiles") or []
        return [profile for profile in profiles if isinstance(profile, dict) and profile.get("id")]

    def _profile_by_id(self, profile_id: str) -> dict[str, Any]:
        for profile in self._load_profiles():
            if profile.get("id") == profile_id:
                return profile
        raise SpatialPackNotFoundError(f"Unknown spatial data pack profile: {profile_id}")

    def _resolve_pack_location(self, profile: dict[str, Any]) -> tuple[Path, bool]:
        """Return ``(pack_root, managed)`` honoring explicit environment overrides."""
        profile_id = str(profile["id"])
        managed_path = (self.spatial_packs_root / profile_id).resolve()

        if profile_id == "field-location-v1":
            override = os.getenv("AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT")
            if override and override.strip():
                override_path = Path(override).expanduser().resolve()
                return override_path, _is_within(override_path, self.spatial_packs_root)
            return managed_path, True

        spatial_override = os.getenv("AGRONOMY_AGENT_SPATIAL_PACK_ROOT")
        if spatial_override and spatial_override.strip():
            override_path = Path(spatial_override).expanduser().resolve()
            pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
            manifest_name = str(pack_cfg.get("manifest") or "")
            layer_files = [
                f"{row['layer_id']}.sqlite3"
                for row in profile.get("sources") or []
                if isinstance(row, dict) and row.get("layer_id")
            ]
            # AGRONOMY_AGENT_SPATIAL_PACK_ROOT targets one flat pack at a time; bind it to
            # whichever profile's manifest or layer assets reside there (or default prairie-dss-v1
            # if no managed pack exists and the directory is empty/uninitialized).
            matches_manifest = bool(manifest_name and (override_path / manifest_name).is_file())
            matches_layer = any((override_path / name).is_file() for name in layer_files)
            if matches_manifest or matches_layer:
                return override_path, _is_within(override_path, self.spatial_packs_root)
            if profile_id == "prairie-dss-v1" and not managed_path.is_dir():
                return override_path, _is_within(override_path, self.spatial_packs_root)

        return managed_path, True

    def _layer_label(self, layer_id: str) -> str:
        region_layer = geospatial_service.REGION_LAYERS.get(layer_id)
        if region_layer is not None:
            return region_layer.label
        return _FALLBACK_LAYER_LABELS.get(layer_id, layer_id)

    def _registry_path(self, profile: dict[str, Any]) -> Path:
        raw = str(profile.get("source_registry_path") or "data/manifests/canada_geospatial_sources.json")
        candidate = Path(raw)
        if candidate.is_absolute():
            return candidate
        return repo_path(raw).resolve()

    def _inspect_pack_directory(self, profile: dict[str, Any], pack_root: Path) -> dict[str, Any]:
        """Verify manifest, install receipt, and every SQLite layer in ``pack_root``."""
        profile_id = str(profile["id"])
        pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
        manifest_name = str(pack_cfg.get("manifest") or "pack_manifest.json")
        receipt_name = str(pack_cfg.get("install_receipt") or "install_receipt.json")
        sources = [row for row in profile.get("sources") or [] if isinstance(row, dict)]
        registry_path = self._registry_path(profile)

        if not pack_root.is_dir():
            return {
                "status": "not_installed",
                "errors": [],
                "receipt_generated_at": None,
                "layers": [
                    {
                        "id": str(row["layer_id"]),
                        "label": self._layer_label(str(row["layer_id"])),
                        "source_id": str(row["source_id"]),
                        "status": "not_installed",
                    }
                    for row in sources
                ],
            }

        manifest_path = pack_root / manifest_name
        receipt_path = pack_root / receipt_name
        stat_paths = [self.profile_manifest_path, registry_path, manifest_path, receipt_path]
        for row in sources:
            layer_id = str(row["layer_id"])
            stat_paths.append(pack_root / f"{layer_id}.sqlite3")
            stat_paths.append(pack_root / f"{layer_id}_manifest.json")
        cache_key = (profile_id, str(pack_root), *(_file_stat_identity(path) for path in stat_paths))
        with self._lock:
            cached = self._inspection_cache.get(cache_key)
            if cached is not None:
                self._inspection_cache.move_to_end(cache_key)
                return deepcopy(cached)

        errors: list[str] = []
        manifest_data: dict[str, Any] | None = None
        manifest_sha256: str | None = None
        profile_manifest_sha256 = _sha256_file(self.profile_manifest_path)
        expected_profile_entry_sha256 = _canonical_json_sha256(profile)

        if not manifest_path.is_file():
            errors.append(f"Pack manifest is missing: {manifest_name}")
        else:
            try:
                manifest_sha256 = _sha256_file(manifest_path)
                parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("Pack manifest must be a JSON object")
                manifest_data = parsed
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                errors.append(f"Pack manifest is unreadable: {exc}")

        if manifest_data is not None:
            if manifest_data.get("schema_version") != PACK_MANIFEST_SCHEMA_VERSION:
                errors.append("Pack manifest schema version is unsupported")
            if manifest_data.get("profile_id") != profile_id:
                errors.append("Pack manifest profile_id does not match")
            if manifest_data.get("profile_manifest_sha256") != profile_manifest_sha256:
                errors.append("Pack manifest profile_manifest_sha256 mismatch")
            if manifest_data.get("profile_entry_sha256") != expected_profile_entry_sha256:
                errors.append("Pack manifest profile_entry_sha256 mismatch")

            manifest_layers = manifest_data.get("layers")
            if not isinstance(manifest_layers, list):
                errors.append("Pack manifest layers must be a list")
            else:
                expected_source_ids = {str(row["source_id"]) for row in sources}
                observed_source_ids = {
                    str(item.get("source_id")) for item in manifest_layers if isinstance(item, dict)
                }
                if observed_source_ids != expected_source_ids:
                    errors.append("Pack manifest source set does not match profile")
                contract_rows: list[str] = []
                for item in manifest_layers:
                    if not isinstance(item, dict):
                        continue
                    db_name = str(item.get("database") or "")
                    dm_name = str(item.get("derived_manifest") or "")
                    if not db_name or not dm_name or Path(db_name).name != db_name or Path(dm_name).name != dm_name:
                        errors.append(f"Layer {item.get('layer_id')} has non-portable asset path")
                        continue
                    db_path = pack_root / db_name
                    dm_path = pack_root / dm_name
                    if db_path.is_file() and dm_path.is_file():
                        db_sha = _sha256_file(db_path)
                        dm_sha = _sha256_file(dm_path)
                        if db_sha != item.get("sha256"):
                            errors.append(f"Layer {item.get('layer_id')} database hash mismatch")
                        if dm_sha != item.get("derived_manifest_sha256"):
                            errors.append(f"Layer {item.get('layer_id')} derived manifest hash mismatch")
                        contract_rows.append(f"{db_name}\0{db_sha}\n")
                        contract_rows.append(f"{dm_name}\0{dm_sha}\n")
                if contract_rows:
                    observed_contract = hashlib.sha256("".join(sorted(contract_rows)).encode("utf-8")).hexdigest()
                    if observed_contract != manifest_data.get("contract_sha256"):
                        errors.append("Pack contract SHA-256 mismatch")

        receipt_generated_at: str | None = None
        if not receipt_path.is_file():
            errors.append(f"Pack install receipt is missing: {receipt_name}")
        else:
            try:
                receipt_data = json.loads(receipt_path.read_text(encoding="utf-8"))
                if not isinstance(receipt_data, dict):
                    raise ValueError("Install receipt must be a JSON object")
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                errors.append(f"Pack install receipt is unreadable: {exc}")
            else:
                receipt_generated_at = (
                    str(receipt_data.get("generated_at")) if receipt_data.get("generated_at") else None
                )
                if receipt_data.get("schema_version") != INSTALL_RECEIPT_SCHEMA_VERSION:
                    errors.append("Install receipt schema version is unsupported")
                if receipt_data.get("profile_id") != profile_id:
                    errors.append("Install receipt profile_id does not match")
                if manifest_sha256 and receipt_data.get("pack_manifest_sha256") != manifest_sha256:
                    errors.append("Install receipt pack manifest hash mismatch")
                if receipt_data.get("profile_manifest_sha256") != profile_manifest_sha256:
                    errors.append("Install receipt profile manifest hash mismatch")
                if receipt_data.get("profile_entry_sha256") != expected_profile_entry_sha256:
                    errors.append("Install receipt profile entry hash mismatch")
                if manifest_data is not None and receipt_data.get("contract_sha256") != manifest_data.get("contract_sha256"):
                    errors.append("Install receipt contract hash mismatch")

        layer_rows: list[dict[str, Any]] = []
        for row in sources:
            layer_id = str(row["layer_id"])
            source_id = str(row["source_id"])
            database_path = pack_root / f"{layer_id}.sqlite3"
            integrity = local_layer_integrity(
                database_path,
                layer_id=layer_id,
                registry_path=registry_path,
                profile_manifest_path=self.profile_manifest_path,
            )
            integrity_status = integrity.get("status")
            if integrity_status == "verified":
                layer_status = "installed"
            elif integrity_status == "missing":
                layer_status = "not_installed"
                errors.append(f"Layer database missing: {layer_id}")
            else:
                layer_status = "integrity_failed"
                detail = ", ".join(str(item) for item in integrity.get("errors") or [])
                errors.append(f"Layer {layer_id} failed integrity verification ({detail or 'unknown error'})")
            layer_rows.append(
                {
                    "id": layer_id,
                    "label": self._layer_label(layer_id),
                    "source_id": source_id,
                    "status": layer_status,
                }
            )

        result = {
            "status": "installed" if not errors else "integrity_failed",
            "errors": errors,
            "receipt_generated_at": receipt_generated_at,
            "layers": layer_rows,
        }
        with self._lock:
            self._inspection_cache[cache_key] = deepcopy(result)
            self._inspection_cache.move_to_end(cache_key)
            while len(self._inspection_cache) > 32:
                self._inspection_cache.popitem(last=False)
        return result

    def _pack_summary(self, profile: dict[str, Any]) -> dict[str, Any]:
        profile_id = str(profile["id"])
        meta = _PROFILE_METADATA.get(profile_id, {})
        pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
        minimum_free_bytes = int(pack_cfg.get("minimum_free_bytes") or 0)
        estimated_raw_bytes = int(pack_cfg.get("estimated_raw_bytes") or 0)
        estimated_runtime_bytes = int(pack_cfg.get("estimated_runtime_database_bytes") or 0)
        required_disk_mb = math.ceil(minimum_free_bytes / (1024 * 1024)) if minimum_free_bytes > 0 else 0

        pack_root, managed = self._resolve_pack_location(profile)
        inspection = self._inspect_pack_directory(profile, pack_root)

        with self._lock:
            is_installing = self._active_profile_id == profile_id
            job = deepcopy(self._jobs.get(profile_id))
            recorded_verified_at = self._verified_at.get(profile_id)

        disk_status = inspection["status"]
        if is_installing:
            status = "installing"
        elif disk_status in {"installed", "integrity_failed"}:
            status = disk_status
        elif job and job.get("stage") == "failed":
            status = "failed"
        else:
            status = "not_installed"

        installed_path = _display_safe_path(pack_root) if disk_status in {"installed", "integrity_failed"} else None
        verified_at = (
            (recorded_verified_at or inspection.get("receipt_generated_at"))
            if disk_status == "installed"
            else None
        )

        return {
            "profile_id": profile_id,
            "label": meta.get("label") or str(profile.get("title") or profile_id),
            "description": meta.get("description") or str(profile.get("boundary") or ""),
            "boundary": str(profile.get("boundary") or ""),
            "layers": inspection["layers"],
            "required_disk_mb": required_disk_mb,
            "estimated_download_mb": math.ceil(estimated_raw_bytes / (1024 * 1024)) if estimated_raw_bytes > 0 else None,
            "estimated_installed_mb": (
                math.ceil(estimated_runtime_bytes / (1024 * 1024)) if estimated_runtime_bytes > 0 else None
            ),
            "status": status,
            "installed_path": installed_path,
            "verified_at": verified_at,
            "managed": managed,
            "errors": inspection["errors"],
            "job": job,
        }

    def list_packs(self, *, network_mode: str = "online") -> dict[str, Any]:
        packs = [self._pack_summary(profile) for profile in self._load_profiles()]
        return {
            "schema_version": SPATIAL_PACKS_SCHEMA_VERSION,
            "network_mode": network_mode,
            "install_allowed": network_mode == "online",
            "storage_location": _display_safe_path(self.spatial_packs_root),
            "packs": packs,
        }

    def get_pack(self, profile_id: str) -> dict[str, Any]:
        profile = self._profile_by_id(profile_id)
        return self._pack_summary(profile)

    def start_install(self, profile_id: str, *, network_mode: str = "online") -> tuple[bool, dict[str, Any]]:
        """Validate preconditions and mark ``profile_id`` as installing.

        Returns ``(started, pack_summary)`` where ``started`` is ``False`` when
        the same pack is already installing (idempotent coalescing).
        """
        profile = self._profile_by_id(profile_id)
        if network_mode != "online":
            raise SpatialPackOfflineError(
                "Offline mode is active. Switch to online mode to download and install spatial data packs."
            )
        pack_root, managed = self._resolve_pack_location(profile)
        if not managed:
            raise SpatialPackUnmanagedError(
                f"{profile_id} is configured via an external environment override ({_display_safe_path(pack_root)}). "
                "Unset the override to install and manage it in local app storage."
            )

        repository = repo_path(".").resolve()
        if self.spatial_packs_root.is_relative_to(repository):
            raise SpatialPackInstallError("Managed spatial pack storage must be outside the Git checkout.")

        pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
        required_bytes = int(pack_cfg.get("minimum_free_bytes") or 0)
        if required_bytes > 0:
            usage = shutil.disk_usage(_nearest_existing_directory(self.spatial_packs_root))
            if usage.free < required_bytes:
                needed_gb = required_bytes / 1_000_000_000
                raise SpatialPackInstallError(
                    f"Free at least {needed_gb:.1f} GB in {_display_safe_path(self.spatial_packs_root)} "
                    f"before installing {profile_id}."
                )

        with self._lock:
            if self._active_profile_id == profile_id:
                return False, self._pack_summary_locked_hint(profile)
            if self._active_profile_id is not None:
                raise SpatialPackConflictError(
                    f"Wait for the current spatial data pack installation ({self._active_profile_id}) to finish."
                )
            self._active_profile_id = profile_id
            self._jobs[profile_id] = {
                "stage": "queued",
                "message": "Queued for pinned download, build, and verification.",
                "started_at": _utc_now_iso(),
                "finished_at": None,
                "error": None,
            }
        return True, self._pack_summary(profile)

    def _pack_summary_locked_hint(self, profile: dict[str, Any]) -> dict[str, Any]:
        # Called only when caller already holds self._lock and wants an immediate snapshot.
        profile_id = str(profile["id"])
        meta = _PROFILE_METADATA.get(profile_id, {})
        pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
        minimum_free_bytes = int(pack_cfg.get("minimum_free_bytes") or 0)
        return {
            "profile_id": profile_id,
            "label": meta.get("label") or str(profile.get("title") or profile_id),
            "description": meta.get("description") or str(profile.get("boundary") or ""),
            "boundary": str(profile.get("boundary") or ""),
            "layers": [
                {
                    "id": str(row["layer_id"]),
                    "label": self._layer_label(str(row["layer_id"])),
                    "source_id": str(row["source_id"]),
                    "status": "not_installed",
                }
                for row in profile.get("sources") or []
                if isinstance(row, dict)
            ],
            "required_disk_mb": math.ceil(minimum_free_bytes / (1024 * 1024)) if minimum_free_bytes > 0 else 0,
            "status": "installing",
            "installed_path": None,
            "verified_at": None,
            "managed": True,
            "errors": [],
            "job": deepcopy(self._jobs.get(profile_id)),
        }

    def _update_job(
        self,
        profile_id: str,
        *,
        stage: str,
        message: str,
        finished: bool = False,
        error: str | None = None,
    ) -> None:
        with self._lock:
            existing = self._jobs.get(profile_id) or {}
            self._jobs[profile_id] = {
                "stage": stage,
                "message": message,
                "started_at": existing.get("started_at") or _utc_now_iso(),
                "finished_at": _utc_now_iso() if finished else None,
                "error": error,
            }

    def _subprocess_env(self) -> dict[str, str]:
        env = os.environ.copy()
        src_path = str(repo_path("src").resolve())
        existing_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{src_path}{os.pathsep}{existing_pythonpath}".rstrip(os.pathsep)
        # Ensure setup probes inspect the newly built staging pack rather than external overrides.
        env.pop("AGRONOMY_AGENT_SPATIAL_PACK_ROOT", None)
        env.pop("AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT", None)
        return env

    def _invoke_setup(self, *, profile_id: str, staging_root: Path, phase_args: list[str]) -> None:
        command = [
            sys.executable,
            str(self.setup_script_path),
            "--profile",
            profile_id,
            "--data-root",
            str(staging_root),
            "--profile-manifest",
            str(self.profile_manifest_path),
            *phase_args,
        ]
        completed = self._command_runner(command, self._subprocess_env())
        if completed.returncode != 0:
            raise SpatialPackInstallError(_extract_setup_error(completed))

    def _validated_managed_pack_path(
        self,
        profile_id: str,
        *,
        error_cls: type[SpatialPackError],
        message: str,
    ) -> Path:
        """Return ``spatial_packs_root / profile_id`` after rejecting symlinks before ``resolve()``."""
        if not profile_id or Path(profile_id).name != profile_id or profile_id in {".", ".."}:
            raise error_cls(message)
        if self.spatial_packs_root.is_symlink():
            raise error_cls(message)
        raw_path = self.spatial_packs_root / profile_id
        if raw_path.is_symlink():
            raise error_cls(message)
        if raw_path.parent != self.spatial_packs_root:
            raise error_cls(message)
        resolved = raw_path.resolve()
        if resolved != raw_path or resolved.parent != self.spatial_packs_root:
            raise error_cls(message)
        return raw_path

    def _promote_pack(self, *, built_pack: Path, destination: Path, staging_root: Path) -> None:
        backup = staging_root / "previous-pack"
        if destination.is_symlink():
            raise SpatialPackInstallError("Refusing to replace a symlinked spatial pack destination.")
        had_existing = destination.exists()
        try:
            if had_existing:
                os.replace(destination, backup)
            os.replace(built_pack, destination)
        except BaseException:
            if had_existing and backup.exists() and not destination.exists():
                try:
                    os.replace(backup, destination)
                except OSError:
                    pass
            raise

    def run_install(self, profile_id: str) -> None:
        """Execute the canonical pinned download -> build -> verify -> promote pipeline."""
        staging_root: Path | None = None
        failure_message: str | None = None
        try:
            profile = self._profile_by_id(profile_id)
            self.spatial_packs_root.mkdir(parents=True, exist_ok=True)
            staging_parent = self.spatial_packs_root / ".staging"
            staging_parent.mkdir(parents=True, exist_ok=True)
            staging_root = (staging_parent / f"{profile_id}-{uuid.uuid4().hex}").resolve()
            staging_root.mkdir(parents=True, exist_ok=False)

            self._update_job(
                profile_id,
                stage="downloading",
                message="Downloading pinned official source archives...",
            )
            self._invoke_setup(
                profile_id=profile_id,
                staging_root=staging_root,
                phase_args=["--download"],
            )

            self._update_job(
                profile_id,
                stage="building",
                message="Building SQLite/RTree map layers and running offline verification probes...",
            )
            build_args = ["--build", "--verify"]
            if profile_id != "prairie-dss-v1":
                build_args.append("--discard-raw-after-build")
            self._invoke_setup(
                profile_id=profile_id,
                staging_root=staging_root,
                phase_args=build_args,
            )

            self._update_job(
                profile_id,
                stage="finalizing",
                message="Verifying and activating pack in local app storage...",
            )
            pack_cfg = profile.get("pack") if isinstance(profile.get("pack"), dict) else {}
            relative_pack_dir = Path(str(pack_cfg.get("directory") or f"spatial-pack/{profile_id}"))
            built_pack = (staging_root / relative_pack_dir).resolve()
            if not built_pack.is_relative_to(staging_root) or not built_pack.is_dir():
                raise SpatialPackInstallError("Spatial pack setup did not produce the expected pack directory.")

            inspection = self._inspect_pack_directory(profile, built_pack)
            if inspection["status"] != "installed":
                detail = "; ".join(inspection["errors"][:3]) or "pack failed verification"
                raise SpatialPackInstallError(f"Built spatial pack failed integrity verification: {detail}")

            destination = self._validated_managed_pack_path(
                profile_id,
                error_cls=SpatialPackInstallError,
                message="Refusing to replace a symlinked or non-managed spatial pack destination.",
            )
            self._promote_pack(built_pack=built_pack, destination=destination, staging_root=staging_root)

            with self._lock:
                self._inspection_cache.clear()
                self._verified_at[profile_id] = _utc_now_iso()
            geospatial_service.refresh_local_layers(app_data_dir=self.app_data_dir)
            self._update_job(
                profile_id,
                stage="completed",
                message="Spatial data pack installed and verified.",
                finished=True,
                error=None,
            )
        except SpatialPackError as exc:
            failure_message = str(exc)
        except Exception as exc:  # pragma: no cover - defensive fallback
            _LOG.warning("Spatial pack installation failed for %s: %s", profile_id, type(exc).__name__)
            failure_message = f"Spatial data pack installation failed: {exc}"
        finally:
            if staging_root is not None and staging_root.exists():
                shutil.rmtree(staging_root, ignore_errors=True)
            if failure_message is not None:
                self._update_job(
                    profile_id,
                    stage="failed",
                    message=failure_message,
                    finished=True,
                    error=failure_message,
                )
            with self._lock:
                if self._active_profile_id == profile_id:
                    self._active_profile_id = None

    def verify_pack(self, profile_id: str) -> dict[str, Any]:
        """Re-verify an installed pack on disk and refresh in-process geospatial caches."""
        profile = self._profile_by_id(profile_id)
        pack_root, _ = self._resolve_pack_location(profile)
        with self._lock:
            self._inspection_cache.clear()
        geospatial_service.refresh_local_layers(app_data_dir=self.app_data_dir)
        inspection = self._inspect_pack_directory(profile, pack_root)
        verified = inspection["status"] == "installed"
        verified_at = _utc_now_iso() if verified else None
        with self._lock:
            if verified and verified_at:
                self._verified_at[profile_id] = verified_at
            else:
                self._verified_at.pop(profile_id, None)
        pack = self._pack_summary(profile)
        errors = (
            inspection["errors"]
            if inspection["status"] != "not_installed"
            else ["Spatial data pack is not installed."]
        )
        return {
            "profile_id": profile_id,
            "status": pack["status"],
            "verified": verified,
            "verified_at": verified_at,
            "errors": errors,
            "pack": pack,
        }

    def remove_pack(self, profile_id: str) -> dict[str, Any]:
        """Remove a managed spatial pack from ``<app_data_dir>/spatial-packs/``."""
        profile = self._profile_by_id(profile_id)
        with self._lock:
            if self._active_profile_id == profile_id:
                raise SpatialPackConflictError("Cannot remove a spatial data pack while it is installing.")
        pack_root, managed = self._resolve_pack_location(profile)
        if not managed:
            raise SpatialPackUnmanagedError(
                "This spatial data pack is configured externally and cannot be removed from app storage."
            )
        target = self._validated_managed_pack_path(
            profile_id,
            error_cls=SpatialPackUnmanagedError,
            message="Refusing to remove a non-managed or symlinked spatial pack path.",
        )
        if target.exists():
            shutil.rmtree(target)
        with self._lock:
            self._inspection_cache.clear()
            self._verified_at.pop(profile_id, None)
            self._jobs.pop(profile_id, None)
        geospatial_service.refresh_local_layers(app_data_dir=self.app_data_dir)
        return {
            "profile_id": profile_id,
            "status": "removed",
            "pack": self._pack_summary(profile),
        }

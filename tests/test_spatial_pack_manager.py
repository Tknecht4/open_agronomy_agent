"""Tests for managed app-data storage, auto-discovery, and SpatialPackManager API."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agronomy_agent.paths import repo_path
from agronomy_agent.server.app import create_app
from agronomy_agent.server.services import field_location, geospatial_service as geo
from agronomy_agent.server.services.spatial_pack_manager import (
    INSTALL_RECEIPT_SCHEMA_VERSION,
    PACK_MANIFEST_SCHEMA_VERSION,
    SpatialPackConflictError,
    SpatialPackInstallError,
    SpatialPackManager,
    SpatialPackOfflineError,
    SpatialPackUnmanagedError,
)
from agronomy_agent.server.settings import (
    build_settings,
    platform_app_data_dir,
    resolve_app_data_dir,
)

OWNER = {"X-Agronomy-User-Email": "spatial-packs-test@example.test"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_json_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def _write_verified_pack(pack_root: Path, *, profile_id: str) -> Path:
    """Materialize a minimal synthetic pack that passes every hash and SQLite integrity check."""
    profile_manifest_path = repo_path("data/manifests/offline_spatial_profiles_v1.json").resolve()
    profiles_doc = json.loads(profile_manifest_path.read_text(encoding="utf-8"))
    profile = next(item for item in profiles_doc["profiles"] if item["id"] == profile_id)
    registry_path = repo_path(profile["source_registry_path"]).resolve()
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_by_id = {source["id"]: source for source in registry_doc["sources"]}

    pack_root.mkdir(parents=True, exist_ok=True)
    context_layers = {
        "ca_statcan_2021_provinces_territories",
        "ca_statcan_2021_census_agricultural_regions",
        "ca_aafc_terrestrial_ecoregions_v2_2",
        "ca_statcan_2021_census_subdivisions",
        "ab_municipal_districts",
        "us_tiger_2026_states",
        "us_tiger_2026_counties",
    }

    manifest_layers: list[dict[str, Any]] = []
    receipt_sources: list[dict[str, Any]] = []
    contract_rows: list[str] = []

    for row in profile["sources"]:
        source_id = row["source_id"]
        layer_id = row["layer_id"]
        reg_entry = registry_by_id[source_id]
        source_entry_sha256 = _canonical_json_sha256(reg_entry)
        raw_sha256 = row["expected_raw_sha256"]
        schema_version = (
            "open_agronomy_agent.canada_context_boundary_layer.v1"
            if layer_id in context_layers
            else "open_agronomy_agent.local_geo_layer.v1"
        )

        db_name = f"{layer_id}.sqlite3"
        dm_name = f"{layer_id}_manifest.json"
        db_path = pack_root / db_name
        dm_path = pack_root / dm_name

        geometry = {
            "type": "Polygon",
            "coordinates": [[[-104.8, 50.4], [-104.7, 50.4], [-104.7, 50.5], [-104.8, 50.5], [-104.8, 50.4]]],
        }
        properties = {
            "soil_summary": f"Synthetic {layer_id}",
            "province_name": "Saskatchewan",
            "name": "Saskatchewan",
            "source_scale": "1:100,000",
        }
        conn = sqlite3.connect(db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE metadata (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
                CREATE TABLE features (
                  fid INTEGER PRIMARY KEY,
                  code TEXT NOT NULL,
                  name TEXT NOT NULL,
                  properties_json TEXT NOT NULL,
                  geometry_json TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE feature_bounds USING rtree(fid, min_lon, max_lon, min_lat, max_lat);
                """
            )
            meta = {
                "schema_version": schema_version,
                "source_id": source_id,
                "source_sha256": raw_sha256,
                "source_entry_sha256": source_entry_sha256,
                "output_crs": "EPSG:4326",
                "feature_count": 1,
                "source_scale_range": "1:100,000",
            }
            for key, value in meta.items():
                conn.execute("INSERT INTO metadata VALUES (?, ?)", (key, json.dumps(value)))
            conn.execute(
                "INSERT INTO features VALUES (?, ?, ?, ?, ?)",
                (1, "SYN_1", f"Synthetic {layer_id}", json.dumps(properties), json.dumps(geometry)),
            )
            conn.execute("INSERT INTO feature_bounds VALUES (?, ?, ?, ?, ?)", (1, -104.8, -104.7, 50.4, 50.5))
            conn.commit()
        finally:
            conn.close()

        db_sha256 = _sha256_file(db_path)
        db_bytes = db_path.stat().st_size
        derived_manifest = {
            "schema_version": schema_version,
            "source_id": source_id,
            "source_sha256": raw_sha256,
            "source_entry_sha256": source_entry_sha256,
            "output_crs": "EPSG:4326",
            "output_sha256": db_sha256,
            "output_bytes": db_bytes,
            "feature_count": 1,
        }
        dm_path.write_text(json.dumps(derived_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        dm_sha256 = _sha256_file(dm_path)

        manifest_layers.append(
            {
                "source_id": source_id,
                "layer_id": layer_id,
                "database": db_name,
                "derived_manifest": dm_name,
                "bytes": db_bytes,
                "sha256": db_sha256,
                "derived_manifest_sha256": dm_sha256,
                "feature_count": 1,
            }
        )
        receipt_sources.append(
            {
                "source_id": source_id,
                "layer_id": layer_id,
                "source_entry_sha256": source_entry_sha256,
                "raw_sha256": raw_sha256,
                "raw_bytes": row["expected_raw_bytes"],
                "database": db_name,
                "database_sha256": db_sha256,
                "database_bytes": db_bytes,
                "derived_manifest": dm_name,
                "derived_manifest_sha256": dm_sha256,
            }
        )
        contract_rows.append(f"{db_name}\0{db_sha256}\n")
        contract_rows.append(f"{dm_name}\0{dm_sha256}\n")

    contract_sha256 = hashlib.sha256("".join(sorted(contract_rows)).encode("utf-8")).hexdigest()
    profile_manifest_sha256 = _sha256_file(profile_manifest_path)
    profile_entry_sha256 = _canonical_json_sha256(profile)

    pack_manifest = {
        "schema_version": PACK_MANIFEST_SCHEMA_VERSION,
        "pack_id": profile_id,
        "profile_id": profile_id,
        "generated_at": "2026-11-29T12:00:00+00:00",
        "profile_manifest_sha256": profile_manifest_sha256,
        "profile_entry_sha256": profile_entry_sha256,
        "layer_count": len(manifest_layers),
        "total_database_bytes": sum(item["bytes"] for item in manifest_layers),
        "contract_sha256": contract_sha256,
        "layers": manifest_layers,
    }
    manifest_path = pack_root / profile["pack"]["manifest"]
    manifest_path.write_text(json.dumps(pack_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    install_receipt = {
        "schema_version": INSTALL_RECEIPT_SCHEMA_VERSION,
        "profile_id": profile_id,
        "generated_at": "2026-11-29T12:00:00+00:00",
        "profile_manifest_sha256": profile_manifest_sha256,
        "profile_entry_sha256": profile_entry_sha256,
        "pack_manifest": manifest_path.name,
        "pack_manifest_sha256": _sha256_file(manifest_path),
        "contract_sha256": contract_sha256,
        "raw_retained": False,
        "sources": receipt_sources,
    }
    receipt_path = pack_root / profile["pack"]["install_receipt"]
    receipt_path.write_text(json.dumps(install_receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return pack_root


@pytest.fixture(autouse=True)
def _reset_managed_app_data(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("AGRONOMY_AGENT_APP_DATA_DIR", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_SPATIAL_PACK_ROOT", raising=False)
    monkeypatch.delenv("AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT", raising=False)
    geo.set_managed_app_data_dir(None)
    geo.refresh_local_layers()
    yield
    geo.set_managed_app_data_dir(None)
    geo.refresh_local_layers()


def test_app_data_dir_platform_defaults_env_override_and_test_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert platform_app_data_dir() == tmp_path / "home" / "Library" / "Application Support" / "Open Agronomy"

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert platform_app_data_dir() == tmp_path / "home" / ".local" / "share" / "open-agronomy"

    # Under pytest, build_settings stays hermetic and never uses the host user's real Application Support dir.
    isolated = build_settings(
        db_path=tmp_path / "case" / "cockpit.sqlite3",
        artifact_root=tmp_path / "case" / "artifacts",
    )
    assert isolated.app_data_dir == (tmp_path / "case" / "app-data").resolve()
    assert isolated.spatial_packs_root == (tmp_path / "case" / "app-data" / "spatial-packs").resolve()

    # AGRONOMY_AGENT_APP_DATA_DIR overrides the default cleanly.
    custom_root = tmp_path / "custom-app-data"
    monkeypatch.setenv("AGRONOMY_AGENT_APP_DATA_DIR", str(custom_root))
    overridden = build_settings(
        db_path=tmp_path / "case" / "cockpit.sqlite3",
        artifact_root=tmp_path / "case" / "artifacts",
    )
    assert overridden.app_data_dir == custom_root.resolve()

    # Rejects paths inside the Git checkout.
    with pytest.raises(ValueError, match="outside the Git checkout"):
        resolve_app_data_dir(explicit=repo_path("outputs/spatial_pack"))


def test_managed_auto_discovery_and_override_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_data = tmp_path / "app-data"
    prairie_dir = _write_verified_pack(app_data / "spatial-packs" / "prairie-dss-v1", profile_id="prairie-dss-v1")
    field_loc_dir = _write_verified_pack(app_data / "spatial-packs" / "field-location-v1", profile_id="field-location-v1")

    geo.refresh_local_layers(app_data_dir=app_data)

    # Managed prairie-dss-v1 is auto-discovered without AGRONOMY_AGENT_SPATIAL_PACK_ROOT.
    assert Path(geo.REGION_LAYERS["sk_detailed_soil"].local_database or "") == prairie_dir / "sk_detailed_soil.sqlite3"
    catalog = {row["id"]: row for row in geo.layer_catalog(network_mode="offline")["layers"]}
    assert catalog["sk_detailed_soil"]["installation_status"] == "installed"
    assert catalog["ab_detailed_soil"]["installation_status"] == "installed"
    assert catalog["mb_detailed_soil"]["installation_status"] == "installed"

    # Managed field-location-v1 is auto-discovered by field_location._pack_root().
    assert field_location._pack_root() == field_loc_dir

    # Explicit env overrides still take highest precedence.
    ext_spatial = _write_verified_pack(tmp_path / "external-prairie", profile_id="prairie-dss-v1")
    monkeypatch.setenv("AGRONOMY_AGENT_SPATIAL_PACK_ROOT", str(ext_spatial))
    geo.refresh_local_layers(app_data_dir=app_data)
    assert Path(geo.REGION_LAYERS["sk_detailed_soil"].local_database or "") == ext_spatial / "sk_detailed_soil.sqlite3"

    ext_admin = tmp_path / "external-admin"
    ext_admin.mkdir()
    monkeypatch.setenv("AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT", str(ext_admin))
    assert field_location._pack_root() == ext_admin


def test_spatial_pack_api_install_refreshes_geo_layers_verify_and_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_data = tmp_path / "app-data"
    settings = build_settings(
        db_path=tmp_path / "packs.sqlite3",
        artifact_root=tmp_path / "artifacts",
        app_data_dir=app_data,
        network_mode="online",
    )
    app = create_app(settings)
    commands_seen: list[list[str]] = []

    def fake_setup_runner(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        commands_seen.append(command)
        assert "AGRONOMY_AGENT_SPATIAL_PACK_ROOT" not in env
        assert "AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT" not in env
        profile_id = command[command.index("--profile") + 1]
        data_root = Path(command[command.index("--data-root") + 1])
        if "--build" in command:
            _write_verified_pack(data_root / "spatial-pack" / profile_id, profile_id=profile_id)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"status": "pass"}), stderr="")

    app.state.app_context.spatial_pack_manager = SpatialPackManager(
        app_data_dir=app_data,
        command_runner=fake_setup_runner,
    )

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Initially not installed in both /api/geo/packs and /api/geo/layers.
        initial = client.get("/api/geo/packs")
        assert initial.status_code == 200
        body = initial.json()
        assert body["network_mode"] == "online"
        assert body["install_allowed"] is True
        packs_by_id = {row["profile_id"]: row for row in body["packs"]}
        assert {"prairie-dss-v1", "field-location-v1", "canada-context-boundaries-v1"} <= set(packs_by_id)
        assert packs_by_id["prairie-dss-v1"]["status"] == "not_installed"
        assert packs_by_id["prairie-dss-v1"]["managed"] is True
        assert packs_by_id["prairie-dss-v1"]["required_disk_mb"] > 0

        layers_before = {row["id"]: row for row in client.get("/api/geo/layers").json()["layers"]}
        assert layers_before["sk_detailed_soil"]["installation_status"] == "not_installed"

        # Unknown pack -> 404.
        assert client.post("/api/geo/packs/does-not-exist/install", headers=OWNER).status_code == 404

        # Install prairie-dss-v1 -> 202, invokes download then build+verify, promotes to app_data/spatial-packs/.
        install_resp = client.post("/api/geo/packs/prairie-dss-v1/install", headers=OWNER)
        assert install_resp.status_code == 202, install_resp.text
        assert len(commands_seen) == 2
        assert "--download" in commands_seen[0]
        assert "--build" in commands_seen[1] and "--verify" in commands_seen[1]
        assert (app_data / "spatial-packs" / "prairie-dss-v1" / "sk_detailed_soil.sqlite3").is_file()
        # Staging directory cleaned up after promotion.
        staging_dir = app_data / "spatial-packs" / ".staging"
        assert not staging_dir.exists() or list(staging_dir.iterdir()) == []

        # /api/geo/packs now reports installed + verified_at + job completed.
        after_packs = {row["profile_id"]: row for row in client.get("/api/geo/packs").json()["packs"]}
        prairie = after_packs["prairie-dss-v1"]
        assert prairie["status"] == "installed"
        assert prairie["verified_at"] is not None
        assert prairie["installed_path"] is not None
        assert prairie["job"]["stage"] == "completed"
        assert all(layer["status"] == "installed" for layer in prairie["layers"])

        # /api/geo/layers IMMEDIATELY sees the newly installed layers in-process without restart!
        layers_after = {row["id"]: row for row in client.get("/api/geo/layers").json()["layers"]}
        assert layers_after["sk_detailed_soil"]["installation_status"] == "installed"
        assert layers_after["sk_detailed_soil"]["available_in_current_mode"] is True
        assert layers_after["ab_detailed_soil"]["installation_status"] == "installed"
        assert layers_after["mb_detailed_soil"]["installation_status"] == "installed"

        # POST /api/geo/packs/{profile_id}/verify succeeds on valid pack.
        verified = client.post("/api/geo/packs/prairie-dss-v1/verify", headers=OWNER)
        assert verified.status_code == 200
        assert verified.json()["verified"] is True
        assert verified.json()["status"] == "installed"

        # Tampering with a layer file causes verify and status to fail closed with integrity_failed.
        db_file = app_data / "spatial-packs" / "prairie-dss-v1" / "sk_detailed_soil.sqlite3"
        db_file.write_bytes(b"corrupted-bytes")
        corrupted = client.post("/api/geo/packs/prairie-dss-v1/verify", headers=OWNER)
        assert corrupted.status_code == 200
        assert corrupted.json()["verified"] is False
        assert corrupted.json()["status"] == "integrity_failed"
        assert corrupted.json()["errors"]

        # DELETE removes the managed pack and immediately refreshes /api/geo/layers back to not_installed.
        removed = client.delete("/api/geo/packs/prairie-dss-v1", headers=OWNER)
        assert removed.status_code == 200
        assert removed.json()["status"] == "removed"
        assert removed.json()["pack"]["status"] == "not_installed"
        assert not (app_data / "spatial-packs" / "prairie-dss-v1").exists()

        layers_removed = {row["id"]: row for row in client.get("/api/geo/layers").json()["layers"]}
        assert layers_removed["sk_detailed_soil"]["installation_status"] == "not_installed"


def test_offline_mode_blocks_install_and_external_packs_cannot_be_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_data = tmp_path / "app-data"
    external_pack = _write_verified_pack(tmp_path / "external-prairie", profile_id="prairie-dss-v1")
    monkeypatch.setenv("AGRONOMY_AGENT_SPATIAL_PACK_ROOT", str(external_pack))

    settings = build_settings(
        db_path=tmp_path / "offline.sqlite3",
        artifact_root=tmp_path / "artifacts",
        app_data_dir=app_data,
        network_mode="offline",
    )
    app = create_app(settings)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        packs_resp = client.get("/api/geo/packs").json()
        assert packs_resp["network_mode"] == "offline"
        assert packs_resp["install_allowed"] is False
        packs = {row["profile_id"]: row for row in packs_resp["packs"]}

        # External override is detected as installed and unmanaged.
        assert packs["prairie-dss-v1"]["status"] == "installed"
        assert packs["prairie-dss-v1"]["managed"] is False

        # Installing any pack fails closed in offline mode with 409.
        offline_install = client.post("/api/geo/packs/field-location-v1/install", headers=OWNER)
        assert offline_install.status_code == 409
        assert "Offline mode" in offline_install.json()["detail"]

        # Deleting an external unmanaged pack is refused (409) and external files stay intact!
        delete_external = client.delete("/api/geo/packs/prairie-dss-v1", headers=OWNER)
        assert delete_external.status_code == 409
        assert "externally" in delete_external.json()["detail"]
        assert (external_pack / "sk_detailed_soil.sqlite3").is_file()


def test_manager_concurrency_disk_space_and_failure_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app_data = tmp_path / "app-data"

    def failing_runner(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            stdout=json.dumps({"status": "fail", "error": "simulated publisher 503"}),
            stderr="",
        )

    manager = SpatialPackManager(app_data_dir=app_data, command_runner=failing_runner)

    # Offline fails closed at manager layer too.
    with pytest.raises(SpatialPackOfflineError):
        manager.start_install("prairie-dss-v1", network_mode="offline")

    # Coalesces duplicate start_install for the same pack, rejects concurrent different pack.
    started, pack = manager.start_install("prairie-dss-v1", network_mode="online")
    assert started is True
    assert pack["status"] == "installing"
    started_again, _ = manager.start_install("prairie-dss-v1", network_mode="online")
    assert started_again is False
    with pytest.raises(SpatialPackConflictError):
        manager.start_install("field-location-v1", network_mode="online")
    with pytest.raises(SpatialPackConflictError):
        manager.remove_pack("prairie-dss-v1")

    # Failing install cleans up staging and records failed job state.
    manager.run_install("prairie-dss-v1")
    failed_pack = manager.get_pack("prairie-dss-v1")
    assert failed_pack["status"] == "failed"
    assert failed_pack["job"]["stage"] == "failed"
    assert "simulated publisher 503" in failed_pack["job"]["error"]
    staging_dir = app_data / "spatial-packs" / ".staging"
    assert not staging_dir.exists() or list(staging_dir.iterdir()) == []

    # Insufficient disk space fails before starting.
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=1024))
    with pytest.raises(SpatialPackInstallError, match="Free at least"):
        manager.start_install("prairie-dss-v1", network_mode="online")

    # Unmanaged external pack cannot be removed directly.
    ext_admin = tmp_path / "ext-admin"
    ext_admin.mkdir()
    monkeypatch.setenv("AGRONOMY_AGENT_ADMINISTRATIVE_PACK_ROOT", str(ext_admin))
    with pytest.raises(SpatialPackUnmanagedError):
        manager.remove_pack("field-location-v1")


def test_sibling_symlink_destination_is_rejected_on_remove_and_install(tmp_path: Path) -> None:
    app_data = tmp_path / "app-data"
    sibling_pack = _write_verified_pack(
        app_data / "spatial-packs" / "field-location-v1",
        profile_id="field-location-v1",
    )
    symlink_path = app_data / "spatial-packs" / "prairie-dss-v1"
    symlink_path.symlink_to(sibling_pack)

    def fake_setup_runner(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        profile_id = command[command.index("--profile") + 1]
        data_root = Path(command[command.index("--data-root") + 1])
        if "--build" in command:
            _write_verified_pack(data_root / "spatial-pack" / profile_id, profile_id=profile_id)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"status": "pass"}), stderr="")

    manager = SpatialPackManager(app_data_dir=app_data, command_runner=fake_setup_runner)

    # remove_pack must refuse the sibling symlink and leave the sibling pack intact.
    with pytest.raises(SpatialPackUnmanagedError, match="symlinked"):
        manager.remove_pack("prairie-dss-v1")
    assert symlink_path.is_symlink()
    assert sibling_pack.is_dir()
    assert (sibling_pack / "ca_statcan_2021_provinces_territories.sqlite3").is_file()

    # run_install must refuse to replace the sibling symlink and leave the sibling pack intact.
    started, _ = manager.start_install("prairie-dss-v1", network_mode="online")
    assert started is True
    manager.run_install("prairie-dss-v1")
    job = manager._jobs["prairie-dss-v1"]
    assert job["stage"] == "failed"
    assert "symlinked" in (job["error"] or "")
    assert symlink_path.is_symlink()
    assert sibling_pack.is_dir()
    assert (sibling_pack / "ca_statcan_2021_provinces_territories.sqlite3").is_file()


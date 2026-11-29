"""The optional worker must not bypass workspace, boundary or offline rules."""
import json
import sys
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from agronomy_agent.imagery_analytics import _request_identity
from agronomy_agent.imagery_store import ImageryStore
from agronomy_agent.server.app import create_app
from agronomy_agent.server.services import imagery_service as service
from agronomy_agent.server.settings import build_settings

OWNER = {"X-Agronomy-User-Email": "imagery-owner@example.test"}
OUTSIDER = {"X-Agronomy-User-Email": "imagery-outsider@example.test"}
GEOMETRY = {"kind": "polygon", "points": [{"lat": 40.15, "lon": -103.15},
    {"lat": 40.15, "lon": -103.14}, {"lat": 40.16, "lon": -103.14}]}
PAYLOAD = {"provider_id": "hls-s30-planetary-computer", "start_date": "2021-06-01", "end_date": "2021-06-15"}


@pytest.fixture
def runtime(tmp_path):
    settings = build_settings(db_path=tmp_path / "db.sqlite", artifact_root=tmp_path / "artifacts",
        imagery_cache_root=tmp_path / "imagery", imagery_worker_python=sys.executable, network_mode="online")
    with TestClient(create_app(settings)) as client:
        response = client.post("/api/fields", headers=OWNER,
            json={"name": "Imagery fixture", "field": {}, "geometry": GEOMETRY})
        assert response.status_code == 201, response.text
        field_id = response.json()["field"]["field_context_id"]
        yield client, field_id, settings


def _worker(settings, cache, geometry, payload):
    from agronomy_agent.imagery_analytics import PREVIEW_VERSION, PROCESS_VERSION
    _, bounds, geom, request = _request_identity(geometry, payload["provider_id"], payload.get("scene_id"),
        payload["start_date"], payload["end_date"], payload.get("buffer_m", 0), None)
    store = ImageryStore(cache)
    chip = "a" * 64
    names = {"npz": chip + ".npz", "png": chip + ".png", "receipt": chip + ".json"}
    result = {"status": "available", "chip_hash": chip, "request_hash": request, "preview_version": PREVIEW_VERSION,
        "geometry_hash": geom, "process_hash": "b" * 64, "provider_id": payload["provider_id"],
        "source": {"collection": "hls2-s30", "scene_id": "hls2-s30:fixture", "acquired_at": "2021-06-10T00:00:00Z", "asset_ids": {}},
        "scene_id": "hls2-s30:fixture", "process_version": PROCESS_VERSION, "source_native_grid": True,
        "grid": {"width": 2, "height": 2, "resolution_m": 30},
        "qa": {"field_area_m2": 3600, "valid_area_m2": 2700, "valid_area_fraction": .75,
            "nodata_area_m2": 0, "water_flag_area_m2": 0,
            "excluded_area_m2_by_reason": {"cloud": 900, "adjacent": 900}, "overlap_note": "May overlap",
            "index_undefined_area_m2_by_reason": {"ndvi_negative_reflectance": 0, "ndvi_nonpositive_denominator": 0,
                "ndmi_negative_reflectance": 0, "ndmi_nonpositive_denominator": 0}},
        "zonal_stats": {name: {"mean": .5, "min": .5, "max": .5, "area_m2": 2700} for name in ("NDVI", "NDMI")},
        "cache_files": names, "created_at": "2021-06-10T00:00:00Z"}
    (cache / names["npz"]).write_bytes(b"fixture")
    (cache / names["png"]).write_bytes(b"fixture PNG")
    (cache / names["receipt"]).write_text(json.dumps(result))
    store.put(result, bounds)
    return result


def _run_durable_job(client, field_id, payload=PAYLOAD):
    from uuid import uuid4

    revision = client.get(f"/api/fields/{field_id}/summary", headers=OWNER).json()["geometry_revision_id"]
    queued = client.post(
        f"/api/fields/{field_id}/imagery-jobs",
        headers=OWNER,
        json={**payload, "operation_id": str(uuid4()), "expected_geometry_revision_id": revision},
    )
    assert queued.status_code == 202, queued.text
    job_id = queued.json()["id"]
    return client.get(f"/api/imagery-jobs/{job_id}", headers=OWNER).json()


def test_authenticated_analysis_preview_and_cache_integrity(runtime, monkeypatch):
    client, field_id, settings = runtime
    monkeypatch.setattr(service, "_run_worker", _worker)
    monkeypatch.setattr(service, "_worker_health", lambda *args: {"status": "healthy", "versions": {"fixture": "synthetic"}})
    base = f"/api/fields/{field_id}/imagery"
    assert client.get(base + "/analytics", headers=OWNER).json()["status"] == "ready"
    # Retired sync routes return 404
    assert client.post(base + "/analyze", headers=OWNER, json=PAYLOAD).status_code == 404
    assert client.get(base + "/readiness", headers=OWNER).status_code == 404

    job = _run_durable_job(client, field_id)
    result = job["result"]
    assert job["status"] == "completed"
    assert result["status"] == "available"
    assert "cache_files" not in result
    assert str(settings.imagery_cache_root) not in json.dumps(result)
    url = f"/api/imagery-jobs/{job['id']}/preview.png"
    image = client.get(url, headers=OWNER)
    assert image.status_code == 200 and image.content == b"fixture PNG"
    assert image.headers["cache-control"] == "private, no-store"
    assert client.get(url, headers=OUTSIDER).status_code == 403
    assert client.get(base + "/analytics", headers=OUTSIDER).status_code == 403
    monkeypatch.setattr(service, "_run_worker", lambda *a: pytest.fail("cached work invoked worker"))
    second_job = _run_durable_job(client, field_id)
    assert second_job["result"]["cache_hit"] is True
    next(settings.imagery_cache_root.glob("*/*.png")).write_bytes(b"corrupt")
    assert client.get(url, headers=OWNER).status_code == 404


def test_saved_boundary_change_supersedes_inflight_job(runtime, monkeypatch):
    client, field_id, _ = runtime
    path = f"/api/fields/{field_id}"

    def worker(*args):
        result = _worker(*args)
        update = client.patch(path, headers=OWNER, json={"name": "Changed", "field": {},
            "geometry": {**GEOMETRY, "points": [{**p, "lon": p["lon"] + .001} for p in GEOMETRY["points"]]}})
        assert update.status_code == 200
        return result

    monkeypatch.setattr(service, "_run_worker", worker)
    job = _run_durable_job(client, field_id)
    assert job["status"] == "superseded"


def test_offline_miss_never_launches_worker_and_fields_are_isolated(runtime, monkeypatch):
    _, _, settings = runtime
    field = {"workspace_id": "workspace", "id": "field"}
    geometry = {"type": "Polygon", "coordinates": [[[p["lon"], p["lat"]] for p in GEOMETRY["points"]]]}
    geometry["coordinates"][0].append(geometry["coordinates"][0][0])
    monkeypatch.setattr(service, "_run_worker", lambda *a: pytest.fail("offline invoked worker"))
    assert service.analyze(replace(settings, network_mode="offline"), field, geometry, PAYLOAD)["status"] == "blocked_offline"
    assert service.field_cache(settings, field) != service.field_cache(settings, {**field, "workspace_id": "other"})
    assert service.analyze(replace(settings, imagery_worker_python=None), field, geometry, PAYLOAD)["status"] == "not_configured"


def test_worker_failure_and_unbound_result_are_sanitized(runtime, monkeypatch):
    from uuid import uuid4

    client, field_id, _ = runtime
    monkeypatch.setattr(service, "_run_worker", lambda *a: {"status": "available", "chip_hash": "f" * 64,
        "cache_files": {"png": "/private/token?secret=foo"}})
    job = _run_durable_job(client, field_id)
    assert job["result"]["status"] == "unavailable"
    assert "secret" not in json.dumps(job)
    revision = client.get(f"/api/fields/{field_id}/summary", headers=OWNER).json()["geometry_revision_id"]
    assert client.post(
        f"/api/fields/{field_id}/imagery-jobs",
        headers=OWNER,
        json={**PAYLOAD, "operation_id": str(uuid4()), "expected_geometry_revision_id": revision, "cache_root": "/private"},
    ).status_code == 422


def test_worker_environment_has_no_account_credentials(tmp_path, monkeypatch):
    settings = build_settings(db_path=tmp_path / "d", artifact_root=tmp_path / "a",
        imagery_cache_root=tmp_path / "c", imagery_worker_python=sys.executable, network_mode="offline")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/private/credentials")
    monkeypatch.setenv("HF_TOKEN", "private")
    def run(command, **kwargs):
        assert command[1:3] == ["-m", "agronomy_agent.imagery_worker"]
        assert command[command.index("--max-cache-bytes") + 1] == str(settings.imagery_cache_max_bytes)
        assert command[command.index("--min-free-bytes") + 1] == str(settings.imagery_min_free_bytes)
        assert "--online" not in command
        assert "GOOGLE_APPLICATION_CREDENTIALS" not in kwargs["env"]
        assert "HF_TOKEN" not in kwargs["env"]
        assert kwargs["timeout"] == 150
        kwargs["stdout"].write(b'{"status":"blocked_offline"}')
        return type("Completed", (), {"returncode": 2})()
    monkeypatch.setattr(service, "_run_process", run)
    assert service._run_worker(settings, tmp_path / "c", {}, PAYLOAD)["status"] == "blocked_offline"


def test_storage_policy_survives_app_settings_and_returns_typed_refusal(runtime, monkeypatch):
    client, field_id, settings = runtime
    monkeypatch.setattr(service, "_run_worker", lambda *a: {"status": "storage_limit", "reason": "free_disk_reserve_reached"})
    base = f"/api/fields/{field_id}/imagery"
    availability = client.get(base + "/analytics", headers=OWNER).json()
    assert availability["storage_policy"]["max_cache_bytes"] == settings.imagery_cache_max_bytes
    assert availability["storage_policy"]["eviction"] == "none"
    job = _run_durable_job(client, field_id)
    assert job["result"]["status"] == "storage_limit"
    assert job["result"].get("preview_url") is None


# Corrupt semantic claims, then deliberately reindex the bytes. Checksums alone
# must not authorize an observation or a direct preview URL.
@pytest.mark.parametrize("path,value", [
    (("qa", "valid_area_m2"), 5400),
    (("qa", "valid_area_fraction"), 1.5),
    (("qa", "field_area_m2"), 4000),
    (("qa", "sample_area_m2"), 3600),
    (("qa", "nodata_area_m2"), -1),
    (("qa", "nodata_area_m2"), 3600),
    (("qa", "excluded_area_m2_by_reason", "cloud"), 3600),
    (("qa", "excluded_area_m2_by_reason"), {}),
    (("qa", "valid_area_m2"), 10**400),
    (("qa", "water_flag_area_m2"), 4000),
    (("qa", "excluded_area_m2_by_reason", "cloud"), 4000),
    (("qa", "index_undefined_area_m2_by_reason", "ndvi_negative_reflectance"), 900),
    (("zonal_stats", "NDVI", "mean"), 1.2),
    (("zonal_stats", "NDVI", "min"), -1.2),
    (("zonal_stats", "NDMI", "max"), None),
    (("zonal_stats", "NDMI", "area_m2"), 3000),
    (("status",), "empty_valid_area"),
    (("process_version",), "hls-chip-v2"),
    (("source_native_grid",), False),
    (("grid", "width"), True),
    (("source", "collection"), "hls2-l30"),
])
def test_contradictory_polygon_receipts_block_worker_cache_and_preview(runtime, monkeypatch, path, value):
    client, field_id, settings = runtime
    captured = {}
    def bad_worker(settings, cache, geometry, payload):
        result = _worker(settings, cache, geometry, payload)
        target = result
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        (cache / result["cache_files"]["receipt"]).write_text(json.dumps(result))
        bounds = _request_identity(geometry, payload["provider_id"], None, payload["start_date"], payload["end_date"], 0, None)[1]
        ImageryStore(cache).put(result, bounds)
        captured.update(cache=cache, geometry=geometry)
        return result
    monkeypatch.setattr(service, "_run_worker", bad_worker)
    field_row = client.app.state.trace_store.get_phase4_field_context(field_id)
    geometry = {"type": "Polygon", "coordinates": [[[p["lon"], p["lat"]] for p in GEOMETRY["points"]] + [[GEOMETRY["points"][0]["lon"], GEOMETRY["points"][0]["lat"]]]]}
    assert service.analyze(settings, field_row, geometry, PAYLOAD)["status"] == "unavailable"
    # The store remains a byte/provenance reader; serving applies current QA.
    assert ImageryStore(captured["cache"], read_only=True).get_by_chip_hash("a" * 64) is not None
    assert service.preview(settings, field_row, geometry, "a" * 64) is None
    monkeypatch.setattr(service, "_run_worker", lambda *a: pytest.fail("invalid cache launched worker"))
    reply = service.analyze(settings, field_row, geometry, PAYLOAD)
    assert reply["status"] == "storage_unavailable"
    assert "preview_url" not in reply and "zonal_stats" not in reply


@pytest.mark.parametrize("empty", [False, True])
def test_polygon_index_support_can_be_smaller_than_clear_support(runtime, monkeypatch, empty):
    client, field_id, _ = runtime
    def worker(settings, cache, geometry, payload):
        result = _worker(settings, cache, geometry, payload)
        qa = result["qa"]
        if empty:
            result["status"] = "empty_valid_area"
            qa.update(valid_area_m2=0, valid_area_fraction=0, nodata_area_m2=3600)
        # Every QA-clear pixel may have undefined NDMI; this is not missing QA.
        qa["index_undefined_area_m2_by_reason"]["ndmi_nonpositive_denominator"] = qa["valid_area_m2"]
        for name in (("NDVI", "NDMI") if empty else ("NDMI",)):
            result["zonal_stats"][name] = {"mean": None, "min": None, "max": None, "area_m2": 0}
        (cache / result["cache_files"]["receipt"]).write_text(json.dumps(result))
        bounds = _request_identity(geometry, payload["provider_id"], None, payload["start_date"], payload["end_date"], 0, None)[1]
        ImageryStore(cache).put(result, bounds)
        return result
    monkeypatch.setattr(service, "_run_worker", worker)
    job = _run_durable_job(client, field_id)
    response = job["result"]
    assert response["status"] == ("empty_valid_area" if empty else "available")
    assert response["zonal_stats"]["NDMI"]["mean"] is None
    assessment = response["support_assessment"]
    assert assessment["support_kind"] == "field_polygon"
    assert assessment["qa_clear_fraction"] == (0 if empty else .75)
    assert assessment["index_support"]["NDMI"] == {
        "valid_area_m2": 0, "valid_fraction": 0, "status": "no_valid_index_support"}
    assert assessment["coverage_admission"] == "not_assessed"
    assert assessment["minimum_valid_fraction"] is None
    assert assessment["representativeness"] == "not_assessed"
    assert assessment["field_action_authority"] == "not_authorized"
    assert client.get(f"/api/imagery-jobs/{job['id']}/preview.png", headers=OWNER).status_code == 200


def test_sparse_support_is_reported_without_quality_promotion_and_old_cache_is_unchanged(runtime, monkeypatch):
    client, field_id, settings = runtime
    captured = {}
    def sparse_worker(settings, cache, geometry, payload):
        result = _worker(settings, cache, geometry, payload)
        clear = 3600 * .01725
        result["qa"].update(valid_area_m2=clear, valid_area_fraction=.01725,
            nodata_area_m2=3600-clear, excluded_area_m2_by_reason={})
        result["zonal_stats"] = {name: {"mean": .5, "min": .5, "max": .5, "area_m2": clear}
            for name in ("NDVI", "NDMI")}
        # An old/foreign cached quality assertion is not serving authority.
        result["support_assessment"] = {"coverage_admission": "eligible", "representativeness": "validated"}
        receipt_path = cache / result["cache_files"]["receipt"]
        receipt_path.write_text(json.dumps(result))
        bounds = _request_identity(geometry, payload["provider_id"], None, payload["start_date"], payload["end_date"], 0, None)[1]
        ImageryStore(cache).put(result, bounds)
        captured.update(path=receipt_path, original=receipt_path.read_bytes())
        return result
    monkeypatch.setattr(service, "_run_worker", sparse_worker)
    fresh = _run_durable_job(client, field_id)["result"]
    assert fresh["status"] == "available"
    assessment = fresh["support_assessment"]
    assert assessment["qa_clear_fraction"] == pytest.approx(.01725)
    assert assessment["index_support"]["NDVI"]["valid_fraction"] == pytest.approx(.01725)
    assert assessment["coverage_admission"] == "not_assessed"
    assert assessment["representativeness"] == "not_assessed"
    assert assessment["evidence_role"] == "interpretation"
    assert any("scene-wide" in limitation for limitation in assessment["limitations"])
    monkeypatch.setattr(service, "_run_worker", lambda *args: pytest.fail("old cache launched worker"))
    cached = _run_durable_job(client, field_id)["result"]
    assert cached["cache_hit"] is True
    assert cached["chip_hash"] == fresh["chip_hash"]
    assert cached["support_assessment"] == assessment
    assert captured["path"].read_bytes() == captured["original"]


def test_water_flag_does_not_include_nodata(tmp_path):
    from agronomy_agent.imagery_receipts import validate_hls_receipt
    from types import SimpleNamespace
    geometry = {"type": "Polygon", "coordinates": [[[-103.15, 40.15], [-103.14, 40.15], [-103.14, 40.16], [-103.15, 40.15]]]}
    receipt = _worker(SimpleNamespace(), tmp_path, geometry, PAYLOAD)
    receipt["qa"].update(nodata_area_m2=900, water_flag_area_m2=3600)
    with pytest.raises(ValueError, match="index QA area breakdown"):
        validate_hls_receipt(receipt, geometry=geometry)


def test_runtime_readiness_does_not_treat_configuration_as_dependency_health(runtime, monkeypatch):
    client, field_id, settings = runtime
    monkeypatch.setattr(service, "_worker_health", lambda *args: {"status": "unavailable", "message": "Synthetic missing raster dependency"})
    result = client.get(f"/api/fields/{field_id}/imagery/analytics", headers=OWNER).json()
    assert result["configured"] is True
    assert result["status"] == "worker_unavailable"
    assert result["pixel_access"] == "not_live_verified"
    assert not any(provider["analysis"] for provider in result["providers"])


def test_python_worker_reuses_bounded_analysis_arguments(tmp_path, monkeypatch):
    settings = build_settings(
        db_path=tmp_path / "db", artifact_root=tmp_path / "a", imagery_cache_root=tmp_path / "c",
        imagery_worker_python=sys.executable, network_mode="offline",
    )

    def run(command, **kwargs):
        assert command[:4] == [sys.executable, "-m", "agronomy_agent.imagery_worker", "--geometry"]
        assert "--online" not in command
        assert command[command.index("--max-cache-bytes") + 1] == str(settings.imagery_cache_max_bytes)
        kwargs["stdout"].write(b'{"status":"blocked_offline"}')
        return type("Completed", (), {"returncode": 2})()

    monkeypatch.setattr(service, "_run_process", run)
    assert service._run_worker(settings, tmp_path / "c", {}, PAYLOAD)["status"] == "blocked_offline"


@pytest.mark.skipif(sys.platform != "darwin", reason="Darwin launches the imagery worker through posix_spawn")
def test_python_worker_closes_inheritable_parent_descriptors(tmp_path):
    import os
    import subprocess

    with (tmp_path / "private.txt").open("w") as handle:
        descriptor = handle.fileno()
        info = os.fstat(descriptor)
        os.set_inheritable(descriptor, True)
        check = """
import os, sys
try:
    observed = os.fstat(int(sys.argv[1]))
except OSError:
    sys.exit(0)
sys.exit((observed.st_dev, observed.st_ino) == (int(sys.argv[2]), int(sys.argv[3])))
"""
        result = service._run_process(
            [sys.executable, "-c", check, str(descriptor), str(info.st_dev), str(info.st_ino)],
            cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
        )
    assert result.returncode == 0, result.stderr.decode()


def test_mounted_app_uses_python_worker_for_health_and_overlay(tmp_path, monkeypatch):
    import base64
    import hashlib
    from subprocess import CompletedProcess

    from test_imagery_jobs import body

    settings = build_settings(
        db_path=tmp_path / "db", artifact_root=tmp_path / "a", imagery_cache_root=tmp_path / "c",
        imagery_worker_python=sys.executable, network_mode="online",
    )

    def run(command, **kwargs):
        assert command[0] == sys.executable
        if command[1:3] == ["-I", "-c"]:
            assert "rasterio" in command[3]
            return CompletedProcess(command, 0, b'{"scipy":"synthetic"}', b"")
        chip = "a" * 64
        assert command[1:4] == ["-m", "agronomy_agent.imagery_overlay", "--cache-root"]
        assert command[-2:] == ["--chip-hash", chip]
        assert kwargs["env"]["PYTHONPATH"] == str(service.REPO_ROOT / "src")
        result = {
            "chip_hash": chip, "source_preview_sha256": hashlib.sha256(b"fixture PNG").hexdigest(),
            "display_crs": "EPSG:3857", "display_resampling": "nearest",
            "bounds": [[40, -104], [41, -103]], "png_base64": base64.b64encode(b"\x89PNG\r\n\x1a\n").decode(),
        }
        kwargs["stdout"].write(json.dumps(result).encode())
        return CompletedProcess(command, 0)

    service._worker_health.cache_clear()
    monkeypatch.setattr(service, "_run_process", run)
    monkeypatch.setattr(service, "_run_worker", _worker)
    try:
        with TestClient(create_app(settings)) as client:
            field_id = client.post("/api/fields", headers=OWNER,
                json={"name": "Python worker fixture", "field": {}, "geometry": GEOMETRY}).json()["field"]["field_context_id"]
            ready = client.get(f"/api/fields/{field_id}/imagery/analytics", headers=OWNER).json()
            assert ready["status"] == "ready"
            assert all(provider["analysis"] for provider in ready["providers"])
            job = client.post(f"/api/fields/{field_id}/imagery-jobs", headers=OWNER,
                              json=body(client, field_id)).json()
            result = client.get(f"/api/imagery-jobs/{job['id']}/overlay", headers=OWNER)
            assert result.status_code == 200, result.text
            assert result.json()["current_geometry"] is True
    finally:
        service._worker_health.cache_clear()


def test_ndvi_map_reprojects_the_original_preview(monkeypatch, capsys):
    from types import SimpleNamespace

    from agronomy_agent import imagery_overlay, imagery_store

    png = b"verified native preview"
    grid = {"height": 1, "width": 1}
    store = SimpleNamespace(
        get_by_chip_hash=lambda chip_hash: {"grid": grid},
        preview_bytes=lambda chip_hash: png,
    )

    def reproject(image, source_grid):
        assert image == png
        assert source_grid == grid
        return {"display_crs": "EPSG:3857"}

    monkeypatch.setattr(imagery_store, "ImageryStore", lambda *args, **kwargs: store)
    monkeypatch.setattr(imagery_overlay, "reproject_preview", reproject)
    monkeypatch.setattr(sys, "argv", ["imagery_overlay", "--cache-root", "fixture", "--chip-hash", "a" * 64])
    imagery_overlay.main()
    overlay = json.loads(capsys.readouterr().out)
    assert overlay["index"] == "NDVI"
    assert overlay["color_scale"]["stops"] == [
        {"value": -1, "color": "#b93c5f"},
        {"value": 0, "color": "#5c912f"},
        {"value": 1, "color": "#00e600"},
    ]

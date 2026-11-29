"""Contract tests for local-first backend consolidation (Phase 2A + 2B)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agronomy_agent.server import deps as server_deps
from agronomy_agent.server.app import create_app
from agronomy_agent.server.settings import build_settings
from agronomy_agent.server.storage import imagery_job_store

OWNER = {"X-Agronomy-User-Email": "local-consolidation-owner@example.test"}

POLYGON_POINTS = [
    {"lat": 49.000, "lon": -100.000},
    {"lat": 49.000, "lon": -99.990},
    {"lat": 49.005, "lon": -99.990},
    {"lat": 49.005, "lon": -100.000},
]

GEOJSON_SQUARE = {
    "type": "Polygon",
    "coordinates": [
        [
            [-100.000, 49.000],
            [-99.985, 49.000],
            [-99.985, 49.008],
            [-100.000, 49.008],
            [-100.000, 49.000],
        ]
    ],
}


def test_canonical_fields_crud_partial_patch_geodesic_acres_and_revisions(tmp_path: Path) -> None:
    settings = build_settings(
        db_path=tmp_path / "fields.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    app = create_app(settings)
    client = TestClient(app)

    created = client.post(
        "/api/fields",
        headers=OWNER,
        json={
            "name": "North 40",
            "field": {"crop": "canola", "region": "Manitoba", "jurisdiction": "Manitoba"},
            "geometry": {"kind": "polygon", "points": POLYGON_POINTS},
        },
    )
    assert created.status_code == 201, created.text
    field = created.json()["field"]
    field_id = field["id"]
    assert field["geometry"]["kind"] == "polygon"
    assert field["geometry"]["acres"] > 80
    rev1 = imagery_job_store.current_geometry_revision(app.state.trace_store, field_id)
    assert rev1 is not None

    # Legacy /api/demo/fields alias is retired in favor of canonical /api/fields
    assert client.get("/api/demo/fields", headers=OWNER).status_code == 404
    canonical_list = client.get("/api/fields", headers=OWNER)
    assert canonical_list.status_code == 200
    assert any(item["id"] == field_id for item in canonical_list.json()["fields"])

    # Partial PATCH updates only the supplied name without clobbering crop/geometry
    renamed = client.patch(
        f"/api/fields/{field_id}",
        headers=OWNER,
        json={"name": "North 40 Renamed"},
    )
    assert renamed.status_code == 200, renamed.text
    renamed_field = renamed.json()["field"]
    assert renamed_field["name"] == "North 40 Renamed"
    assert renamed_field["crop"] == "canola"
    assert renamed_field["geometry"]["acres"] == field["geometry"]["acres"]

    # Updating geometry to GeoJSON recomputes geodesic acres and advances field_geometry_revisions
    updated_geo = client.patch(
        f"/api/fields/{field_id}",
        headers=OWNER,
        json={"geometry": {"kind": "geojson", "geojson": GEOJSON_SQUARE}},
    )
    assert updated_geo.status_code == 200, updated_geo.text
    geo_field = updated_geo.json()["field"]
    assert geo_field["geometry"]["kind"] == "geojson"
    assert geo_field["geometry"]["acres"] > field["geometry"]["acres"]
    rev2 = imagery_job_store.current_geometry_revision(app.state.trace_store, field_id)
    assert rev2 is not None and rev2 != rev1

    # Single-field GET and DELETE work on canonical /api/fields/{id}
    fetched = client.get(f"/api/fields/{field_id}", headers=OWNER)
    assert fetched.status_code == 200
    assert fetched.json()["field"]["name"] == "North 40 Renamed"

    deleted = client.delete(f"/api/fields/{field_id}", headers=OWNER)
    assert deleted.status_code == 200
    assert client.get(f"/api/fields/{field_id}", headers=OWNER).status_code == 404


def test_local_workspace_export_returns_private_v1_bundle(tmp_path: Path) -> None:
    settings = build_settings(
        db_path=tmp_path / "export.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    client = TestClient(create_app(settings))
    farm = client.post("/api/farms", headers=OWNER, json={"name": "Home Farm"})
    assert farm.status_code == 201, farm.text
    field = client.post(
        "/api/fields",
        headers=OWNER,
        json={"name": "Quarter 1", "field": {"crop": "wheat"}, "geometry": {"kind": "none"}},
    )
    assert field.status_code == 201, field.text
    field_id = field.json()["field"]["id"]
    import uuid

    event = client.post(
        f"/api/fields/{field_id}/records",
        headers=OWNER,
        json={
            "operation_id": str(uuid.uuid4()),
            "events": [{"event_type": "note", "payload": {"summary": "Emergence looks even"}}],
        },
    )
    assert event.status_code == 201, event.text
    session = client.post(
        "/api/sessions",
        headers=OWNER,
        json={"title": "Spring scouting", "consent": {}, "context": {"field_conversation_key": "general"}},
    )
    assert session.status_code == 200, session.text

    exported = client.get("/api/workspace/export", headers=OWNER)
    assert exported.status_code == 200, exported.text
    assert exported.headers.get("cache-control") == "private, no-store"
    body = exported.json()
    assert body["schema_version"] == "open_agronomy_agent.workspace_export.v1"
    assert len(body["farms"]) == 1
    assert len(body["fields"]) == 1
    assert body["fields"][0]["field"]["id"] == field_id
    assert len(body["fields"][0]["events"]) == 1
    assert len(body["sessions"]) == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/health"),
        ("GET", "/auth/me"),
        ("POST", "/auth/signup"),
        ("POST", "/auth/login"),
        ("GET", "/auth/oidc/login"),
        ("GET", "/account/export"),
        ("POST", "/orgs"),
        ("POST", "/workspaces"),
        ("POST", "/threads"),
        ("POST", "/chat/stream"),
        ("POST", "/field-contexts"),
        ("GET", "/eval-runs"),
        ("GET", "/change-proposals"),
        ("GET", "/admin/audit-events"),
        ("POST", "/image-rag/query"),
        ("POST", "/api/rum"),
        ("GET", "/api/benchmarks/open-agronomy/latest"),
        ("GET", "/api/phase5/sft-candidates"),
    ],
)
def test_retired_hosted_and_admin_routes_return_404(tmp_path: Path, method: str, path: str) -> None:
    settings = build_settings(
        db_path=tmp_path / "retired.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    client = TestClient(create_app(settings))
    response = client.request(method, path, headers=OWNER)
    assert response.status_code == 404, f"{method} {path} returned {response.status_code}"


def test_postgres_backend_and_env_vars_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="Postgres|SQLite|retired"):
        build_settings(
            db_path=tmp_path / "pg.sqlite3",
            artifact_root=tmp_path / "artifacts",
            database_backend="postgres",
        )
    with pytest.raises(ValueError, match="Postgres|SQLite|retired"):
        build_settings(
            db_path=tmp_path / "pg.sqlite3",
            artifact_root=tmp_path / "artifacts",
            database_url="postgresql://user:pass@localhost/db",
        )
    for env_var, value in (
        ("AGRONOMY_AGENT_DB_BACKEND", "postgres"),
        ("AGRONOMY_AGENT_DATABASE_URL", "postgresql://user:pass@localhost/db"),
    ):
        monkeypatch.setenv(env_var, value)
        with pytest.raises(ValueError, match="retired|Postgres|SQLite"):
            build_settings(db_path=tmp_path / "env.sqlite3", artifact_root=tmp_path / "artifacts")
        monkeypatch.delenv(env_var, raising=False)


def test_corpus_audit_reuses_verified_sqlite_receipt_across_cold_starts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "audit-cache.sqlite3"
    settings = build_settings(
        db_path=db_path,
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    server_deps._CORPUS_AUDIT_CACHE.clear()
    app1 = create_app(settings)
    first_audit_id = app1.state.app_context.settings.corpus_audit_id
    assert first_audit_id

    # Clear the in-process stat cache so a fresh create_app() must hit the verified SQLite receipt path.
    server_deps._CORPUS_AUDIT_CACHE.clear()
    calls = {"full_audit": 0}
    original_audit = server_deps.audit_runtime_corpora

    def counting_audit(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        calls["full_audit"] += 1
        return original_audit(*args, **kwargs)

    monkeypatch.setattr(server_deps, "audit_runtime_corpora", counting_audit)
    app2 = create_app(settings)
    assert app2.state.app_context.settings.corpus_audit_id == first_audit_id
    assert calls["full_audit"] == 0


def test_cookie_csrf_cannot_be_bypassed_by_authorization_or_dev_email_headers(tmp_path: Path) -> None:
    import hashlib
    import secrets

    raw_token = secrets.token_urlsafe(32)
    settings = build_settings(
        db_path=tmp_path / "csrf.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
        allow_local_dev_auth=False,
        local_pairing_token_sha256=hashlib.sha256(raw_token.encode("utf-8")).hexdigest(),
        oidc_session_secret="test-session-secret-0123456789abcdef",
    )
    client = TestClient(create_app(settings), base_url="https://127.0.0.1:8000")
    paired = client.post("/auth/local-pair", json={"token": raw_token})
    assert paired.status_code == 200, paired.text
    csrf_token = paired.json()["csrf_token"]
    assert client.cookies.get("agronomy_session")

    payload = {"name": "CSRF Test Field", "field": {}, "geometry": {"kind": "none"}}
    for spoofed_headers in (
        {},
        {"Authorization": "Bearer fake-token"},
        {"X-Agronomy-User-Email": "attacker@example.test"},
        {"Authorization": "Bearer fake", "X-Agronomy-User-Email": "attacker@example.test"},
    ):
        rejected = client.post("/api/fields", headers=spoofed_headers, json=payload)
        assert rejected.status_code == 403, f"expected 403 for {spoofed_headers}, got {rejected.status_code}"

    accepted = client.post("/api/fields", headers={"X-CSRF-Token": csrf_token}, json=payload)
    assert accepted.status_code == 201, accepted.text


def test_partial_geometry_patch_does_not_inherit_stale_priors_region_boundary_or_acreage(tmp_path: Path) -> None:
    settings = build_settings(
        db_path=tmp_path / "partial-patch.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    client = TestClient(create_app(settings))
    created = client.post(
        "/api/fields",
        headers=OWNER,
        json={
            "name": "South Quarter",
            "field": {"crop": "wheat", "acres": "85.0", "region": "Old Region"},
            "regionalContext": "Old Ecozone Label",
            "sourceBoundary": "Custom old boundary note",
            "geometry": {"kind": "polygon", "points": POLYGON_POINTS},
            "geoPriors": {
                "location_text": "Old location",
                "regional_intersections": [
                    {
                        "layer_id": "canada_ecozones",
                        "name": "Old Remote Ecozone",
                        "system": "Ecozone",
                        "code": "OLD_1",
                        "source": "official_arcgis_feature_service",
                        "confidence": 0.9,
                        "match_reason": "polygon intersection",
                    }
                ],
                "candidate_regions": [],
                "evidence": ["official_polygon_intersection"],
            },
        },
    )
    assert created.status_code == 201, created.text
    field_id = created.json()["field"]["id"]

    # Partial PATCH changing geometry must NOT inherit stale priors, label, sourceBoundary, or acres
    moved = client.patch(
        f"/api/fields/{field_id}",
        headers=OWNER,
        json={"geometry": {"kind": "geojson", "geojson": GEOJSON_SQUARE}},
    )
    assert moved.status_code == 200, moved.text
    moved_field = moved.json()["field"]
    assert moved_field["crop"] == "wheat"
    assert moved_field["acres"] != "85.0"
    assert abs(float(moved_field["acres"]) - moved_field["geometry"]["acres"]) < 0.05
    assert moved_field["regionalContext"] != "Old Ecozone Label"
    assert moved_field["sourceBoundary"] != "Custom old boundary note"
    remote_codes = [
        item.get("code")
        for item in (moved_field.get("geoPriors") or {}).get("regional_intersections", [])
        if isinstance(item, dict)
    ]
    assert "OLD_1" not in remote_codes

    # Clearing geometry to kind="none" clears stale acreage, priors, label, and sourceBoundary
    cleared = client.patch(
        f"/api/fields/{field_id}",
        headers=OWNER,
        json={"geometry": {"kind": "none"}},
    )
    assert cleared.status_code == 200, cleared.text
    cleared_field = cleared.json()["field"]
    assert cleared_field["geometry"] == {"kind": "none"}
    assert cleared_field["acres"] == ""
    assert cleared_field["regionalContext"] == "regional context pending"
    assert cleared_field["sourceBoundary"] != "Custom old boundary note"


def test_corpus_audit_cache_key_includes_rag_config_inode_ctime_and_corpus_release(tmp_path: Path) -> None:
    from agronomy_agent.corpus_governance import (
        CORPUS_AUDIT_IMPLEMENTATION_PATHS,
        runtime_corpus_stat_fingerprint,
    )
    from agronomy_agent.paths import repo_path

    assert "src/agronomy_agent/corpus_release.py" in CORPUS_AUDIT_IMPLEMENTATION_PATHS
    fp = runtime_corpus_stat_fingerprint(
        root=repo_path(".").resolve(),
        rag_config_path=repo_path("configs/rag.yaml").resolve(),
    )
    # Each stat entry has (path, exists, st_ino, st_size, st_mtime_ns, st_ctime_ns)
    entries = fp[2]
    assert entries and all(len(entry) == 6 for entry in entries)
    assert any(entry[0].endswith("src/agronomy_agent/corpus_release.py") and entry[1] is True for entry in entries)

    server_deps._CORPUS_AUDIT_CACHE.clear()
    settings = build_settings(
        db_path=tmp_path / "cache-key.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )
    create_app(settings)
    assert any(
        isinstance(key, tuple) and len(key) == 2 and key[0] == settings.default_rag_config
        for key in server_deps._CORPUS_AUDIT_CACHE
    )


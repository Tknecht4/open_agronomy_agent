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

    # Thin compatibility alias returns the same field
    demo_list = client.get("/api/demo/fields", headers=OWNER)
    assert demo_list.status_code == 200
    assert any(item["id"] == field_id for item in demo_list.json()["fields"])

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
    event = client.post(
        f"/api/fields/{field_id}/events",
        headers=OWNER,
        json={"event_type": "note", "payload": {"summary": "Emergence looks even"}},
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

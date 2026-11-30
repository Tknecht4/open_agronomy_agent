"""End-to-end HTTP tests for POST /api/workspace/backup and POST /api/workspace/restore."""

from __future__ import annotations

import io
import json
import re
import stat
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agronomy_agent.server.app import create_app
from agronomy_agent.server.services import workspace_backup_service
from agronomy_agent.server.settings import build_settings

OWNER = {"X-Agronomy-User-Email": "backup-owner@example.test"}
POLYGON = {
    "kind": "polygon",
    "points": [
        {"lat": 53.540, "lon": -113.500},
        {"lat": 53.540, "lon": -113.490},
        {"lat": 53.546, "lon": -113.490},
        {"lat": 53.546, "lon": -113.500},
    ],
}


@pytest.fixture
def settings(tmp_path: Path):
    return build_settings(
        db_path=tmp_path / "workspace.sqlite3",
        artifact_root=tmp_path / "artifacts",
        network_mode="offline",
    )


def _seed_workspace(client: TestClient, artifact_root: Path) -> dict[str, str]:
    farm_resp = client.post("/api/farms", headers=OWNER, json={"name": "North Prairie Farm"})
    assert farm_resp.status_code == 201, farm_resp.text
    farm_id = farm_resp.json()["id"]

    field_resp = client.post(
        "/api/fields",
        headers=OWNER,
        json={
            "name": "Home Quarter NW-14",
            "farmId": farm_id,
            "season": 2026,
            "field": {"crop": "Canola", "jurisdiction": "Alberta", "notes": "Clay loam ridge"},
            "geometry": POLYGON,
        },
    )
    assert field_resp.status_code == 201, field_resp.text
    field_id = field_resp.json()["field"]["id"]

    rec_resp = client.post(
        f"/api/fields/{field_id}/records",
        headers=OWNER,
        json={
            "operation_id": str(uuid.uuid4()),
            "events": [
                {
                    "event_type": "observation",
                    "occurred_at": "2026-06-12T15:00:00Z",
                    "payload": {"season": 2026, "summary": "Even canola emergence across north slope."},
                }
            ],
        },
    )
    assert rec_resp.status_code == 201, rec_resp.text

    session_resp = client.post(
        "/api/sessions",
        headers=OWNER,
        json={
            "title": "Canola stand assessment",
            "consent": {},
            "context": {"field_context_id": field_id, "field_season": 2026},
        },
    )
    assert session_resp.status_code == 200, session_resp.text
    session_id = session_resp.json()["session_id"]

    artifact_file = artifact_root / "notes" / "soil-test-receipt.txt"
    artifact_file.parent.mkdir(parents=True, exist_ok=True)
    artifact_file.write_text("synthetic-artifact-payload-v1\n", encoding="utf-8")

    return {"farm_id": farm_id, "field_id": field_id, "session_id": session_id}


def test_workspace_backup_mutate_restore_roundtrip(settings) -> None:
    with TestClient(create_app(settings)) as client:
        seeded = _seed_workspace(client, settings.artifact_root)

        # 1. Create downloadable backup archive
        backup_resp = client.post("/api/workspace/backup", headers=OWNER)
        assert backup_resp.status_code == 200, backup_resp.text
        assert backup_resp.headers["content-type"].startswith("application/zip")
        assert backup_resp.headers["cache-control"] == "private, no-store"
        disposition = backup_resp.headers["content-disposition"]
        assert re.search(r'filename="open-agronomy-backup-\d{8}-\d{6}\.zip"', disposition), disposition

        backup_bytes = backup_resp.content
        with zipfile.ZipFile(io.BytesIO(backup_bytes), mode="r") as zf:
            names = set(zf.namelist())
            assert "backup_manifest.json" in names
            assert "backup_manifest.sha256" in names
            assert "cockpit.sqlite3" in names
            assert "artifacts/notes/soil-test-receipt.txt" in names

        # 2. Heavily mutate/delete live workspace state & artifacts
        deleted = client.delete(f"/api/fields/{seeded['field_id']}", headers=OWNER)
        assert deleted.status_code == 200, deleted.text
        garbage_farm = client.post("/api/farms", headers=OWNER, json={"name": "Temporary Garbage Farm"})
        assert garbage_farm.status_code == 201
        garbage_field = client.post(
            "/api/fields",
            headers=OWNER,
            json={"name": "Disposable Field", "field": {"crop": "Oats"}, "geometry": {"kind": "none"}},
        )
        assert garbage_field.status_code == 201
        garbage_session = client.post(
            "/api/sessions",
            headers=OWNER,
            json={"title": "Disposable chat", "consent": {}, "context": {}},
        )
        assert garbage_session.status_code == 200
        (settings.artifact_root / "notes" / "soil-test-receipt.txt").write_text("mutated\n", encoding="utf-8")

        assert len(client.get("/api/fields", headers=OWNER).json()["fields"]) == 1
        assert client.get("/api/fields", headers=OWNER).json()["fields"][0]["name"] == "Disposable Field"

        # 3. Restore from the backup archive against the SAME live server
        restore_resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("backup.zip", backup_bytes, "application/zip")},
        )
        assert restore_resp.status_code == 200, restore_resp.text
        receipt = restore_resp.json()
        assert receipt["restored"] is True
        assert receipt["backup_id"]
        assert receipt["counts"]["farms"] == 1
        assert receipt["counts"]["fields"] == 1
        assert receipt["counts"]["records"] == 1
        assert receipt["counts"]["sessions"] == 1

        # 4. Verify live server immediately serves restored state with no restart
        farms = client.get("/api/farms", headers=OWNER).json()["farms"]
        assert [farm["name"] for farm in farms] == ["North Prairie Farm"]

        fields = client.get("/api/fields", headers=OWNER).json()["fields"]
        assert len(fields) == 1
        restored_field = fields[0]
        assert restored_field["id"] == seeded["field_id"]
        assert restored_field["name"] == "Home Quarter NW-14"
        assert restored_field["geometry"]["kind"] == "polygon"
        assert len(restored_field["geometry"]["points"]) == 4

        records = client.get("/api/records", headers=OWNER).json()["events"]
        assert len(records) == 1
        assert "Even canola emergence" in records[0]["payload"]["summary"]

        sessions = client.get("/api/sessions", headers=OWNER).json()
        assert [session["title"] for session in sessions] == ["Canola stand assessment"]

        assert (settings.artifact_root / "notes" / "soil-test-receipt.txt").read_text(encoding="utf-8") == (
            "synthetic-artifact-payload-v1\n"
        )

        # 5. Confirm live reconnected SQLite connection accepts new writes cleanly
        post_restore_farm = client.post("/api/farms", headers=OWNER, json={"name": "Post-Restore South Farm"})
        assert post_restore_farm.status_code == 201, post_restore_farm.text
        assert len(client.get("/api/farms", headers=OWNER).json()["farms"]) == 2


def _make_zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for entry, data in entries:
            zf.writestr(entry, data)
    return buf.getvalue()


def test_workspace_restore_rejects_zip_slip_symlinks_and_tampered_archives(settings, monkeypatch) -> None:
    with TestClient(create_app(settings)) as client:
        seeded = _seed_workspace(client, settings.artifact_root)
        valid_backup = client.post("/api/workspace/backup", headers=OWNER).content

        # 1. Zip-slip traversal
        zip_slip = _make_zip([("../escaped.txt", b"pwned")])
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("slip.zip", zip_slip, "application/zip")},
        )
        assert resp.status_code == 400

        # 2. Absolute path entry
        abs_zip = _make_zip([("/etc/passwd", b"nope")])
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("abs.zip", abs_zip, "application/zip")},
        )
        assert resp.status_code == 400

        # 3. Symlink entry
        symlink_info = zipfile.ZipInfo("artifacts/evil-link")
        symlink_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        symlink_zip = _make_zip([(symlink_info, b"/etc/passwd")])
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("symlink.zip", symlink_zip, "application/zip")},
        )
        assert resp.status_code == 400

        # 4. Non-zip corrupt bytes
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("garbage.zip", b"definitely-not-a-zip", "application/zip")},
        )
        assert resp.status_code == 400

        # 5. Valid zip but missing backup manifest
        non_backup = _make_zip([("hello.txt", b"hello world")])
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("other.zip", non_backup, "application/zip")},
        )
        assert resp.status_code == 422

        # 6. Tampered SQLite payload inside otherwise valid backup
        tampered_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_backup), mode="r") as src, zipfile.ZipFile(
            tampered_buf, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "cockpit.sqlite3":
                    data = data[:-4] + b"XXXX"
                dst.writestr(info, data)
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("tampered-db.zip", tampered_buf.getvalue(), "application/zip")},
        )
        assert resp.status_code == 422

        # 7. Tampered manifest JSON
        tampered_manifest_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_backup), mode="r") as src, zipfile.ZipFile(
            tampered_manifest_buf, mode="w", compression=zipfile.ZIP_DEFLATED
        ) as dst:
            for info in src.infolist():
                data = src.read(info.filename)
                if info.filename == "backup_manifest.json":
                    parsed = json.loads(data.decode("utf-8"))
                    parsed["backup_id"] = "tampered-id"
                    data = (json.dumps(parsed) + "\n").encode("utf-8")
                dst.writestr(info, data)
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("tampered-manifest.zip", tampered_manifest_buf.getvalue(), "application/zip")},
        )
        assert resp.status_code == 422

        # 8. Oversize uncompressed payload rejected fail-closed
        monkeypatch.setattr(workspace_backup_service, "MAX_WORKSPACE_BACKUP_UNCOMPRESSED_BYTES", 1024)
        oversized = _make_zip([("big.bin", b"A" * 2048)])
        resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("bomb.zip", oversized, "application/zip")},
        )
        assert resp.status_code == 400

        # Live workspace must be 100% untouched after all rejected attempts
        fields = client.get("/api/fields", headers=OWNER).json()["fields"]
        assert len(fields) == 1
        assert fields[0]["id"] == seeded["field_id"]
        assert fields[0]["name"] == "Home Quarter NW-14"


def test_workspace_backup_restore_handles_empty_artifacts_directory(settings) -> None:
    with TestClient(create_app(settings)) as client:
        backup_resp = client.post("/api/workspace/backup", headers=OWNER)
        assert backup_resp.status_code == 200, backup_resp.text
        created = client.post("/api/farms", headers=OWNER, json={"name": "Transient Farm"})
        assert created.status_code == 201
        restore_resp = client.post(
            "/api/workspace/restore",
            headers=OWNER,
            files={"file": ("empty-artifacts.zip", backup_resp.content, "application/zip")},
        )
        assert restore_resp.status_code == 200, restore_resp.text
        assert restore_resp.json()["counts"]["farms"] == 0
        assert client.get("/api/farms", headers=OWNER).json()["farms"] == []


def test_http_knowledge_coverage_reports_installed_corpora_and_graphs(settings) -> None:
    with TestClient(create_app(settings)) as client:
        resp = client.get("/api/knowledge/coverage", headers=OWNER)
        assert resp.status_code == 200, resp.text
        payload = resp.json()
        assert payload["status"] == "ready"
        assert payload["available"] is True
        assert payload["knowledge_coverage_ready"] is True
        assert payload["store_id"] == "offline-agronomy"
        assert payload["total_documents"] > 0
        assert payload["corpora"]
        assert all({"id", "label", "jurisdiction", "row_count", "status"} <= set(c) for c in payload["corpora"])
        assert payload["knowledge_graphs"]
        assert all({"id", "label", "node_count", "edge_count", "status"} <= set(g) for g in payload["knowledge_graphs"])

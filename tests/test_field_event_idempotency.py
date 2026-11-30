from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from agronomy_agent.server.app import create_app
from agronomy_agent.server.settings import build_settings
from agronomy_agent.server.storage.db import TraceStore
from agronomy_agent.server.storage.backup import create_backup, restore_backup


OWNER = {"X-Agronomy-User-Email": "retry-owner@example.test"}
OUTSIDER = {"X-Agronomy-User-Email": "retry-outsider@example.test"}


def runtime(tmp_path):
    settings = build_settings(db_path=tmp_path / "retry.sqlite3", artifact_root=tmp_path / "artifacts", network_mode="offline")
    return TestClient(create_app(settings)), settings


def field(client):
    response = client.post("/api/fields", headers=OWNER, json={"name": "Retry field", "field": {}, "geometry": {"kind": "none"}})
    assert response.status_code == 201, response.text
    return response.json()["field"]["field_context_id"]


def payload(operation_id=None):
    return {"event_type": "observation", "payload": {"summary": "Scouted north edge"},
            **({"client_operation_id": operation_id} if operation_id else {})}


def bundle_payload(operation_id=None, summary="Scouted north edge"):
    return {
        "operation_id": operation_id or str(uuid4()),
        "events": [{"event_type": "observation", "payload": {"summary": summary}}],
    }


def test_response_loss_retry_and_restart_return_one_durable_record_bundle(tmp_path):
    client, settings = runtime(tmp_path)
    field_id = field(client)
    path = f"/api/fields/{field_id}/records"
    request = bundle_payload(str(uuid4()))
    first = client.post(path, headers=OWNER, json=request)
    assert first.status_code == 201, first.text
    retry = client.post(path, headers=OWNER, json=request)
    assert retry.status_code == 201, retry.text
    assert retry.json()["events"] == first.json()["events"]
    client.close()
    reopened = TestClient(create_app(settings))
    after_restart = reopened.post(path, headers=OWNER, json=request)
    assert after_restart.json()["events"] == first.json()["events"]
    history = reopened.get(f"/api/fields/{field_id}/history", headers=OWNER).json()
    assert history["event_count"] == 1
    assert history["event_chain"]["valid"] is True
    reopened.close()


def test_distinct_ids_preserve_legitimate_identical_saves(tmp_path):
    client, _ = runtime(tmp_path)
    field_id = field(client)
    path = f"/api/fields/{field_id}/records"
    responses = [client.post(path, headers=OWNER, json=bundle_payload(str(uuid4()))) for _ in range(3)]
    assert len({response.json()["events"][0]["id"] for response in responses}) == 3
    assert client.get(f"/api/fields/{field_id}/history", headers=OWNER).json()["event_count"] == 3
    client.close()


def test_conflicting_reuse_and_authorization_do_not_mutate_history(tmp_path):
    client, _ = runtime(tmp_path)
    first_field = field(client)
    request = bundle_payload(str(uuid4()))
    path = f"/api/fields/{first_field}/records"
    accepted = client.post(path, headers=OWNER, json=request)
    assert accepted.status_code == 201, accepted.text
    changed = bundle_payload(request["operation_id"], summary="Changed contents")
    conflict = client.post(path, headers=OWNER, json=changed)
    assert conflict.status_code == 409, conflict.text
    assert client.post(path, headers=OUTSIDER, json=request).status_code == 403
    assert client.post(path, headers=OWNER, json={**request, "operation_id": "invalid"}).status_code == 422
    assert client.get(f"/api/fields/{first_field}/history", headers=OWNER).json()["events"] == accepted.json()["events"]
    assert client.delete(f"/api/fields/{first_field}", headers=OWNER).status_code == 200
    assert client.post(path, headers=OWNER, json=request).status_code == 404
    client.close()


def test_independent_sqlite_handles_serialize_operation_and_event_receipt(tmp_path):
    database = tmp_path / "writers.sqlite3"
    store = TraceStore(database)
    field_record = store.create_phase4_field_context(workspace={"id": "workspace", "organization_id": "org"}, created_by_user_id="actor", payload={"display_name": "Field", "region_text": ""})
    stores = [TraceStore(database) for _ in range(2)]
    request = payload(str(uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda candidate: candidate.append_phase4_field_event(field_context=field_record, recorded_by_user_id="actor", payload=request), stores))
    assert results[0]["id"] == results[1]["id"]
    assert len(store.list_phase4_field_events(field_record["id"])) == 1
    assert store.verify_phase4_field_event_chain(field_record["id"])["valid"]
    for handle in [store, *stores]:
        handle._conn.close()


def test_operation_mapping_failure_rolls_back_event_and_audit_before_retry(tmp_path):
    store = TraceStore(tmp_path / "atomic.sqlite3")
    record = store.create_phase4_field_context(workspace={"id": "workspace", "organization_id": "org"}, created_by_user_id="actor", payload={"display_name": "Field", "region_text": ""})
    request = payload(str(uuid4()))
    with store._cursor() as cursor:
        cursor.execute("""CREATE TRIGGER synthetic_operation_failure BEFORE INSERT ON phase4_field_event_operations
                          BEGIN SELECT RAISE(ABORT, 'synthetic receipt failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic receipt failure"):
        store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request)
    assert store.list_phase4_field_events(record["id"]) == []
    with store._cursor() as cursor:
        assert cursor.execute("SELECT COUNT(*) FROM phase4_field_event_operations").fetchone()[0] == 0
        assert cursor.execute("SELECT COUNT(*) FROM phase4_audit_events WHERE event_type = 'field_event.appended'").fetchone()[0] == 0
        cursor.execute("DROP TRIGGER synthetic_operation_failure")
    accepted = store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request)
    assert store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request) == accepted
    with store._cursor() as cursor:
        assert cursor.execute("SELECT COUNT(*) FROM phase4_field_event_operations").fetchone()[0] == 1
        assert cursor.execute("SELECT COUNT(*) FROM phase4_audit_events WHERE event_type = 'field_event.appended'").fetchone()[0] == 1
    store._conn.close()


def test_operation_identifiers_are_actor_scoped(tmp_path):
    store = TraceStore(tmp_path / "actors.sqlite3")
    record = store.create_phase4_field_context(workspace={"id": "workspace", "organization_id": "org"}, created_by_user_id="actor", payload={"display_name": "Field", "region_text": ""})
    request = payload(str(uuid4()))
    first = store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request)
    second = store.append_phase4_field_event(field_context=record, recorded_by_user_id="other-actor", payload=request)
    assert first["id"] != second["id"]
    assert store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request) == first
    assert store.append_phase4_field_event(field_context=record, recorded_by_user_id="other-actor", payload=request) == second
    assert store.verify_phase4_field_event_chain(record["id"])["valid"]
    store._conn.close()


def test_existing_database_startup_adds_receipts_without_rewriting_events(tmp_path):
    database = tmp_path / "legacy.sqlite3"
    store = TraceStore(database)
    record = store.create_phase4_field_context(workspace={"id": "workspace", "organization_id": "org"}, created_by_user_id="actor", payload={"display_name": "Field", "region_text": ""})
    original = store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=payload())
    with store._cursor() as cursor:
        cursor.execute("DROP TABLE phase4_field_event_operations")
    store._conn.close()
    migrated = TraceStore(database)
    assert migrated.get_phase4_field_event(original["id"]) == original
    request = payload(str(uuid4()))
    accepted = migrated.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request)
    assert migrated.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request) == accepted
    assert len(migrated.list_phase4_field_events(record["id"])) == 2
    assert migrated.verify_phase4_field_event_chain(record["id"])["valid"]
    migrated._conn.close()


def test_backup_restore_retains_the_event_and_its_retry_receipt(tmp_path):
    database = tmp_path / "original.sqlite3"
    artifacts = tmp_path / "original-artifacts"
    artifacts.mkdir()
    store = TraceStore(database)
    record = store.create_phase4_field_context(workspace={"id": "workspace", "organization_id": "org"}, created_by_user_id="actor", payload={"display_name": "Field", "region_text": ""})
    request = payload(str(uuid4()))
    accepted = store.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request)
    store._conn.close()
    backup = create_backup(db_path=database, artifact_root=artifacts, backup_root=tmp_path / "backups")
    restored_path = tmp_path / "restored.sqlite3"
    restore_backup(backup_dir=backup.backup_dir, target_db_path=restored_path, target_artifact_root=tmp_path / "restored-artifacts")
    restored = TraceStore(restored_path)
    assert restored.append_phase4_field_event(field_context=record, recorded_by_user_id="actor", payload=request) == accepted
    assert len(restored.list_phase4_field_events(record["id"])) == 1
    assert restored.verify_phase4_field_event_chain(record["id"])["valid"]
    restored._conn.close()

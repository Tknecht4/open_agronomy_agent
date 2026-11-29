from __future__ import annotations

import hashlib
import uuid
from typing import Any

from agronomy_agent.field_events import (
    FIELD_EVENT_TYPES,
    FieldEventOperationConflict,
    field_event_integrity_sha256,
    field_event_sync_export,
    validate_field_event_fast_forward,
    verify_field_event_chain,
)
from agronomy_agent.field_measurements import validate_field_event_payload
from agronomy_agent.server.services.field_context_quality import evaluate_field_context_quality
from agronomy_agent.server.storage.farm_store import record_geometry
from agronomy_agent.server.storage.sqlite_base import _as_json, _from_json, _now


class FieldStoreMixin:
    """SQLite persistence for local field contexts and append-only field events."""

    def create_phase4_field_context(
        self,
        *,
        workspace: dict[str, Any],
        created_by_user_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        now = _now()
        field_context_id = self._new_uuid()
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO phase4_field_contexts(
                    id, organization_id, workspace_id, created_by_user_id, display_name, region_text,
                    country, province_state, county_rm, crop_current, crop_year, soil_series_or_texture,
                    drainage_class, irrigation_status, soil_test_summary, crop_rotation_notes, management_notes,
                    known_constraints, sensitivity, metadata, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    field_context_id,
                    workspace["organization_id"],
                    workspace["id"],
                    created_by_user_id,
                    payload["display_name"],
                    payload["region_text"],
                    payload.get("country"),
                    payload.get("province_state"),
                    payload.get("county_rm"),
                    payload.get("crop_current"),
                    payload.get("crop_year"),
                    payload.get("soil_series_or_texture"),
                    payload.get("drainage_class"),
                    payload.get("irrigation_status"),
                    payload.get("soil_test_summary"),
                    payload.get("crop_rotation_notes"),
                    payload.get("management_notes"),
                    _as_json(payload.get("known_constraints", [])),
                    payload.get("sensitivity", "medium"),
                    _as_json(payload.get("metadata", {})),
                    now,
                    now,
                ),
            )
            record_geometry(cursor, field_context_id, workspace["id"], payload.get("metadata", {}).get("open_agronomy_agent", {}))
        return self.get_phase4_field_context(field_context_id) or {}

    def list_phase4_field_contexts(self, workspace_id: str) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            rows = cursor.execute(
                "SELECT * FROM phase4_field_contexts WHERE workspace_id = ? AND deleted_at IS NULL ORDER BY created_at DESC",
                (workspace_id,),
            ).fetchall()
            return [self._normalize_phase4_field_context(dict(row)) for row in rows]

    def get_phase4_field_context(self, field_context_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT * FROM phase4_field_contexts WHERE id = ? AND deleted_at IS NULL",
                (field_context_id,),
            ).fetchone()
            return self._normalize_phase4_field_context(dict(row)) if row else None

    def update_phase4_field_context(
        self,
        *,
        field_context_id: str,
        actor_user_id: str,
        payload: dict[str, Any],
        expected_updated_at: str | None = None,
    ) -> dict[str, Any] | None:
        current = self.get_phase4_field_context(field_context_id)
        if not current:
            return None
        allowed_fields = {
            "display_name",
            "region_text",
            "country",
            "province_state",
            "county_rm",
            "crop_current",
            "crop_year",
            "soil_series_or_texture",
            "drainage_class",
            "irrigation_status",
            "soil_test_summary",
            "crop_rotation_notes",
            "management_notes",
            "known_constraints",
            "sensitivity",
            "metadata",
        }
        updates = {key: value for key, value in payload.items() if key in allowed_fields}
        if not updates:
            return current
        now = _now()
        assignments = [f"{key} = ?" for key in updates]
        params = [_as_json(value) if key in {"known_constraints", "metadata"} else value for key, value in updates.items()]
        params.extend([now, field_context_id])
        precondition = ""
        if expected_updated_at is not None:
            precondition = " AND updated_at = ?"
            params.append(expected_updated_at)
        with self._cursor() as cursor:
            cursor.execute(
                f"""
                UPDATE phase4_field_contexts
                SET {", ".join(assignments)}, updated_at = ?
                WHERE id = ? AND deleted_at IS NULL{precondition}
                """,
                params,
            )
            if cursor.rowcount != 1 and expected_updated_at is not None:
                raise ValueError("Field changed. Reload before saving.")
            if "metadata" in updates:
                record_geometry(cursor, field_context_id, current["workspace_id"], updates["metadata"].get("open_agronomy_agent", {}))
            self._insert_phase4_audit(
                cursor,
                event_type="field_context.updated",
                actor_user_id=actor_user_id,
                organization_id=current["organization_id"],
                workspace_id=current["workspace_id"],
                target_type="field_context",
                target_id=field_context_id,
                payload={"updated_fields": sorted(updates)},
                created_at=now,
            )
        return self.get_phase4_field_context(field_context_id)

    def delete_phase4_field_context(self, *, field_context_id: str, deleted_by_user_id: str) -> dict[str, Any] | None:
        current = self.get_phase4_field_context(field_context_id)
        if not current:
            return None
        now = _now()
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE phase4_field_contexts SET deleted_at = ?, updated_at = ? WHERE id = ? AND deleted_at IS NULL",
                (now, now, field_context_id),
            )
            self._insert_phase4_audit(
                cursor,
                event_type="field_context.deleted",
                actor_user_id=deleted_by_user_id,
                organization_id=current["organization_id"],
                workspace_id=current["workspace_id"],
                target_type="field_context",
                target_id=field_context_id,
                payload={"display_name": current["display_name"], "region_text": current["region_text"]},
                created_at=now,
            )
        deleted = dict(current)
        deleted["deleted_at"] = now
        deleted["updated_at"] = now
        return deleted

    def _normalize_phase4_field_context(self, raw: dict[str, Any]) -> dict[str, Any]:
        normalized = {
            "id": raw["id"],
            "organization_id": raw["organization_id"],
            "workspace_id": raw["workspace_id"],
            "created_by_user_id": raw["created_by_user_id"],
            "display_name": raw["display_name"],
            "region_text": raw["region_text"],
            "country": raw["country"],
            "province_state": raw["province_state"],
            "county_rm": raw["county_rm"],
            "crop_current": raw["crop_current"],
            "crop_year": raw["crop_year"],
            "soil_series_or_texture": raw["soil_series_or_texture"],
            "drainage_class": raw["drainage_class"],
            "irrigation_status": raw["irrigation_status"],
            "soil_test_summary": raw["soil_test_summary"],
            "crop_rotation_notes": raw["crop_rotation_notes"],
            "management_notes": raw["management_notes"],
            "known_constraints": _from_json(raw["known_constraints"], []),
            "sensitivity": raw["sensitivity"],
            "metadata": _from_json(raw["metadata"], {}),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
            "deleted_at": raw["deleted_at"],
        }
        normalized["quality_meter"] = evaluate_field_context_quality(normalized)
        return normalized

    def append_phase4_field_event(
        self,
        *,
        field_context: dict[str, Any],
        recorded_by_user_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        event_type = str(payload.get("event_type") or "")
        corrects_event_id = str(payload["corrects_event_id"]) if payload.get("corrects_event_id") else None
        if event_type not in FIELD_EVENT_TYPES:
            raise ValueError(f"unsupported field event type: {event_type}")
        if (event_type == "correction") != bool(corrects_event_id):
            raise ValueError("correction events must identify exactly one corrected field event")
        validate_field_event_payload(payload.get("payload"))

        operation_id = (
            str(uuid.UUID(str(payload["client_operation_id"])))
            if payload.get("client_operation_id")
            else None
        )
        request_sha256 = (
            hashlib.sha256(
                _as_json(
                    {
                        key: value
                        for key, value in payload.items()
                        if key
                        not in {
                            "client_operation_id",
                            "expected_actor_user_id",
                            "expected_workspace_id",
                            "expected_operation_protocol",
                        }
                    }
                ).encode("utf-8")
            ).hexdigest()
            if operation_id
            else None
        )

        event_id = self._new_uuid()
        with self._field_event_lock:
            with self._cursor() as cursor:
                if not self._conn.in_transaction:
                    cursor.execute("BEGIN IMMEDIATE")
                if operation_id:
                    prior = cursor.execute(
                        """SELECT field_context_id, request_sha256, event_id
                        FROM phase4_field_event_operations
                        WHERE recorded_by_user_id = ? AND client_operation_id = ?""",
                        (recorded_by_user_id, operation_id),
                    ).fetchone()
                    if prior:
                        if prior["field_context_id"] != field_context["id"] or prior["request_sha256"] != request_sha256:
                            raise FieldEventOperationConflict(
                                "This field-record operation identifier was already used for a different request."
                            )
                        saved = self.get_phase4_field_event(prior["event_id"])
                        if not saved:
                            raise ValueError("field-record operation receipt has no saved event")
                        return saved
                recorded_at = _now()
                occurred_at = str(payload.get("occurred_at") or recorded_at)
                previous = cursor.execute(
                    """
                    SELECT integrity_sha256
                    FROM phase4_field_events
                    WHERE field_context_id = ?
                    ORDER BY recorded_at DESC, id DESC
                    LIMIT 1
                    """,
                    (field_context["id"],),
                ).fetchone()
                if corrects_event_id:
                    corrected = cursor.execute(
                        "SELECT id FROM phase4_field_events WHERE id = ? AND field_context_id = ?",
                        (corrects_event_id, field_context["id"]),
                    ).fetchone()
                    if not corrected:
                        raise ValueError("corrected field event does not exist in this field")
                event = {
                    "id": event_id,
                    "organization_id": field_context["organization_id"],
                    "workspace_id": field_context["workspace_id"],
                    "field_context_id": field_context["id"],
                    "recorded_by_user_id": recorded_by_user_id,
                    "event_type": event_type,
                    "occurred_at": occurred_at,
                    "payload": dict(payload.get("payload") or {}),
                    "provenance": dict(payload.get("provenance") or {}),
                    "corrects_event_id": corrects_event_id,
                    "previous_event_sha256": previous["integrity_sha256"] if previous else None,
                    "recorded_at": recorded_at,
                }
                event["integrity_sha256"] = field_event_integrity_sha256(event)
                cursor.execute(
                    """
                    INSERT INTO phase4_field_events(
                        id, organization_id, workspace_id, field_context_id, recorded_by_user_id,
                        event_type, occurred_at, payload, provenance, corrects_event_id,
                        previous_event_sha256, integrity_sha256, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event["id"],
                        event["organization_id"],
                        event["workspace_id"],
                        event["field_context_id"],
                        event["recorded_by_user_id"],
                        event["event_type"],
                        event["occurred_at"],
                        _as_json(event["payload"]),
                        _as_json(event["provenance"]),
                        event["corrects_event_id"],
                        event["previous_event_sha256"],
                        event["integrity_sha256"],
                        event["recorded_at"],
                    ),
                )
                self._insert_phase4_audit(
                    cursor,
                    event_type="field_event.appended",
                    actor_user_id=recorded_by_user_id,
                    organization_id=field_context["organization_id"],
                    workspace_id=field_context["workspace_id"],
                    target_type="field_event",
                    target_id=event_id,
                    payload={
                        "field_context_id": field_context["id"],
                        "field_event_type": event_type,
                        "integrity_sha256": event["integrity_sha256"],
                        "corrects_event_id": corrects_event_id,
                    },
                    created_at=recorded_at,
                )
                if operation_id:
                    cursor.execute(
                        """INSERT INTO phase4_field_event_operations
                        (recorded_by_user_id, client_operation_id, field_context_id, request_sha256, event_id)
                        VALUES (?, ?, ?, ?, ?)""",
                        (recorded_by_user_id, operation_id, field_context["id"], request_sha256, event_id),
                    )
        return self.get_phase4_field_event(event_id) or {}

    def get_phase4_field_event(self, event_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM phase4_field_events WHERE id = ?", (event_id,)).fetchone()
            return self._normalize_phase4_field_event(dict(row)) if row else None

    def list_phase4_field_events(self, field_context_id: str) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            rows = cursor.execute(
                "SELECT * FROM phase4_field_events WHERE field_context_id = ? ORDER BY recorded_at, id",
                (field_context_id,),
            ).fetchall()
            return [self._normalize_phase4_field_event(dict(row)) for row in rows]

    def verify_phase4_field_event_chain(self, field_context_id: str) -> dict[str, Any]:
        return verify_field_event_chain(self.list_phase4_field_events(field_context_id))

    def export_phase4_field_event_sync(
        self,
        field_context_id: str,
        *,
        after_sha256: str | None = None,
    ) -> dict[str, Any]:
        return field_event_sync_export(
            self.list_phase4_field_events(field_context_id),
            field_context_id=field_context_id,
            after_sha256=after_sha256,
        )

    def import_phase4_field_event_sync(
        self,
        *,
        field_context: dict[str, Any],
        syncing_user_id: str,
        source_device_id: str,
        base_head_sha256: str | None,
        events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        for event in events:
            validate_field_event_payload(event.get("payload"))
        with self._field_event_lock:
            with self._cursor() as cursor:
                cursor.execute("BEGIN IMMEDIATE")
                rows = cursor.execute(
                    "SELECT * FROM phase4_field_events WHERE field_context_id = ? ORDER BY recorded_at, id",
                    (field_context["id"],),
                ).fetchall()
                local = [self._normalize_phase4_field_event(dict(row)) for row in rows]
                validation = validate_field_event_fast_forward(
                    local_events=local,
                    incoming_events=events,
                    field_context=field_context,
                    syncing_user_id=syncing_user_id,
                    base_head_sha256=base_head_sha256,
                )
                if validation["status"] == "already_applied":
                    return {
                        "schema_version": "open_agronomy_agent.field_event_sync_result.v1",
                        "status": "already_applied",
                        "field_context_id": field_context["id"],
                        "source_device_id": source_device_id,
                        "imported_event_count": 0,
                        "chain": verify_field_event_chain(local),
                        "boundary": (
                            "Idempotent fast-forward retry; no event was duplicated. source_device_id is "
                            "an operator-supplied label, not device attestation."
                        ),
                    }
                for event in validation["events"]:
                    cursor.execute(
                        """
                        INSERT INTO phase4_field_events(
                            id, organization_id, workspace_id, field_context_id, recorded_by_user_id,
                            event_type, occurred_at, payload, provenance, corrects_event_id,
                            previous_event_sha256, integrity_sha256, recorded_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            event["id"],
                            event["organization_id"],
                            event["workspace_id"],
                            event["field_context_id"],
                            event["recorded_by_user_id"],
                            event["event_type"],
                            event["occurred_at"],
                            _as_json(event["payload"]),
                            _as_json(event["provenance"]),
                            event.get("corrects_event_id"),
                            event.get("previous_event_sha256"),
                            event["integrity_sha256"],
                            event["recorded_at"],
                        ),
                    )
                self._insert_phase4_audit(
                    cursor,
                    event_type="field_event.sync_imported",
                    actor_user_id=syncing_user_id,
                    organization_id=field_context["organization_id"],
                    workspace_id=field_context["workspace_id"],
                    target_type="field_context",
                    target_id=field_context["id"],
                    payload={
                        "source_device_id": source_device_id,
                        "base_head_sha256": base_head_sha256,
                        "result_head_sha256": validation["result_head_sha256"],
                        "imported_event_count": validation["event_count"],
                        "accepted_full_prefix": validation["accepted_full_prefix"],
                    },
                    created_at=_now(),
                )
                combined = [*local, *validation["events"]]
        return {
            "schema_version": "open_agronomy_agent.field_event_sync_result.v1",
            "status": "imported",
            "field_context_id": field_context["id"],
            "source_device_id": source_device_id,
            "imported_event_count": validation["event_count"],
            "accepted_full_prefix": validation["accepted_full_prefix"],
            "chain": verify_field_event_chain(combined),
            "boundary": (
                "Imported as one atomic fast-forward batch. source_device_id is an operator-supplied label, "
                "not device attestation; divergent branches require human reconciliation."
            ),
        }

    @staticmethod
    def _normalize_phase4_field_event(raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "schema_version": "open_agronomy_agent.field_event.v1",
            "id": raw["id"],
            "organization_id": raw["organization_id"],
            "workspace_id": raw["workspace_id"],
            "field_context_id": raw["field_context_id"],
            "recorded_by_user_id": raw.get("recorded_by_user_id"),
            "event_type": raw["event_type"],
            "occurred_at": raw.get("occurred_at"),
            "payload": _from_json(raw.get("payload"), {}),
            "provenance": _from_json(raw.get("provenance"), {}),
            "corrects_event_id": raw.get("corrects_event_id"),
            "previous_event_sha256": raw.get("previous_event_sha256"),
            "integrity_sha256": raw["integrity_sha256"],
            "recorded_at": raw["recorded_at"],
        }

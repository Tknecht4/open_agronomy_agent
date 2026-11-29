from __future__ import annotations

import sqlite3
from typing import Any, Iterable

from agronomy_agent.answer_receipts import (
    ANSWER_RECEIPT_METADATA_KEY,
    build_answer_integrity_receipt,
    verify_answer_integrity_receipt,
)
from agronomy_agent.server.storage.sqlite_base import _as_json, _from_json, _now


class SessionStoreMixin:
    """SQLite persistence for sessions, immutable turns, feedback, exports, and corpus audits."""

    def append_event(self, session_id: str, event_name: str, payload: dict[str, Any], *, turn_id: str | None = None) -> int:
        now = _now()
        with self._cursor() as cursor:
            cursor.execute(
                "INSERT INTO turn_events(session_id, turn_id, event_name, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, turn_id, event_name, _as_json(payload), now),
            )
            return int(cursor.lastrowid)

    def create_session(
        self,
        title: str,
        consent: dict[str, Any],
        context: dict[str, Any],
        *,
        user_pseudonym: str | None = None,
        tags: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        session_id = self._new_id("sess")
        now = _now()
        row_tags = list(tags or [])
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO sessions(
                    id, title, user_pseudonym, tags, context, consent, status, archived, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    title,
                    user_pseudonym,
                    _as_json(row_tags),
                    _as_json(context),
                    _as_json(consent),
                    "active",
                    0,
                    now,
                    now,
                ),
            )
            cursor.execute(
                "INSERT INTO turn_events(session_id, event_name, payload, created_at) VALUES (?, ?, ?, ?)",
                (
                    session_id,
                    "session.created",
                    _as_json({"session_id": session_id, "title": title}),
                    now,
                ),
            )
        return self.get_session(session_id)

    def list_sessions(self, include_archived: bool = False, *, include_turns: bool = True) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            if include_archived:
                rows = cursor.execute("SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
            else:
                rows = cursor.execute("SELECT * FROM sessions WHERE archived = 0 ORDER BY updated_at DESC").fetchall()
            sessions = [self._normalize_session_row(dict(row)) for row in rows]
            if include_turns:
                for session in sessions:
                    session["turns"] = self._get_turns_for_session(session["session_id"])
            return sessions

    def session_exists(self, session_id: str) -> bool:
        with self._cursor() as cursor:
            return cursor.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is not None

    def get_session(self, session_id: str, *, include_turns: bool = True) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if not row:
                return None
            session = self._normalize_session_row(dict(row))
            if include_turns:
                session["turns"] = self._get_turns_for_session(session_id)
            return session

    def _normalize_session_row(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": raw["id"],
            "title": raw["title"],
            "user_pseudonym": raw["user_pseudonym"],
            "tags": _from_json(raw["tags"], []),
            "context": _from_json(raw["context"], {}),
            "consent": _from_json(raw["consent"], {}),
            "status": raw["status"],
            "archived": bool(raw["archived"]),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
        }

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        user_pseudonym: str | None = None,
        tags: Iterable[str] | None = None,
        context: dict[str, Any] | None = None,
        consent: dict[str, Any] | None = None,
        archived: bool | None = None,
        status: str | None = None,
        include_turns: bool = True,
    ) -> dict[str, Any] | None:
        now = _now()
        session = self.get_session(session_id, include_turns=False)
        if not session:
            return None
        updates: list[str] = []
        values: list[Any] = []
        if title is not None:
            updates.append("title = ?")
            values.append(title)
        if user_pseudonym is not None:
            updates.append("user_pseudonym = ?")
            values.append(user_pseudonym)
        if tags is not None:
            updates.append("tags = ?")
            values.append(_as_json(list(tags)))
        if context is not None:
            updates.append("context = ?")
            values.append(_as_json(context))
        if consent is not None:
            updates.append("consent = ?")
            values.append(_as_json(consent))
        if archived is not None:
            updates.append("archived = ?")
            values.append(int(archived))
        if status is not None:
            updates.append("status = ?")
            values.append(status)
        updates.append("updated_at = ?")
        values.append(now)
        values.append(session_id)
        query = "UPDATE sessions SET " + ", ".join(updates) + " WHERE id = ?"
        with self._cursor() as cursor:
            cursor.execute(query, values)
        return self.get_session(session_id, include_turns=include_turns)

    def create_turn(
        self,
        session_id: str,
        user_message: str,
        answer: str,
        *,
        parent_turn_id: str | None,
        answer_status: str = "draft",
        system_state: dict[str, Any],
        trace: dict[str, Any],
        objectives: dict[str, Any],
        feedback: dict[str, Any] | None = None,
        reflection: dict[str, Any] | None = None,
        prompt_messages: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
        event_stream: bool = True,
        client_operation_id: str | None = None,
        operation_request_sha256: str | None = None,
    ) -> str:
        if bool(client_operation_id) != bool(operation_request_sha256):
            raise ValueError("client operation identity and request hash must be supplied together")
        now = _now()
        turn_id = self._new_id("turn")
        prompt_messages_payload = _as_json(prompt_messages or [])
        metadata_record = dict(metadata or {})
        metadata_record[ANSWER_RECEIPT_METADATA_KEY] = build_answer_integrity_receipt(
            session_id=session_id,
            turn_id=turn_id,
            created_at=now,
            user_message=user_message,
            answer=answer,
            system_state=system_state,
            trace=trace,
        )
        metadata_payload = _as_json(metadata_record)
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO turns(
                    id, session_id, parent_turn_id, user_message, answer, answer_status,
                    created_at, system_state, trace, objectives, prompt_messages, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turn_id,
                    session_id,
                    parent_turn_id,
                    user_message,
                    answer,
                    answer_status,
                    now,
                    _as_json(system_state),
                    _as_json(trace),
                    _as_json(objectives),
                    prompt_messages_payload,
                    metadata_payload,
                ),
            )
            if client_operation_id is not None and operation_request_sha256 is not None:
                cursor.execute(
                    "INSERT INTO turn_operations(session_id, client_operation_id, request_sha256, turn_id) VALUES (?, ?, ?, ?)",
                    (session_id, client_operation_id, operation_request_sha256, turn_id),
                )
            for route in [trace.get("route")] if isinstance(trace, dict) and trace.get("route") else []:
                cursor.execute("INSERT INTO routes(turn_id, payload) VALUES (?, ?)", (turn_id, _as_json(route)))
            for doc in trace.get("retrieved_docs", []):
                cursor.execute("INSERT INTO retrieved_docs(turn_id, payload) VALUES (?, ?)", (turn_id, _as_json(doc)))
            for hit in trace.get("graph_hits", []):
                cursor.execute("INSERT INTO graph_hits(turn_id, payload) VALUES (?, ?)", (turn_id, _as_json(hit)))
            for tool in trace.get("tool_invocations", []):
                cursor.execute("INSERT INTO tool_invocations(turn_id, payload) VALUES (?, ?)", (turn_id, _as_json(tool)))
            if feedback is not None:
                cursor.execute(
                    "INSERT INTO feedback(id, session_id, turn_id, payload, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (self._new_id("fb"), session_id, turn_id, _as_json(feedback), now, now),
                )
            if reflection is not None:
                cursor.execute(
                    "INSERT INTO reflections(id, session_id, turn_id, scope, payload, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (self._new_id("rf"), session_id, turn_id, reflection.get("review_status", "candidate"), _as_json(reflection), now, now),
                )
            if event_stream:
                cursor.execute(
                    "INSERT INTO turn_events(session_id, turn_id, event_name, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                    (session_id, turn_id, "turn.started", _as_json({"turn_id": turn_id}), now),
                )
            cursor.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            if event_stream:
                cursor.execute(
                    "INSERT INTO turn_events(session_id, turn_id, event_name, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                    (session_id, turn_id, "answer.completed", _as_json({"turn_id": turn_id, "mode": system_state.get("mode")}), now),
                )
        return turn_id

    def get_turn_operation(self, session_id: str, client_operation_id: str) -> dict[str, str] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT request_sha256, turn_id FROM turn_operations WHERE session_id = ? AND client_operation_id = ?",
                (session_id, client_operation_id),
            ).fetchone()
        return {"request_sha256": str(row["request_sha256"]), "turn_id": str(row["turn_id"])} if row else None

    def get_turn(self, turn_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM turns WHERE id = ?", (turn_id,)).fetchone()
            if not row:
                return None
            turn = dict(row)
            turn["turn_id"] = row["id"]
            turn["trace"] = _from_json(turn["trace"], {})
            turn["system_state"] = _from_json(turn["system_state"], {})
            turn["objectives"] = _from_json(turn["objectives"], {})
            turn["prompt_messages"] = _from_json(turn["prompt_messages"], [])
            turn["metadata"] = _from_json(turn["metadata"], {})
            turn["feedback"] = self._get_feedback_payload(turn_id)
            turn["reflection"] = self._get_reflection_payload(turn_id)
            turn["trace"]["retrieved_docs"] = [
                _from_json(item["payload"], {})
                for item in cursor.execute("SELECT payload FROM retrieved_docs WHERE turn_id = ? ORDER BY id", (turn_id,)).fetchall()
            ]
            turn["trace"]["graph_hits"] = [
                _from_json(item["payload"], {})
                for item in cursor.execute("SELECT payload FROM graph_hits WHERE turn_id = ? ORDER BY id", (turn_id,)).fetchall()
            ]
            turn["trace"]["tool_invocations"] = [
                _from_json(item["payload"], {})
                for item in cursor.execute("SELECT payload FROM tool_invocations WHERE turn_id = ? ORDER BY id", (turn_id,)).fetchall()
            ]
            route_rows = cursor.execute("SELECT payload FROM routes WHERE turn_id = ?", (turn_id,)).fetchone()
            turn["trace"]["route"] = _from_json(route_rows["payload"], None) if route_rows else None
            turn["answer_integrity_receipt"] = verify_answer_integrity_receipt(turn)
            return turn

    def resolve_replay_history_cutoff(self, session_id: str, turn_id: str) -> str:
        visited: set[str] = set()
        with self._cursor() as cursor:
            while turn_id not in visited:
                visited.add(turn_id)
                row = cursor.execute(
                    "SELECT id, parent_turn_id FROM turns WHERE id = ? AND session_id = ?",
                    (turn_id, session_id),
                ).fetchone()
                if row is None:
                    raise ValueError("replay history ancestor is not in this session")
                if row["parent_turn_id"] is None:
                    return str(row["id"])
                turn_id = str(row["parent_turn_id"])
        raise ValueError("replay history lineage contains a cycle")

    @staticmethod
    def _history_where(
        cursor: sqlite3.Cursor,
        session_id: str,
        *,
        before_turn_id: str | None,
        exclude_replays: bool,
    ) -> tuple[str, list[Any]]:
        where = "t.session_id = ?"
        values: list[Any] = [session_id]
        if exclude_replays:
            where += " AND t.parent_turn_id IS NULL"
        if before_turn_id is not None:
            cutoff = cursor.execute(
                "SELECT created_at, rowid AS insertion_id FROM turns WHERE id = ? AND session_id = ?",
                (before_turn_id, session_id),
            ).fetchone()
            if cutoff is None:
                raise ValueError("history cutoff turn is not in this session")
            where += " AND (t.created_at < ? OR (t.created_at = ? AND t.rowid < ?))"
            values.extend((cutoff["created_at"], cutoff["created_at"], cutoff["insertion_id"]))
        return where, values

    def count_session_turns(
        self,
        session_id: str,
        *,
        before_turn_id: str | None = None,
        exclude_replays: bool = False,
    ) -> int:
        with self._cursor() as cursor:
            where, values = self._history_where(
                cursor, session_id, before_turn_id=before_turn_id, exclude_replays=exclude_replays
            )
            return int(cursor.execute(f"SELECT COUNT(*) FROM turns AS t WHERE {where}", values).fetchone()[0])

    def get_recent_session_turns(
        self,
        session_id: str,
        *,
        limit: int = 8,
        before_turn_id: str | None = None,
        exclude_replays: bool = False,
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 64:
            raise ValueError("history limit must be an integer from 1 to 64")
        with self._cursor() as cursor:
            where, values = self._history_where(
                cursor, session_id, before_turn_id=before_turn_id, exclude_replays=exclude_replays
            )
            rows = cursor.execute(
                f"""SELECT t.id, t.session_id, t.user_message, t.answer, t.answer_status,
                          t.created_at, f.payload AS feedback_payload
                   FROM turns AS t LEFT JOIN feedback AS f ON f.turn_id = t.id
                   WHERE {where}
                   ORDER BY t.created_at DESC, t.rowid DESC LIMIT ?""",
                (*values, limit),
            ).fetchall()
        turns = []
        for row in reversed(rows):
            turn = dict(row)
            turn["turn_id"] = turn["id"]
            turn["message"] = turn["user_message"]
            turn["feedback"] = _from_json(turn.pop("feedback_payload"), {})
            turns.append(turn)
        return turns

    def _get_turns_for_session(self, session_id: str) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            rows = cursor.execute(
                "SELECT * FROM turns WHERE session_id = ? ORDER BY created_at ASC",
                (session_id,),
            ).fetchall()
            return [self._normalize_turn_row(dict(row)) for row in rows]

    def _normalize_turn_row(self, raw: dict[str, Any]) -> dict[str, Any]:
        turn = {
            "turn_id": raw["id"],
            "session_id": raw["session_id"],
            "parent_turn_id": raw["parent_turn_id"],
            "user_message": raw["user_message"],
            "answer": raw["answer"],
            "answer_status": raw["answer_status"],
            "created_at": raw["created_at"],
            "system_state": _from_json(raw["system_state"], {}),
            "trace": _from_json(raw["trace"], {}),
            "objectives": _from_json(raw["objectives"], {}),
            "prompt_messages": _from_json(raw["prompt_messages"], []),
            "metadata": _from_json(raw["metadata"], {}),
        }
        turn["answer_integrity_receipt"] = verify_answer_integrity_receipt(turn)
        return turn

    def _get_feedback_payload(self, turn_id: str) -> dict[str, Any]:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT payload FROM feedback WHERE turn_id = ?", (turn_id,)).fetchone()
            if row:
                return _from_json(row["payload"], {})
        return {}

    def _get_reflection_payload(self, turn_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT payload FROM reflections WHERE turn_id = ? ORDER BY created_at DESC",
                (turn_id,),
            ).fetchone()
            if row:
                return _from_json(row["payload"], {})
        return None

    def set_feedback(self, session_id: str, turn_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = _now()
        with self._cursor() as cursor:
            existing = cursor.execute("SELECT id FROM feedback WHERE turn_id = ?", (turn_id,)).fetchone()
            if existing:
                cursor.execute(
                    "UPDATE feedback SET payload = ?, updated_at = ? WHERE turn_id = ?",
                    (_as_json(payload), now, turn_id),
                )
            else:
                cursor.execute(
                    "INSERT INTO feedback(id, session_id, turn_id, payload, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (self._new_id("fb"), session_id, turn_id, _as_json(payload), now, now),
                )
            cursor.execute(
                "UPDATE turns SET answer_status = ? WHERE id = ?",
                (payload.get("answer_status", "reviewed"), turn_id),
            )
            cursor.execute(
                "INSERT INTO turn_events(session_id, turn_id, event_name, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (session_id, turn_id, "feedback.submitted", _as_json(payload), now),
            )
        return self._get_feedback_payload(turn_id)

    def list_events(self, session_id: str, since_id: int | None = None) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            if since_id is None:
                rows = cursor.execute(
                    "SELECT * FROM turn_events WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
            else:
                rows = cursor.execute(
                    "SELECT * FROM turn_events WHERE session_id = ? AND id > ? ORDER BY id ASC",
                    (session_id, since_id),
                ).fetchall()
            return [
                {
                    "id": row["id"],
                    "session_id": row["session_id"],
                    "turn_id": row["turn_id"],
                    "event_name": row["event_name"],
                    "payload": _from_json(row["payload"], {}),
                    "created_at": row["created_at"],
                }
                for row in rows
            ]

    def list_data_sources(self) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            rows = cursor.execute("SELECT * FROM data_sources ORDER BY created_at DESC").fetchall()
            return [
                {
                    "source_id": row["id"],
                    "source_type": row["source_type"],
                    "path": row["path"],
                    "url": row["url"],
                    "owner": row["owner"],
                    "license_status": row["license_status"],
                    "training_eligible": bool(row["training_eligible"]),
                    "refresh_policy": row["refresh_policy"],
                    "checksum": row["checksum"],
                    "inspection": _from_json(row["inspection"], {}),
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                }
                for row in rows
            ]

    def create_export(
        self,
        session_id: str,
        redaction_mode: str,
        manifest: dict[str, Any],
        export_id: str | None = None,
    ) -> str:
        export_id = export_id or self._new_id("exp")
        now = _now()
        with self._cursor() as cursor:
            cursor.execute(
                "INSERT INTO exports(id, session_id, redaction_mode, manifest, created_at) VALUES (?, ?, ?, ?, ?)",
                (export_id, session_id, redaction_mode, _as_json(manifest), now),
            )
            cursor.execute(
                "INSERT INTO turn_events(session_id, event_name, payload, created_at) VALUES (?, ?, ?, ?)",
                (session_id, "export.completed", _as_json({"export_id": export_id}), now),
            )
        return export_id

    def get_export(self, export_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT id, session_id, redaction_mode, manifest, created_at FROM exports WHERE id = ?",
                (export_id,),
            ).fetchone()
            if not row:
                return None
            return {
                "export_id": row["id"],
                "session_id": row["session_id"],
                "redaction_mode": row["redaction_mode"],
                "manifest": _from_json(row["manifest"], {}),
                "created_at": row["created_at"],
            }

    def create_corpus_audit(
        self,
        audit_id: str,
        config_path: str,
        corpus_hash: str,
        corpus_count: int,
        *,
        verified_bundle_sha256: str | None = None,
    ) -> str:
        now = _now()
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT OR REPLACE INTO corpus_audits(
                    id, config_path, corpus_hash, corpus_count, updated_at, verified_bundle_sha256
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (audit_id, config_path, corpus_hash, corpus_count, now, verified_bundle_sha256),
            )
        return audit_id

    def get_verified_corpus_audit(
        self,
        config_path: str,
        verified_bundle_sha256: str,
    ) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                """
                SELECT id, config_path, corpus_hash, corpus_count, updated_at
                FROM corpus_audits
                WHERE config_path = ? AND verified_bundle_sha256 = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (config_path, verified_bundle_sha256),
            ).fetchone()
            return dict(row) if row else None

from __future__ import annotations

import sqlite3
from typing import Callable

from agronomy_agent.server.storage.farm_store import ensure_schema as ensure_farm_schema
from agronomy_agent.server.storage.field_source_blobs import ensure_source_schema


def init_local_schema(
    cursor: sqlite3.Cursor,
    *,
    ensure_column: Callable[[sqlite3.Cursor, str, str, str], None],
) -> None:
    """Create the active local-first SQLite schema without altering existing user tables."""

    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS field_data_imports (
            id TEXT PRIMARY KEY,
            field_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            actor_id TEXT NOT NULL,
            filename TEXT NOT NULL,
            source_bytes BLOB NOT NULL,
            source_storage TEXT NOT NULL DEFAULT 'inline-v1',
            source_sha256 TEXT NOT NULL,
            profile_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('preview', 'committed')),
            mapping_json TEXT,
            mapping_sha256 TEXT,
            manifest_json TEXT,
            created_at TEXT NOT NULL,
            committed_at TEXT,
            FOREIGN KEY(field_id) REFERENCES phase4_field_contexts(id)
        )
        """
    )
    ensure_source_schema(cursor)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_field_data_imports_field ON field_data_imports(field_id, status)")
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_field_data_committed_identity
        ON field_data_imports(field_id, source_sha256, mapping_sha256)
        WHERE status = 'committed'
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS field_data_rows (
            import_id TEXT NOT NULL,
            field_id TEXT NOT NULL,
            row_number INTEGER NOT NULL,
            locator_json TEXT NOT NULL,
            values_json TEXT NOT NULL,
            row_sha256 TEXT NOT NULL,
            PRIMARY KEY(import_id, row_number),
            FOREIGN KEY(import_id) REFERENCES field_data_imports(id)
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_field_data_rows_field ON field_data_rows(field_id, import_id)")
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            user_pseudonym TEXT,
            tags TEXT NOT NULL,
            context TEXT NOT NULL,
            consent TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            archived INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS turns (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            parent_turn_id TEXT,
            user_message TEXT NOT NULL,
            answer TEXT NOT NULL,
            answer_status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL,
            system_state TEXT NOT NULL,
            trace TEXT NOT NULL,
            objectives TEXT NOT NULL,
            prompt_messages TEXT,
            metadata TEXT,
            FOREIGN KEY(session_id) REFERENCES sessions(id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS turn_operations (
            session_id TEXT NOT NULL,
            client_operation_id TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            PRIMARY KEY (session_id, client_operation_id),
            FOREIGN KEY(session_id) REFERENCES sessions(id),
            FOREIGN KEY(turn_id) REFERENCES turns(id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TRIGGER IF NOT EXISTS turns_core_content_no_update
        BEFORE UPDATE OF
            user_message, answer, created_at, system_state, trace,
            objectives, prompt_messages, metadata
        ON turns
        BEGIN
            SELECT RAISE(ABORT, 'answer turn content is immutable');
        END
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS turn_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            turn_id TEXT,
            event_name TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS routes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn_id TEXT NOT NULL,
            payload TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS retrieved_docs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn_id TEXT NOT NULL,
            payload TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS graph_hits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn_id TEXT NOT NULL,
            payload TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS tool_invocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            turn_id TEXT NOT NULL,
            payload TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS reflections (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            turn_id TEXT NOT NULL,
            scope TEXT NOT NULL,
            payload TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS data_sources (
            id TEXT PRIMARY KEY,
            source_type TEXT NOT NULL,
            path TEXT,
            url TEXT,
            owner TEXT,
            license_status TEXT DEFAULT 'unknown',
            training_eligible INTEGER DEFAULT 0,
            refresh_policy TEXT DEFAULT 'manual',
            checksum TEXT,
            inspection TEXT DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS exports (
            id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            redaction_mode TEXT NOT NULL,
            manifest TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS corpus_audits (
            id TEXT PRIMARY KEY,
            config_path TEXT NOT NULL,
            corpus_hash TEXT NOT NULL,
            corpus_count INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    ensure_column(cursor, "corpus_audits", "verified_bundle_sha256", "TEXT")
    # Active local workspace, pairing-session, field, event, and audit tables
    # retained under their existing SQLite table names for full compatibility
    # with existing user databases and modern farm/field/imagery stores.
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_users (
            id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            display_name TEXT NOT NULL,
            auth_provider_subject TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'active',
            role_label TEXT,
            region_hint TEXT,
            units_preference TEXT NOT NULL DEFAULT 'mixed',
            privacy_mode TEXT NOT NULL DEFAULT 'standard',
            training_consent_default TEXT NOT NULL DEFAULT 'no',
            trace_storage_enabled INTEGER NOT NULL DEFAULT 1,
            feedback_use_allowed INTEGER NOT NULL DEFAULT 0,
            training_candidate_allowed INTEGER NOT NULL DEFAULT 0,
            public_anonymized_examples_allowed INTEGER NOT NULL DEFAULT 0,
            product_updates_allowed INTEGER NOT NULL DEFAULT 0,
            retention_preference TEXT NOT NULL DEFAULT 'default',
            consent_updated_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            last_login_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase6_auth_sessions (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            auth_subject TEXT NOT NULL,
            email TEXT NOT NULL,
            display_name TEXT NOT NULL,
            issued_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            revoked_at TEXT,
            user_agent_hash TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_organizations (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            plan TEXT NOT NULL DEFAULT 'demo',
            created_by_user_id TEXT NOT NULL,
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_memberships (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'adviser',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            UNIQUE(organization_id, user_id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_workspaces (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            name TEXT NOT NULL,
            created_by_user_id TEXT NOT NULL,
            settings TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_field_contexts (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            created_by_user_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            region_text TEXT NOT NULL,
            country TEXT,
            province_state TEXT,
            county_rm TEXT,
            crop_current TEXT,
            crop_year INTEGER,
            soil_series_or_texture TEXT,
            drainage_class TEXT,
            irrigation_status TEXT,
            soil_test_summary TEXT,
            crop_rotation_notes TEXT,
            management_notes TEXT,
            known_constraints TEXT NOT NULL DEFAULT '[]',
            sensitivity TEXT NOT NULL DEFAULT 'medium',
            metadata TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            deleted_at TEXT
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_field_events (
            id TEXT PRIMARY KEY,
            organization_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            field_context_id TEXT NOT NULL,
            recorded_by_user_id TEXT,
            event_type TEXT NOT NULL,
            occurred_at TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            provenance TEXT NOT NULL DEFAULT '{}',
            corrects_event_id TEXT,
            previous_event_sha256 TEXT,
            integrity_sha256 TEXT NOT NULL UNIQUE,
            recorded_at TEXT NOT NULL,
            FOREIGN KEY(field_context_id) REFERENCES phase4_field_contexts(id),
            FOREIGN KEY(corrects_event_id) REFERENCES phase4_field_events(id)
        )
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_phase4_field_events_field_time
        ON phase4_field_events(field_context_id, recorded_at, id)
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_field_event_operations (
            recorded_by_user_id TEXT NOT NULL,
            client_operation_id TEXT NOT NULL,
            field_context_id TEXT NOT NULL,
            request_sha256 TEXT NOT NULL,
            event_id TEXT NOT NULL,
            PRIMARY KEY(recorded_by_user_id, client_operation_id),
            FOREIGN KEY(field_context_id) REFERENCES phase4_field_contexts(id),
            FOREIGN KEY(event_id) REFERENCES phase4_field_events(id)
        )
        """
    )
    cursor.execute(
        """
        CREATE TRIGGER IF NOT EXISTS phase4_field_events_no_update
        BEFORE UPDATE ON phase4_field_events
        BEGIN
            SELECT RAISE(ABORT, 'field events are append-only');
        END
        """
    )
    cursor.execute(
        """
        CREATE TRIGGER IF NOT EXISTS phase4_field_events_no_delete
        BEFORE DELETE ON phase4_field_events
        BEGIN
            SELECT RAISE(ABORT, 'field events are append-only');
        END
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS phase4_audit_events (
            id TEXT PRIMARY KEY,
            organization_id TEXT,
            workspace_id TEXT,
            actor_user_id TEXT,
            event_type TEXT NOT NULL,
            target_type TEXT,
            target_id TEXT,
            payload TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL
        )
        """
    )
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_turns_session_created ON turns(session_id, created_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_events_session ON turn_events(session_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_events_turn ON turn_events(turn_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_data_source_type ON data_sources(source_type)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_phase4_memberships_user ON phase4_memberships(user_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_phase6_auth_sessions_user ON phase6_auth_sessions(user_id, revoked_at, expires_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_phase4_workspaces_org ON phase4_workspaces(organization_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_phase4_audit_workspace ON phase4_audit_events(workspace_id, created_at)")
    for column, column_type in {
        "trace_storage_enabled": "INTEGER NOT NULL DEFAULT 1",
        "feedback_use_allowed": "INTEGER NOT NULL DEFAULT 0",
        "training_candidate_allowed": "INTEGER NOT NULL DEFAULT 0",
        "public_anonymized_examples_allowed": "INTEGER NOT NULL DEFAULT 0",
        "product_updates_allowed": "INTEGER NOT NULL DEFAULT 0",
        "retention_preference": "TEXT NOT NULL DEFAULT 'default'",
        "consent_updated_at": "TEXT",
    }.items():
        ensure_column(cursor, "phase4_users", column, column_type)

    ensure_farm_schema(cursor)
    from agronomy_agent.server.storage.field_record_store import ensure_schema as ensure_records_schema
    ensure_records_schema(cursor)
    from agronomy_agent.server.storage.field_context_store import ensure_schema as ensure_context_schema
    ensure_context_schema(cursor)
    from agronomy_agent.server.field_import_routes import ensure_schema as ensure_import_schema
    ensure_import_schema(cursor)
    from agronomy_agent.server.storage.imagery_job_store import ensure_schema as ensure_imagery_jobs
    ensure_imagery_jobs(cursor)

"""Local SQLite persistence facade composed from focused domain stores."""

from __future__ import annotations

from typing import TYPE_CHECKING

from agronomy_agent.server.storage.field_store import FieldStoreMixin
from agronomy_agent.server.storage.local_workspace_store import LocalWorkspaceStoreMixin
from agronomy_agent.server.storage.session_store import SessionStoreMixin
from agronomy_agent.server.storage.sqlite_base import SqliteStoreBase, _as_json, _from_json, _now

if TYPE_CHECKING:
    from agronomy_agent.server.settings import ServerSettings


class TraceStore(SessionStoreMixin, LocalWorkspaceStoreMixin, FieldStoreMixin, SqliteStoreBase):
    """Unified local SQLite store for sessions, turns, local workspaces, and field contexts."""


def build_trace_store(settings: ServerSettings) -> TraceStore:
    if settings.database_backend != "sqlite":
        raise ValueError(
            "Postgres hosted backend was removed from the local-private runtime; only SQLite is supported."
        )
    return TraceStore(settings.db_path)


__all__ = ["TraceStore", "build_trace_store", "_now", "_as_json", "_from_json"]

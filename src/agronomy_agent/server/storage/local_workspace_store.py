from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

from agronomy_agent.server.storage.sqlite_base import _as_json, _from_json, _now


class LocalWorkspaceStoreMixin:
    """SQLite persistence for local actor, personal workspace, pairing sessions, and audit logs."""

    def upsert_phase4_user(self, *, email: str, display_name: str | None = None) -> dict[str, Any]:
        now = _now()
        normalized_email = email.strip().lower()
        if not normalized_email:
            raise ValueError("email is required")
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM phase4_users WHERE email = ?", (normalized_email,)).fetchone()
            if row:
                cursor.execute(
                    "UPDATE phase4_users SET display_name = ?, updated_at = ?, last_login_at = ? WHERE id = ?",
                    (display_name or row["display_name"], now, now, row["id"]),
                )
                user_id = row["id"]
            else:
                user_id = self._new_uuid()
                cursor.execute(
                    """
                    INSERT INTO phase4_users(
                        id, email, display_name, auth_provider_subject, status,
                        created_at, updated_at, last_login_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        normalized_email,
                        display_name or normalized_email.split("@")[0],
                        f"local_dev:{normalized_email}",
                        "active",
                        now,
                        now,
                        now,
                    ),
                )
        return self.get_phase4_user(user_id) or {}

    def get_phase4_user(self, user_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM phase4_users WHERE id = ?", (user_id,)).fetchone()
            return self._normalize_phase4_user(dict(row)) if row else None

    def get_phase4_user_by_email(self, email: str) -> dict[str, Any] | None:
        normalized_email = email.strip().lower()
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM phase4_users WHERE email = ?", (normalized_email,)).fetchone()
            return self._normalize_phase4_user(dict(row)) if row else None

    def _normalize_phase4_user(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": raw["id"],
            "email": raw["email"],
            "display_name": raw["display_name"],
            "auth_provider_subject": raw["auth_provider_subject"],
            "status": raw["status"],
            "role_label": raw["role_label"],
            "region_hint": raw["region_hint"],
            "units_preference": raw["units_preference"],
            "privacy_mode": raw["privacy_mode"],
            "training_consent_default": raw["training_consent_default"],
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
            "last_login_at": raw["last_login_at"],
        }

    def upsert_phase6_auth_session(
        self,
        *,
        session_id: str,
        user_id: str,
        auth_subject: str,
        email: str,
        display_name: str,
        issued_at: str,
        expires_at: str,
        user_agent: str | None = None,
    ) -> dict[str, Any]:
        now = _now()
        user_agent_hash = hashlib.sha256(user_agent.encode("utf-8")).hexdigest() if user_agent else None
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO phase6_auth_sessions(
                    id, user_id, auth_subject, email, display_name, issued_at,
                    expires_at, last_seen_at, user_agent_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET last_seen_at = excluded.last_seen_at
                """,
                (session_id, user_id, auth_subject, email, display_name, issued_at, expires_at, now, user_agent_hash),
            )
        return self.get_phase6_auth_session(session_id) or {}

    def get_phase6_auth_session(self, session_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute("SELECT * FROM phase6_auth_sessions WHERE id = ?", (session_id,)).fetchone()
            return self._normalize_phase6_auth_session(dict(row)) if row else None

    def touch_phase6_auth_session(self, session_id: str) -> None:
        with self._cursor() as cursor:
            cursor.execute("UPDATE phase6_auth_sessions SET last_seen_at = ? WHERE id = ?", (_now(), session_id))

    def revoke_phase6_auth_session(self, *, session_id: str, revoked_by_user_id: str) -> dict[str, Any]:
        now = _now()
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT * FROM phase6_auth_sessions WHERE id = ? AND revoked_at IS NULL",
                (session_id,),
            ).fetchone()
            if not row:
                return {"revoked_at": None, "revoked_count": 0, "session": None}
            cursor.execute("UPDATE phase6_auth_sessions SET revoked_at = ? WHERE id = ?", (now, session_id))
            session = self._normalize_phase6_auth_session(dict(row))
            cursor.execute(
                """
                INSERT INTO phase4_audit_events(
                    id, actor_user_id, event_type, target_type, target_id, payload, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self._new_uuid(),
                    revoked_by_user_id,
                    "auth.session_revoked",
                    "auth_session",
                    session["id"],
                    _as_json({"user_id": session["user_id"], "revoked_all": False}),
                    now,
                ),
            )
        return {"revoked_at": now, "revoked_count": 1, "session": session}

    def _normalize_phase6_auth_session(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": raw["id"],
            "user_id": raw["user_id"],
            "auth_subject": raw["auth_subject"],
            "email": raw["email"],
            "display_name": raw["display_name"],
            "issued_at": raw["issued_at"],
            "expires_at": raw["expires_at"],
            "last_seen_at": raw["last_seen_at"],
            "revoked_at": raw["revoked_at"],
            "user_agent_hash": raw["user_agent_hash"],
        }

    def create_phase4_organization(
        self,
        *,
        name: str,
        slug: str,
        plan: str,
        created_by_user_id: str,
    ) -> dict[str, Any]:
        now = _now()
        organization_id = self._new_uuid()
        membership_id = self._new_uuid()
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO phase4_organizations(
                    id, name, slug, plan, created_by_user_id, metadata, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (organization_id, name, slug, plan, created_by_user_id, _as_json({}), now, now),
            )
            cursor.execute(
                """
                INSERT INTO phase4_memberships(id, organization_id, user_id, role, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (membership_id, organization_id, created_by_user_id, "owner", "active", now),
            )
            self._insert_phase4_audit(
                cursor,
                event_type="organization.created",
                actor_user_id=created_by_user_id,
                organization_id=organization_id,
                target_type="organization",
                target_id=organization_id,
                payload={"name": name, "slug": slug},
                created_at=now,
            )
        created = self.get_phase4_organization(organization_id) or {}
        created["role"] = "owner"
        created["membership_status"] = "active"
        return created

    def list_phase4_organizations_for_user(self, user_id: str) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            rows = cursor.execute(
                """
                SELECT o.*, m.role, m.status AS membership_status
                FROM phase4_organizations o
                JOIN phase4_memberships m ON m.organization_id = o.id
                WHERE m.user_id = ? AND m.status = 'active' AND o.deleted_at IS NULL
                ORDER BY o.created_at ASC
                """,
                (user_id,),
            ).fetchall()
            return [self._normalize_phase4_organization(dict(row)) for row in rows]

    def get_phase4_organization(self, organization_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT * FROM phase4_organizations WHERE id = ? AND deleted_at IS NULL",
                (organization_id,),
            ).fetchone()
            return self._normalize_phase4_organization(dict(row)) if row else None

    def _normalize_phase4_organization(self, raw: dict[str, Any]) -> dict[str, Any]:
        out = {
            "id": raw["id"],
            "name": raw["name"],
            "slug": raw["slug"],
            "plan": raw["plan"],
            "created_by_user_id": raw["created_by_user_id"],
            "metadata": _from_json(raw["metadata"], {}),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
            "deleted_at": raw["deleted_at"],
        }
        if "role" in raw:
            out["role"] = raw["role"]
        if "membership_status" in raw:
            out["membership_status"] = raw["membership_status"]
        return out

    def phase4_user_can_access_org(self, user_id: str, organization_id: str) -> bool:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT 1 FROM phase4_memberships WHERE user_id = ? AND organization_id = ? AND status = 'active'",
                (user_id, organization_id),
            ).fetchone()
            return bool(row)

    def get_phase4_membership(self, *, user_id: str, organization_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT * FROM phase4_memberships WHERE user_id = ? AND organization_id = ? AND status = 'active'",
                (user_id, organization_id),
            ).fetchone()
            if not row:
                return None
            raw = dict(row)
            return {
                "id": raw["id"],
                "organization_id": raw["organization_id"],
                "user_id": raw["user_id"],
                "role": raw["role"],
                "status": raw["status"],
                "created_at": raw["created_at"],
            }

    def create_phase4_workspace(
        self,
        *,
        organization_id: str,
        name: str,
        created_by_user_id: str,
        settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        workspace_id = self._new_uuid()
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO phase4_workspaces(
                    id, organization_id, name, created_by_user_id, settings, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (workspace_id, organization_id, name, created_by_user_id, _as_json(settings or {}), now, now),
            )
            self._insert_phase4_audit(
                cursor,
                event_type="workspace.created",
                actor_user_id=created_by_user_id,
                organization_id=organization_id,
                workspace_id=workspace_id,
                target_type="workspace",
                target_id=workspace_id,
                payload={"name": name},
                created_at=now,
            )
        return self.get_phase4_workspace(workspace_id) or {}

    def ensure_personal_workspace(self, user_id: str) -> None:
        """Create a user's local workspace atomically in one SQLite transaction."""
        with self._cursor() as cursor:
            cursor.execute("BEGIN IMMEDIATE")
            if self.list_phase4_workspaces_for_user(user_id):
                return
            organization = self.create_phase4_organization(
                name="Personal Workspace",
                slug=f"personal-{str(user_id)[:8]}",
                plan="local",
                created_by_user_id=user_id,
            )
            self.create_phase4_workspace(
                organization_id=organization["id"],
                name="My agronomy workspace",
                created_by_user_id=user_id,
                settings={"workspace_type": "personal"},
            )

    def list_phase4_workspaces_for_user(self, user_id: str, organization_id: str | None = None) -> list[dict[str, Any]]:
        with self._cursor() as cursor:
            params: list[Any] = [user_id]
            org_filter = ""
            if organization_id:
                org_filter = "AND w.organization_id = ?"
                params.append(organization_id)
            rows = cursor.execute(
                f"""
                SELECT w.*
                FROM phase4_workspaces w
                JOIN phase4_memberships m ON m.organization_id = w.organization_id
                WHERE m.user_id = ? AND m.status = 'active' AND w.deleted_at IS NULL {org_filter}
                ORDER BY w.created_at ASC
                """,
                params,
            ).fetchall()
            return [self._normalize_phase4_workspace(dict(row)) for row in rows]

    def get_phase4_workspace(self, workspace_id: str) -> dict[str, Any] | None:
        with self._cursor() as cursor:
            row = cursor.execute(
                "SELECT * FROM phase4_workspaces WHERE id = ? AND deleted_at IS NULL",
                (workspace_id,),
            ).fetchone()
            return self._normalize_phase4_workspace(dict(row)) if row else None

    def _normalize_phase4_workspace(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": raw["id"],
            "organization_id": raw["organization_id"],
            "name": raw["name"],
            "created_by_user_id": raw["created_by_user_id"],
            "settings": _from_json(raw["settings"], {}),
            "created_at": raw["created_at"],
            "updated_at": raw["updated_at"],
            "deleted_at": raw["deleted_at"],
        }

    def phase4_user_can_access_workspace(self, user_id: str, workspace_id: str) -> bool:
        workspace = self.get_phase4_workspace(workspace_id)
        return bool(workspace and self.phase4_user_can_access_org(user_id, workspace["organization_id"]))

    def _insert_phase4_audit(
        self,
        cursor: sqlite3.Cursor,
        *,
        event_type: str,
        created_at: str,
        actor_user_id: str | None = None,
        organization_id: str | None = None,
        workspace_id: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        cursor.execute(
            """
            INSERT INTO phase4_audit_events(
                id, organization_id, workspace_id, actor_user_id, event_type,
                target_type, target_id, payload, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                self._new_uuid(),
                organization_id,
                workspace_id,
                actor_user_id,
                event_type,
                target_type,
                target_id,
                _as_json(payload or {}),
                created_at,
            ),
        )

    def list_phase4_audit_events(
        self,
        *,
        workspace_id: str,
        limit: int = 100,
        event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 500))
        params: list[Any] = [workspace_id]
        event_filter = ""
        if event_type:
            event_filter = "AND event_type = ?"
            params.append(event_type)
        params.append(limit)
        with self._cursor() as cursor:
            rows = cursor.execute(
                f"""
                SELECT *
                FROM phase4_audit_events
                WHERE workspace_id = ? {event_filter}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._normalize_phase4_audit_event(dict(row)) for row in rows]

    def _normalize_phase4_audit_event(self, raw: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": raw["id"],
            "organization_id": raw["organization_id"],
            "workspace_id": raw["workspace_id"],
            "actor_user_id": raw["actor_user_id"],
            "event_type": raw["event_type"],
            "target_type": raw["target_type"],
            "target_id": raw["target_id"],
            "payload": _from_json(raw["payload"], {}),
            "created_at": raw["created_at"],
        }

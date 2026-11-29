"""Local loopback authentication, --field-lan HTTPS pairing, and signed session cookies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from agronomy_agent.server.settings import ServerSettings
from agronomy_agent.server.storage.db import TraceStore

WORKSPACE_WRITE_ROLES = {"owner", "admin", "researcher", "adviser"}


def _b64url_decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _b64url_json(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _signed_cookie_value(payload: dict[str, Any], *, secret: str) -> str:
    body = _b64url_json(payload)
    signature = hmac.new(secret.encode("utf-8"), _b64url_decode(body), hashlib.sha256).digest()
    signed = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"{body}.{signed}"


def _decode_signed_cookie(value: str, *, secret: str) -> dict[str, Any]:
    body, sep, signature = value.partition(".")
    if not sep:
        raise ValueError("signed cookie is missing signature")
    body_bytes = _b64url_decode(body)
    if base64.urlsafe_b64encode(body_bytes).decode("ascii").rstrip("=") != body:
        raise ValueError("signed cookie payload is not canonical base64url")
    expected = hmac.new(secret.encode("utf-8"), body_bytes, hashlib.sha256).digest()
    actual = _b64url_decode(signature)
    if base64.urlsafe_b64encode(actual).decode("ascii").rstrip("=") != signature:
        raise ValueError("signed cookie signature mismatch")
    if not hmac.compare_digest(expected, actual):
        raise ValueError("signed cookie signature mismatch")
    payload = json.loads(body_bytes.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("signed cookie payload must be an object")
    if payload.get("exp") is not None and int(payload["exp"]) < int(time.time()):
        raise ValueError("signed cookie is expired")
    return payload


def _iso_from_epoch(value: int | float) -> str:
    return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()


def encode_session_cookie(
    claims: dict[str, Any],
    *,
    settings: ServerSettings,
    session_id: str | None = None,
) -> str:
    if not settings.oidc_session_secret:
        raise ValueError("session signing secret is not configured")
    email = str(claims.get("email") or "").strip().lower()
    if not email:
        raise ValueError("session claims must include email")
    name = str(claims.get("name") or email.split("@")[0])
    now = int(time.time())
    claim_exp = int(claims["exp"]) if claims.get("exp") is not None else now + 8 * 60 * 60
    return _signed_cookie_value(
        {
            "sub": str(claims.get("sub") or email),
            "sid": session_id or str(uuid.uuid4()),
            "email": email,
            "display_name": name,
            "csrf": secrets.token_urlsafe(24),
            "iat": now,
            "exp": min(claim_exp, now + 8 * 60 * 60),
        },
        secret=settings.oidc_session_secret,
    )


def decode_session_cookie(value: str, *, settings: ServerSettings) -> dict[str, Any]:
    if not settings.oidc_session_secret:
        raise ValueError("session signing secret is not configured")
    payload = _decode_signed_cookie(value, secret=settings.oidc_session_secret)
    email = str(payload.get("email") or "").strip().lower()
    if not email:
        raise ValueError("session cookie is missing email")
    exp = int(payload.get("exp") or int(time.time()))
    issued_at = int(payload.get("iat") or max(0, exp - 8 * 60 * 60))
    session_id = str(payload.get("sid") or "").strip()
    if not session_id:
        session_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agronomy-session:{email}:{payload.get('csrf')}:{exp}"))
    return {
        "session_id": session_id,
        "email": email,
        "display_name": str(payload.get("display_name") or email.split("@")[0]),
        "sub": str(payload.get("sub") or email),
        "csrf": str(payload.get("csrf") or ""),
        "issued_at": _iso_from_epoch(issued_at),
        "expires_at": _iso_from_epoch(exp),
    }


def csrf_token_from_session_cookie(value: str, *, settings: ServerSettings) -> str:
    payload = decode_session_cookie(value, settings=settings)
    token = str(payload.get("csrf") or "")
    if not token:
        raise ValueError("session cookie is missing CSRF token")
    return token


def requires_cookie_csrf(request: Request) -> bool:
    if request.method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
        return False
    if request.url.path == "/auth/local-pair":
        return False
    if not request.cookies.get("agronomy_session"):
        return False
    if request.headers.get("authorization"):
        return False
    if request.headers.get("x-agronomy-user-email"):
        return False
    return True


def cookie_secure(settings: ServerSettings) -> bool:
    return bool(settings.local_pairing_token_sha256)


def register_cookie_session(
    store: TraceStore,
    session: dict[str, Any],
    request: Request,
) -> dict[str, Any]:
    user = store.upsert_phase4_user(email=session["email"], display_name=session["display_name"])
    if user.get("status") != "active":
        raise HTTPException(status_code=403, detail="user is not active")
    persisted = store.get_phase6_auth_session(session["session_id"])
    if persisted and persisted.get("revoked_at"):
        raise HTTPException(status_code=401, detail="session has been revoked")
    if persisted:
        store.touch_phase6_auth_session(session["session_id"])
    else:
        store.upsert_phase6_auth_session(
            session_id=session["session_id"],
            user_id=user["id"],
            auth_subject=session["sub"],
            email=session["email"],
            display_name=session["display_name"],
            issued_at=session["issued_at"],
            expires_at=session["expires_at"],
            user_agent=request.headers.get("user-agent"),
        )
    return user


def issue_pairing_session_response(
    store: TraceStore,
    settings: ServerSettings,
    user: dict[str, Any],
    request: Request,
) -> JSONResponse:
    if not settings.oidc_session_secret:
        raise HTTPException(status_code=503, detail="session cookies require AGRONOMY_AGENT_OIDC_SESSION_SECRET")
    session_id = str(uuid.uuid4())
    session_cookie = encode_session_cookie(
        {
            "sub": f"local-pairing:{user['id']}",
            "email": user["email"],
            "name": user["display_name"],
            "exp": int(time.time()) + 8 * 60 * 60,
        },
        settings=settings,
        session_id=session_id,
    )
    session_payload = decode_session_cookie(session_cookie, settings=settings)
    store.upsert_phase6_auth_session(
        session_id=session_payload["session_id"],
        user_id=user["id"],
        auth_subject=session_payload["sub"],
        email=session_payload["email"],
        display_name=session_payload["display_name"],
        issued_at=session_payload["issued_at"],
        expires_at=session_payload["expires_at"],
        user_agent=request.headers.get("user-agent"),
    )
    csrf_token = csrf_token_from_session_cookie(session_cookie, settings=settings)
    response = JSONResponse(
        {
            "schema_version": "open_agronomy_agent.local_pairing_session.v1",
            "user": user,
            "csrf_token": csrf_token,
        }
    )
    response.set_cookie(
        "agronomy_session",
        session_cookie,
        max_age=8 * 60 * 60,
        httponly=True,
        secure=cookie_secure(settings),
        samesite="lax",
    )
    response.set_cookie(
        "agronomy_csrf",
        csrf_token,
        max_age=8 * 60 * 60,
        httponly=False,
        secure=cookie_secure(settings),
        samesite="lax",
    )
    return response


def resolve_local_user(
    store: TraceStore,
    settings: ServerSettings,
    request: Request,
) -> dict[str, Any]:
    session_cookie = request.cookies.get("agronomy_session")
    if session_cookie:
        try:
            session = decode_session_cookie(session_cookie, settings=settings)
        except (json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            raise HTTPException(status_code=401, detail=f"invalid session: {exc}") from exc
        user = register_cookie_session(store, session, request)
        store.ensure_personal_workspace(user["id"])
        return user
    if not settings.allow_local_dev_auth:
        raise HTTPException(status_code=401, detail="pair this local client before accessing workspace data")
    email = str(request.headers.get("X-Agronomy-User-Email") or "local-demo@open-agronomy.local").strip().lower()
    display_name = str(request.headers.get("X-Agronomy-User-Name") or "Open Agronomy local user").strip()
    user = store.upsert_phase4_user(email=email, display_name=display_name)
    if user.get("status") != "active":
        raise HTTPException(status_code=403, detail="user is not active")
    store.ensure_personal_workspace(user["id"])
    return user


def require_workspace_for_user(store: TraceStore, user: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    workspace = store.get_phase4_workspace(workspace_id)
    if not workspace:
        raise HTTPException(status_code=404, detail="workspace not found")
    if not store.phase4_user_can_access_workspace(user["id"], workspace_id):
        raise HTTPException(status_code=403, detail="workspace access denied")
    return workspace


def require_workspace_role(
    store: TraceStore,
    user: dict[str, Any],
    workspace_id: str,
    allowed_roles: set[str],
) -> dict[str, Any]:
    workspace = require_workspace_for_user(store, user, workspace_id)
    membership = store.get_phase4_membership(user_id=user["id"], organization_id=workspace["organization_id"])
    if not membership:
        raise HTTPException(status_code=403, detail="organization access denied")
    if membership["role"] not in allowed_roles:
        raise HTTPException(status_code=403, detail=f"requires one of roles: {', '.join(sorted(allowed_roles))}")
    return workspace


def local_workspace_for_user(store: TraceStore, user: dict[str, Any]) -> dict[str, Any]:
    store.ensure_personal_workspace(user["id"])
    workspaces = store.list_phase4_workspaces_for_user(user["id"])
    if not workspaces:
        raise HTTPException(status_code=500, detail="local workspace could not be created")
    return workspaces[0]

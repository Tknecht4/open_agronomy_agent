from __future__ import annotations

from typing import Any


DATA_USE_SCHEMA = "open_agronomy_agent.data_use_statement.v1"


def data_use_statement(*, network_mode: str, telemetry_enabled: bool) -> dict[str, Any]:
    return {
        "schema_version": DATA_USE_SCHEMA,
        "network": {
            "mode": network_mode,
            "external_calls_allowed": network_mode == "online",
            "offline_boundary": "Offline mode blocks public web and API adapters before any request is made.",
            "online_boundary": (
                "Online mode may send the minimum query and generalized location needed to explicitly invoked public "
                "weather, map, label, or government-data adapters; each call is recorded in the answer trace."
            ),
        },
        "workspace_data": {
            "access": "Workspace members authorized by the configured local or hosted identity boundary.",
            "purpose": "Answer continuity, field history, reproducibility, user-requested export, and explicit review.",
            "exact_geometry": "Kept in the field record; excluded from operational answer traces and ordinary thread exports.",
            "retention": "Retained until the user deletes the applicable record/account or an operator applies a configured policy.",
        },
        "training": {
            "default": "excluded",
            "requirement": "Explicit account/thread eligibility plus per-feedback consent and human review.",
            "benchmark_boundary": "Official hidden benchmark prompts and held-out evaluation rows are never training or retrieval data.",
        },
        "telemetry": {
            "enabled": telemetry_enabled,
            "default": "disabled",
            "content_boundary": "Telemetry must not include raw questions, answers, field notes, exact geometry, or uploaded files.",
        },
        "storage_security": {
            "application_database_encryption": "not_provided_by_local_sqlite_mode",
            "operator_requirement": "Use FileVault or equivalent full-volume encryption and private filesystem permissions.",
            "exports": "User-created exports can contain private data and must be handled as private files.",
        },
    }

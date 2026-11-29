from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from agronomy_agent.field_measurements import validate_field_event_payload


Mode = Literal["baseline", "agronomic_rag", "mock"]
SessionStatus = Literal["active", "paused", "archived"]
AnswerStatus = Literal["draft", "reviewed", "approved", "rejected", "exported"]
RedactionMode = Literal["none", "identifiers", "snippets_hashed", "training_safe"]

FAILURE_TAGS = {
    "wrong route",
    "wrong retrieval",
    "missing source",
    "hallucinated rate",
    "evidence irrelevant",
    "bad safety",
    "insufficient proof",
    "wrong crop",
    "wrong region",
    "wrong crop/region",
    "label/legal risk",
    "missing field data",
    "unsafe certainty",
    "too vague",
    "too verbose",
    "repeated phrasing",
    "bad economics",
    "bad weather reasoning",
    "bad geospatial context",
    "bad fertility calibration",
    "missed tool",
    "good answer",
    "other",
}
ROUTE_CORRECTION_LABELS = {
    "wrong_route",
    "wrong_retrieval",
    "missing_source",
    "evidence_irrelevant",
    "hallucinated_rate",
    "label_legal_risk",
    "missing_field_data",
    "unsafe_certainty",
    "wrong_crop_region",
    "bad_weather_reasoning",
    "bad_fertility_calibration",
    "bad_economics",
    "bad_geospatial_context",
    "too_vague",
    "too_verbose",
    "repeated_phrasing",
    "good_answer",
}


class ConsentSchema(BaseModel):
    local_trace_capture: bool = True
    research_export_allowed: bool = False
    training_export_allowed: bool = False
    redaction_required: bool = False


class SessionContextSchema(BaseModel):
    crop: str | None = None
    region: str | None = None
    jurisdiction: str | None = None
    soil_context: str | None = None
    season: str | None = None
    notes: str | None = None
    field_context_id: str | None = None
    field_conversation_key: str | None = None
    field_record_updated_at: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    def _merge_extra(cls, values: dict[str, Any]) -> dict[str, Any]:
        known = {
            "crop",
            "region",
            "jurisdiction",
            "soil_context",
            "season",
            "notes",
            "field_context_id",
            "field_conversation_key",
            "field_record_updated_at",
        }
        extra = dict(values.get("extra") or {})
        extra.update({k: v for k, v in values.items() if k not in known and k != "extra"})
        values = {k: v for k, v in values.items() if k in known}
        values["extra"] = extra
        return values


class CreateSessionRequest(BaseModel):
    title: str
    user_pseudonym: str | None = None
    tags: list[str] = Field(default_factory=list)
    context: SessionContextSchema = Field(default_factory=SessionContextSchema)
    consent: ConsentSchema


class SessionUpdateRequest(BaseModel):
    title: str | None = None
    user_pseudonym: str | None = None
    tags: list[str] | None = None
    context: SessionContextSchema | None = None
    consent: ConsentSchema | None = None
    archived: bool | None = None
    status: SessionStatus | None = None


class LocalPairingRequest(BaseModel):
    token: str

    @field_validator("token")
    def _validate_token(cls, value: str) -> str:
        stripped = value.strip()
        if len(stripped) < 32 or len(stripped) > 256:
            raise ValueError("pairing token is invalid")
        return stripped


class TraceOptions(BaseModel):
    store_prompt_messages: bool = False
    store_retrieved_text: bool = False
    redaction_mode: RedactionMode = "none"


class CreateTurnRequest(BaseModel):
    message: str
    mode: Mode
    client_operation_id: UUID | None = None
    model_id: str | None = None
    rag_config: str | None = None
    max_tokens: int = 360
    session_context: dict[str, Any] = Field(default_factory=dict)
    trace_options: TraceOptions = Field(default_factory=TraceOptions)
    readiness_binding: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    imagery_job_id: UUID | None = None

    @model_validator(mode="after")
    def _validate_imagery_mode(self) -> CreateTurnRequest:
        if self.imagery_job_id is not None and self.mode != "agronomic_rag":
            raise ValueError("Selected imagery requires agronomic mode")
        return self

    @field_validator("message")
    def _validate_message(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("message is required")
        return value

    @field_validator("max_tokens")
    def _validate_max_tokens(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("max_tokens must be greater than 0")
        return value


class TurnReadinessRequest(BaseModel):
    request_id: UUID
    session_id: str | None = None
    turn: CreateTurnRequest


class TurnReadinessResponse(BaseModel):
    schema_version: Literal["open_agronomy_agent.turn_readiness.v1"]
    request_id: UUID
    requires_model: bool | None
    status: Literal["ready", "clarification_required", "model_required", "unknown"]
    reason: str
    binding: dict[str, Any]
    readiness_binding: str
    calculator: dict[str, Any] | None = None
    boundary: str


class FieldEventCreate(BaseModel):
    client_operation_id: UUID | None = None
    expected_actor_user_id: UUID | None = None
    expected_workspace_id: UUID | None = None
    expected_operation_protocol: str | None = None
    event_type: Literal["observation", "sample", "operation", "decision", "outcome", "note", "correction"]
    occurred_at: datetime | None = None
    payload: dict[str, Any]
    provenance: dict[str, Any] = Field(default_factory=dict)
    corrects_event_id: UUID | None = None

    @field_validator("payload")
    def _validate_payload(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not value:
            raise ValueError("payload is required")
        if len(json.dumps(value, ensure_ascii=False, default=str)) > 50_000:
            raise ValueError("payload is too large")
        validate_field_event_payload(value)
        return value

    @field_validator("provenance")
    def _validate_provenance(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(json.dumps(value, ensure_ascii=False, default=str)) > 20_000:
            raise ValueError("provenance is too large")
        return value

    @model_validator(mode="after")
    def _validate_correction(self) -> "FieldEventCreate":
        if self.event_type == "correction" and self.corrects_event_id is None:
            raise ValueError("correction events require corrects_event_id")
        if self.event_type != "correction" and self.corrects_event_id is not None:
            raise ValueError("corrects_event_id is only valid for correction events")
        if "scouting_location" in self.payload:
            location = self.payload["scouting_location"]
            if (self.event_type not in {"observation", "correction"} or not isinstance(location, str)
                    or not 0 < len(location.strip()) <= 120 or not location.strip().isprintable()):
                raise ValueError("scouting_location must be a short location on a field observation")
            if self.provenance.get("observation_time_status") == "user_supplied" and (
                self.occurred_at is None or self.occurred_at.tzinfo is None
            ):
                raise ValueError("A dated scouting location requires an explicit observation time with timezone")
        return self

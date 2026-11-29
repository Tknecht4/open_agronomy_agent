"""Canonical /api/fields/* routes (with /api/demo/fields/* compatibility aliases) and turn field authorization."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from agronomy_agent.field_events import FieldEventOperationConflict, FieldEventSyncError
from agronomy_agent.server.deps import AppContext, answer_time_knowledge_coverage, hash_payload
from agronomy_agent.server.routers.geo import present_geo_label, present_geo_priors
from agronomy_agent.server.schemas import FieldEventCreate, FieldEventSyncRequest
from agronomy_agent.server.services.boundary_import_lineage import (
    BOUNDARY_IMPORT_UNSET,
    normalize_boundary_import,
)
from agronomy_agent.server.services.chat_service import (
    _country_for_jurisdiction,
    _normalize_field_country,
)
from agronomy_agent.server.services.conversation_scope import season_identity
from agronomy_agent.server.services.geospatial_service import (
    REGION_LAYERS,
    intersect_region_layers,
    official_layer_status,
    validate_geojson_geometry,
)

FIELD_EVENT_OPERATION_PROTOCOL = "open_agronomy_agent.field_event_operation.v2"


def field_metadata(record: dict[str, Any]) -> dict[str, Any]:
    metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
    open_metadata = metadata.get("open_agronomy_agent") if isinstance(metadata.get("open_agronomy_agent"), dict) else {}
    return open_metadata


def format_field_record(record: dict[str, Any]) -> dict[str, Any]:
    open_metadata = field_metadata(record)
    field = open_metadata.get("field") if isinstance(open_metadata.get("field"), dict) else {}
    geo_priors = open_metadata.get("geo_priors")
    regional_context = present_geo_label(str(open_metadata.get("regional_context_label") or ""), geo_priors)

    def field_text(key: str, *legacy_values: Any) -> str:
        if key in field:
            return str(field[key] or "")
        return next((str(value) for value in legacy_values if value), "")

    return {
        "id": record["id"],
        "field_context_id": record["id"],
        "name": record.get("display_name") or field.get("name") or "Stored field",
        "crop": field_text("crop", record.get("crop_current")),
        "region": field_text("region", record.get("region_text")),
        "jurisdiction": field_text("jurisdiction", record.get("province_state"), record.get("country")),
        "acres": field_text("acres", open_metadata.get("acres")),
        "concern": field_text("concern"),
        "notes": field_text("notes", record.get("management_notes")),
        "geometry": open_metadata.get("geometry") or {"kind": "none"},
        "regionalContext": regional_context or record.get("region_text") or "",
        "geoPriors": present_geo_priors(geo_priors),
        "geoContextLineage": open_metadata.get("geo_context_lineage"),
        "fieldRevision": open_metadata.get("field_revision"),
        "sourceBoundary": open_metadata.get("source_boundary"),
        "boundaryImport": open_metadata.get("boundary_import"),
        "createdAt": record.get("created_at"),
        "updatedAt": record.get("updated_at"),
        "storageMode": "account_workspace",
    }


def _field_payload_text(value: Any, *, fallback: str = "", max_length: int = 500) -> str:
    text = str(value or fallback).strip()
    return text[:max_length]


def validate_field_geometry(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="field geometry is required")
    kind = str(value.get("kind") or "")
    if kind == "none":
        return {"kind": "none"}
    if kind == "geojson":
        from agronomy_agent.geospatial.geometry import canonical_geometry, geodesic_metrics

        try:
            complete = canonical_geometry(value.get("geojson"), allowed_types=("Polygon", "MultiPolygon"))
            metrics = geodesic_metrics(complete)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"kind": "geojson", "geojson": complete, "acres": metrics["area_m2"] / 4046.8564224}
    if kind == "point":
        point = value.get("point")
        if not isinstance(point, dict) or not isinstance(point.get("lat"), (int, float)) or not isinstance(point.get("lon"), (int, float)):
            raise HTTPException(status_code=422, detail="point field geometry requires lat/lon")
        try:
            normalized = validate_geojson_geometry({"type": "Point", "coordinates": [point["lon"], point["lat"]]})
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"kind": "point", "point": {"lat": normalized["coordinates"][1], "lon": normalized["coordinates"][0]}}
    if kind == "polygon":
        from agronomy_agent.geospatial.geometry import geodesic_metrics

        points = value.get("points")
        if not isinstance(points, list) or len(points) < 3:
            raise HTTPException(status_code=422, detail="polygon field geometry requires at least three points")
        for point in points:
            if not isinstance(point, dict) or not isinstance(point.get("lat"), (int, float)) or not isinstance(point.get("lon"), (int, float)):
                raise HTTPException(status_code=422, detail="polygon field geometry points require lat/lon")
        ring = [[point["lon"], point["lat"]] for point in points]
        ring.append(ring[0])
        try:
            normalized = validate_geojson_geometry({"type": "Polygon", "coordinates": [ring]})
            metrics = geodesic_metrics(normalized)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        normalized_points = [
            {"lat": position[1], "lon": position[0]}
            for position in normalized["coordinates"][0][:-1]
        ]
        return {
            **value,
            "kind": "polygon",
            "points": normalized_points,
            "acres": metrics["area_m2"] / 4046.8564224,
        }
    raise HTTPException(status_code=422, detail="field geometry must be point or polygon")


def geometry_to_geojson(geometry: dict[str, Any]) -> dict[str, Any]:
    if geometry.get("kind") == "geojson":
        return geometry["geojson"]
    if geometry.get("kind") == "point":
        point = geometry["point"]
        return {"type": "Point", "coordinates": [point["lon"], point["lat"]]}
    points = geometry.get("points") or []
    ring = [[point["lon"], point["lat"]] for point in points]
    return {"type": "Polygon", "coordinates": [[*ring, ring[0]]]}


def governed_geo_priors(
    ctx: AppContext,
    geometry: dict[str, Any],
    supplied: Any,
    *,
    country_scope: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind browser context to a server-recomputed bundled-layer snapshot."""
    if geometry.get("kind") == "none":
        governed = {
            "regional_intersections": [],
            "regional_feature_collection": {"type": "FeatureCollection", "features": []},
            "official_layer_status": [],
            "geo_errors": [],
            "used_as_prior_only": True,
            "not_field_specific_fact": True,
            "disclaimer": "Field location is unknown. No geographic prior or imagery footprint is inferred from uploaded tables.",
        }
        return governed, {
            "schema_version": "open_agronomy_agent.geo_context_lineage.v1",
            "snapshot_sha256": hash_payload(governed),
            "server_recomputed_layer_ids": [],
            "server_recomputed_match_count": 0,
            "client_snapshot_remote_match_count": 0,
            "binding_boundary": "No geometry supplied; mapped context is unavailable.",
        }

    import agronomy_agent.server.app as app_module

    active_layers = getattr(app_module, "REGION_LAYERS", REGION_LAYERS)
    intersect_fn = getattr(app_module, "intersect_region_layers", intersect_region_layers)
    layer_status_fn = getattr(app_module, "official_layer_status", official_layer_status)

    supplied_priors = dict(supplied) if isinstance(supplied, dict) else {}
    local_layer_ids = [
        layer_id
        for layer_id, layer in active_layers.items()
        if layer.query_backend == "local_sqlite"
    ]
    remote_layer_ids = active_layers.keys() - set(local_layer_ids)
    server_result = intersect_fn(
        geometry=geometry_to_geojson(geometry),
        layer_ids=local_layer_ids,
        network_mode=ctx.settings.network_mode,
        country_scope=country_scope,
    )
    server_intersections = [
        {**item, "binding_status": "server_recomputed_bundled_source"}
        for item in server_result.get("intersections", [])
        if isinstance(item, dict)
    ]
    supplied_intersections = supplied_priors.get("regional_intersections")
    retained_remote = [
        {**item, "binding_status": "client_snapshot_context_only"}
        for item in (supplied_intersections if isinstance(supplied_intersections, list) else [])
        if isinstance(item, dict) and str(item.get("layer_id") or "") in remote_layer_ids
    ][:20]

    supplied_status = supplied_priors.get("official_layer_status")
    retained_remote_status = [
        item
        for item in (supplied_status if isinstance(supplied_status, list) else [])
        if isinstance(item, dict) and str(item.get("layer_id") or "") in remote_layer_ids
    ][:20]
    supplied_errors = supplied_priors.get("geo_errors")
    retained_remote_errors = [
        item
        for item in (supplied_errors if isinstance(supplied_errors, list) else [])
        if isinstance(item, dict) and str(item.get("layer_id") or "") in remote_layer_ids
    ][:20]

    supplied_features = supplied_priors.get("regional_feature_collection")
    remote_features = [
        feature
        for feature in (
            supplied_features.get("features", [])
            if isinstance(supplied_features, dict)
            else []
        )
        if isinstance(feature, dict)
        and isinstance(feature.get("properties"), dict)
        and str(feature["properties"].get("layer_id") or "") in remote_layer_ids
    ][:80]
    intersections = [*server_intersections, *retained_remote]
    governed = {
        **supplied_priors,
        "candidate_regions": [
            {
                "label": item.get("name") or item.get("label") or item.get("code"),
                "name": item.get("name") or item.get("label") or item.get("code"),
                "layer": item.get("layer_id"),
                "system": item.get("system"),
                "code": item.get("code"),
                "confidence": item.get("confidence"),
                "match_reason": item.get("match_reason"),
                "priors": ["official polygon intersection", "use as regional context prior"],
                "evidence_terms": [item.get("code"), item.get("name")],
                "source": item.get("source"),
                "binding_status": item.get("binding_status"),
            }
            for item in intersections
        ],
        "regional_intersections": intersections,
        "regional_feature_collection": {
            "type": "FeatureCollection",
            "features": [
                *server_result.get("feature_collection", {}).get("features", []),
                *remote_features,
            ],
        },
        "geo_errors": [*server_result.get("errors", []), *retained_remote_errors],
        "official_layer_status": [
            *layer_status_fn(server_result),
            *retained_remote_status,
        ],
        "used_as_prior_only": True,
        "not_field_specific_fact": True,
        "disclaimer": (
            "Bundled intersections were recomputed by the server at field save. "
            "Remote-only intersections remain client-snapshot context. All mapped "
            "polygons are priors, not field truth or management authority."
        ),
    }
    canonical = json.dumps(governed, sort_keys=True, separators=(",", ":"), default=str)
    lineage = {
        "schema_version": "open_agronomy_agent.geo_context_lineage.v1",
        "snapshot_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "server_recomputed_layer_ids": server_result.get("query_attempted_layer_ids", local_layer_ids),
        "source_qualified_layer_ids": server_result.get("source_qualified_layer_ids", []),
        "source_query_cache_hit": server_result.get("source_query_cache_hit", False),
        "source_integrity": {
            layer_id: {
                "status": receipt.get("status"),
                "fingerprint": receipt.get("fingerprint"),
                "source_id": (receipt.get("expected") or {}).get("source_id"),
                "source_sha256": (receipt.get("expected") or {}).get("source_sha256"),
                "database_sha256": (receipt.get("observed") or {}).get("database_sha256"),
                "manifest_sha256": (receipt.get("observed") or {}).get("manifest_sha256"),
                "registry_sha256": (receipt.get("observed") or {}).get("registry_sha256"),
                "profile_manifest_sha256": (receipt.get("observed") or {}).get("profile_manifest_sha256"),
            }
            for layer_id, receipt in (server_result.get("source_integrity") or {}).items()
            if isinstance(receipt, dict)
        },
        "country_scope": country_scope,
        "server_recomputed_match_count": len(server_intersections),
        "match_count_kind": "observed_returned_records_not_total_coverage",
        "client_snapshot_remote_match_count": len(retained_remote),
        "binding_boundary": (
            "Bundled-layer matches are server-recomputed. Remote matches are retained "
            "only as context-only client snapshots and are not source attestation."
        ),
    }
    return governed, lineage


def build_field_write_payload(
    ctx: AppContext,
    payload: dict[str, Any],
    *,
    previous_open_metadata: dict[str, Any] | None = None,
    confirmed_location: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a field write and bind a new source-aware context snapshot."""
    field = payload.get("field") if isinstance(payload.get("field"), dict) else {}
    geometry = validate_field_geometry(payload.get("geometry"))
    name = _field_payload_text(
        payload.get("name"),
        fallback=f"{field.get('crop') or 'Field'} map context",
        max_length=160,
    )
    crop = _field_payload_text(field.get("crop"), max_length=120)
    season = payload.get("season")
    if season is not None and (type(season) is not int or not 1900 <= season <= 2200):
        raise HTTPException(422, "Crop season must be a year between 1900 and 2200")
    if season is None and previous_open_metadata and previous_open_metadata.get("field", {}).get("crop") == crop:
        season = previous_open_metadata.get("crop_season")
    jurisdiction = _field_payload_text(field.get("jurisdiction"), max_length=120)
    region = _field_payload_text(field.get("region"), max_length=160)
    regional_context = present_geo_label(
        _field_payload_text(payload.get("regionalContext"), fallback="regional context pending", max_length=240),
        payload.get("geoPriors"),
    )
    concern = _field_payload_text(field.get("concern"), max_length=500)
    notes = _field_payload_text(field.get("notes"), max_length=1000)
    acres = _field_payload_text(field.get("acres"), max_length=40)
    source_boundary = _field_payload_text(
        payload.get("sourceBoundary"),
        fallback="Map and public-source context are decision-support priors, not field truth.",
        max_length=500,
    )
    geo_priors, geo_context_lineage = governed_geo_priors(
        ctx,
        geometry,
        payload.get("geoPriors"),
        country_scope=_country_for_jurisdiction(jurisdiction) or "unknown",
    )
    raw_boundary_import = payload.get(
        "boundaryImport",
        payload.get("boundary_import", BOUNDARY_IMPORT_UNSET),
    )
    try:
        boundary_import = normalize_boundary_import(
            raw_boundary_import,
            geometry=geometry,
            previous_lineage=(previous_open_metadata or {}).get("boundary_import"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    snapshot = {
        "crop_season": season if crop else None,
        "field": {
            "crop": crop,
            "region": region,
            "jurisdiction": jurisdiction,
            "acres": acres,
            "concern": concern,
            "notes": notes,
        },
        "geometry": geometry,
        "regional_context_label": regional_context,
        "geo_priors": geo_priors,
        "geo_context_lineage": geo_context_lineage,
        "source_boundary": source_boundary,
        "boundary_import": boundary_import,
    }
    if confirmed_location is not None:
        snapshot["location_confirmation"] = confirmed_location
    elif (
        previous_open_metadata
        and previous_open_metadata.get("geometry") == geometry
        and previous_open_metadata.get("field", {}).get("jurisdiction") == jurisdiction
    ):
        if previous_open_metadata.get("location_confirmation"):
            snapshot["location_confirmation"] = previous_open_metadata["location_confirmation"]
    previous_revision = (
        previous_open_metadata.get("field_revision")
        if isinstance(previous_open_metadata, dict)
        and isinstance(previous_open_metadata.get("field_revision"), dict)
        else {}
    )
    metadata = {
        "open_agronomy_agent": {
            "schema_version": "open_agronomy_agent.demo_field_metadata.v2",
            "kind": "map_field",
            **snapshot,
            "field_revision": {
                "schema_version": "open_agronomy_agent.demo_field_revision.v1",
                "snapshot_sha256": hash_payload(snapshot),
                "previous_snapshot_sha256": previous_revision.get("snapshot_sha256"),
                "update_kind": "updated" if previous_open_metadata is not None else "created",
            },
            "created_from": "local_workspace",
            "not_training_data": True,
        }
    }
    return {
        "display_name": name,
        "region_text": regional_context,
        "country": _country_for_jurisdiction(jurisdiction),
        "province_state": jurisdiction or None,
        "crop_current": crop or None,
        "crop_year": season if crop else None,
        "management_notes": notes or concern or None,
        "known_constraints": [
            "regional context is prior-only",
            "not cadastral boundary evidence",
            "not benchmark/training data",
        ],
        "sensitivity": "medium",
        "metadata": metadata,
    }


def _merge_partial_field_patch(current: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Allow canonical PATCH /api/fields/{id} callers to send partial updates cleanly."""
    previous = field_metadata(current)
    merged = dict(payload)
    if "name" not in merged:
        merged["name"] = current.get("display_name")
    prev_geometry = previous.get("geometry") or {"kind": "none"}
    geometry_changed = False
    if "geometry" not in merged:
        merged["geometry"] = prev_geometry
    else:
        validated_new = validate_field_geometry(merged["geometry"])
        try:
            validated_prev = validate_field_geometry(prev_geometry)
        except HTTPException:
            validated_prev = prev_geometry
        merged["geometry"] = validated_new
        geometry_changed = validated_new != validated_prev
    prev_field = previous.get("field") if isinstance(previous.get("field"), dict) else {}
    raw_field = payload.get("field")
    if not isinstance(raw_field, dict):
        merged_field = dict(prev_field)
    else:
        merged_field = {**prev_field, **raw_field}
    if geometry_changed and not (isinstance(raw_field, dict) and "acres" in raw_field):
        new_acres = merged["geometry"].get("acres")
        merged_field["acres"] = f"{float(new_acres):.2f}" if isinstance(new_acres, (int, float)) else ""
    merged["field"] = merged_field
    if not geometry_changed:
        if "regionalContext" not in merged and previous.get("regional_context_label"):
            merged["regionalContext"] = previous["regional_context_label"]
        if "sourceBoundary" not in merged and previous.get("source_boundary"):
            merged["sourceBoundary"] = previous["source_boundary"]
        if "geoPriors" not in merged and previous.get("geo_priors"):
            merged["geoPriors"] = previous["geo_priors"]
    return merged


def field_answer_context(
    ctx: AppContext,
    *,
    request: Request,
    user: dict[str, Any],
    field_context_id: str,
    limit: int = 6,
) -> dict[str, Any]:
    """Return bounded, reviewed continuity notes for an authorized field."""
    records: list[dict[str, Any]] = []
    for session in ctx.store.list_sessions(include_archived=True):
        if not ctx.session_visible_to_user(session, request=request, user=user):
            continue
        for turn in session.get("turns", []):
            if not isinstance(turn, dict):
                continue
            trace = turn.get("trace") if isinstance(turn.get("trace"), dict) else {}
            metadata = trace.get("metadata") if isinstance(trace.get("metadata"), dict) else {}
            lineage = metadata.get("field_lineage") if isinstance(metadata.get("field_lineage"), dict) else {}
            if str(lineage.get("field_context_id") or "") != field_context_id:
                continue

            stored_turn = ctx.store.get_turn(str(turn.get("turn_id") or ""))
            if not isinstance(stored_turn, dict):
                continue
            feedback = stored_turn.get("feedback") if isinstance(stored_turn.get("feedback"), dict) else {}
            answer_status = str(stored_turn.get("answer_status") or "draft")
            accepted = feedback.get("accepted")
            has_human_review = any(
                feedback.get(key) not in (None, "", [], {})
                for key in (
                    "rating",
                    "accepted",
                    "correction",
                    "ideal_answer",
                    "reviewer_notes",
                    "route_correct",
                    "route_correction_labels",
                    "evidence_feedback",
                    "answer_status",
                )
            )
            if accepted is True or answer_status == "approved":
                review_status = "accepted"
            elif accepted is False or answer_status == "rejected":
                review_status = "rejected"
            elif has_human_review or answer_status in {"reviewed", "exported"}:
                review_status = "reviewed"
            else:
                review_status = "unreviewed"

            receipt = (
                stored_turn.get("answer_integrity_receipt")
                if isinstance(stored_turn.get("answer_integrity_receipt"), dict)
                else {}
            )
            record = {
                "turn_id": str(turn.get("turn_id") or ""),
                "created_at": turn.get("created_at"),
                "question": str(turn.get("user_message") or "").strip()[:500],
                "answer_status": answer_status,
                "review_status": review_status,
                "answer_integrity_status": receipt.get("status") or "not_captured",
                "answer_receipt_sha256": receipt.get("receipt_sha256"),
            }
            correction = str(feedback.get("correction") or "").strip()
            reviewer_notes = str(feedback.get("reviewer_notes") or "").strip()
            if correction:
                record["human_correction"] = correction[:800]
            if reviewer_notes:
                record["reviewer_notes"] = reviewer_notes[:800]
            if review_status == "accepted" and receipt.get("status") == "verified":
                accepted_excerpt = str(stored_turn.get("answer") or "").strip()
                if accepted_excerpt:
                    record["accepted_answer_excerpt"] = accepted_excerpt[:1000]
            records.append(record)

    records.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("turn_id") or "")))
    bounded = records[-max(1, limit) :]
    return {
        "schema_version": "open_agronomy_agent.field_answer_context.v1",
        "total_bound_turn_count": len(records),
        "included_turn_count": len(bounded),
        "records": bounded,
        "policy": (
            "Prior questions and human review support continuity only. Prior model answers are not "
            "agronomic evidence; rejected outputs must not be repeated, and accepted excerpts still "
            "require current source and field verification."
        ),
    }


def resolve_turn_imagery(
    ctx: AppContext,
    field: dict[str, Any],
    job_id: str,
    expected_sha256: str | None,
) -> dict[str, Any]:
    from agronomy_agent.server.services.imagery_service import selected_observation
    from agronomy_agent.server.storage import imagery_job_store as jobs

    job = jobs.get_job(ctx.store, job_id, field_id=field["id"])
    if not job or job["workspace_id"] != field["workspace_id"]:
        raise HTTPException(404, "Image analysis not found for this field")
    result = selected_observation(
        ctx.settings,
        field,
        job,
        current_revision=jobs.current_geometry_revision(ctx.store, field["id"]),
    )
    if result is None or (expected_sha256 is not None and result["result_sha256"] != expected_sha256):
        raise HTTPException(
            409,
            detail={
                "code": "imagery_evidence_unavailable",
                "boundary": "The selected analysis could not be verified. Choose an available analysis or remove it from the question.",
            },
        )
    return result


def authorize_turn_field_context(
    ctx: AppContext,
    request: Request,
    session_context: dict[str, Any] | None,
    *,
    imagery_job_id: uuid.UUID | str | None = None,
    imagery_result_sha256: str | None = None,
) -> dict[str, Any] | None:
    def canonical_geometry(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        if value.get("kind") == "point":
            point = value.get("point")
            if isinstance(point, dict):
                value = {"type": "Point", "coordinates": [point.get("lon"), point.get("lat")]}
        elif value.get("kind") == "geojson":
            value = value.get("geojson")
        elif value.get("kind") == "polygon":
            points = value.get("points")
            if isinstance(points, list) and points:
                ring = [
                    [point.get("lon"), point.get("lat")]
                    for point in points
                    if isinstance(point, dict)
                ]
                if ring and ring[0] != ring[-1]:
                    ring.append(ring[0])
                value = {"type": "Polygon", "coordinates": [ring]}
        try:
            return validate_geojson_geometry(value)
        except (TypeError, ValueError):
            return value

    if not isinstance(session_context, dict):
        return session_context
    outer = dict(session_context)
    inner_value = outer.get("field_context")
    inner = dict(inner_value) if isinstance(inner_value, dict) else {}
    for server_only in ("field_history", "field_answer_history", "field_data", "imagery_observation"):
        inner.pop(server_only, None)
    outer.pop("imagery_observation", None)
    outer_field_id = str(outer.get("field_context_id") or "").strip()
    inner_field_id = str(inner.get("field_context_id") or "").strip()
    if outer_field_id and inner_field_id and outer_field_id != inner_field_id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "field_context_binding_mismatch",
                "boundary": "The turn cannot bind two different field identifiers.",
            },
        )
    field_context_id = outer_field_id or inner_field_id
    if not field_context_id:
        if imagery_job_id is not None:
            raise HTTPException(404, "Image analysis not found for this field")
        outer["field_context"] = inner
        return outer

    user = ctx.resolve_user(request)
    record = ctx.store.get_phase4_field_context(field_context_id)
    if not record or field_metadata(record).get("kind") != "map_field":
        raise HTTPException(status_code=404, detail="field not found")
    ctx.require_workspace(user, record["workspace_id"])
    stored = format_field_record(record)
    stored_country = _country_for_jurisdiction(stored.get("jurisdiction") or "")

    mismatch_fields: list[str] = []
    for key in ("country", "country_code"):
        supplied = str(inner.get(key) or "").strip()
        if supplied and _normalize_field_country(supplied) != stored_country:
            mismatch_fields.append(key)
    for inner_key, stored_key in (
        ("crop", "crop"),
        ("region", "region"),
        ("jurisdiction", "jurisdiction"),
        ("concern", "concern"),
    ):
        supplied = str(inner.get(inner_key) or "").strip()
        authoritative = str(stored.get(stored_key) or "").strip()
        if supplied and authoritative and supplied != authoritative:
            mismatch_fields.append(inner_key)
    if inner.get("geometry") is not None and stored.get("geometry") is not None:
        supplied_geometry = json.dumps(
            canonical_geometry(inner.get("geometry")),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        stored_geometry = json.dumps(
            canonical_geometry(stored.get("geometry")),
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
        if supplied_geometry != stored_geometry:
            mismatch_fields.append("geometry")
    if mismatch_fields:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "field_context_snapshot_mismatch",
                "mismatch_fields": sorted(set(mismatch_fields)),
                "boundary": (
                    "The client-supplied field snapshot differs from the authorized stored field. "
                    "Reload the field before asking so another country, crop, concern, or geometry is not "
                    "silently attached to its history."
                ),
            },
        )

    for key in ("province", "province_state", "state", "state_alpha", "county", "county_name", "county_rm", "mapped_location"):
        inner.pop(key, None)
    from agronomy_agent.server.services.field_location import mapped_location, routing_location

    saved_location = {**record, "country": stored_country, "province_state": stored.get("jurisdiction") or None}
    mapped = mapped_location(saved_location)
    country, province = routing_location(saved_location, mapped)
    if mapped["country"]:
        inner["mapped_location"] = mapped
    if country and mapped["county_rm"]:
        inner["county"] = mapped["county_rm"]
    inner.update(
        {
            "field_context_id": field_context_id,
            "field_conversation_key": str(outer.get("field_conversation_key") or f"field:{field_context_id}"),
            "crop": stored.get("crop") or inner.get("crop"),
            "region": stored.get("region") or None,
            "jurisdiction": province,
            "province_state": province,
            "country": country,
            "country_code": {"Canada": "CA", "United States": "US"}.get(country),
            "concern": stored.get("concern") or inner.get("concern"),
            "geometry": canonical_geometry(stored.get("geometry") or inner.get("geometry")),
            "regional_context": stored.get("regionalContext"),
        }
    )
    selected_season = season_identity(outer)
    inner.pop("field_season_lineage", None)
    if selected_season is not None:
        from agronomy_agent.server.storage.farm_store import get_season

        season_record = get_season(ctx.store, field_context_id, selected_season)
        inner.update(
            {
                "field_season": selected_season,
                "crop_year": selected_season,
                "crop": season_record.get("crop") if season_record else None,
                "season_crop_status": "grower_confirmed" if season_record and season_record.get("crop") else "unknown",
                "field_season_lineage": {
                    "season": selected_season,
                    "crops": season_record.get("crops", []) if season_record else [],
                    "crop_system": season_record.get("crop_system", "unknown") if season_record else "unknown",
                    "revision": season_record.get("revision", 0) if season_record else 0,
                    "snapshot_sha256": hash_payload(season_record),
                    "status": "saved" if season_record else "unknown",
                },
            }
        )
        outer["crop"] = inner["crop"]
    stored_geo_priors = stored.get("geoPriors") if isinstance(stored.get("geoPriors"), dict) else {}
    for key in (
        "candidate_regions",
        "regional_intersections",
        "regional_feature_collection",
        "geo_errors",
        "official_layer_status",
        "uncertainty",
        "used_as_prior_only",
        "not_field_specific_fact",
        "disclaimer",
    ):
        if key in stored_geo_priors:
            inner[key] = stored_geo_priors[key]
    geo_context_lineage = (
        stored.get("geoContextLineage") if isinstance(stored.get("geoContextLineage"), dict) else {}
    )
    history = field_answer_context(ctx, request=request, user=user, field_context_id=field_context_id)
    if history["records"]:
        inner["field_answer_history"] = history
    if imagery_job_id is not None:
        inner["imagery_observation"] = resolve_turn_imagery(ctx, record, str(imagery_job_id), imagery_result_sha256)
    outer.update(
        {
            "field_context_id": field_context_id,
            "field_conversation_key": str(outer.get("field_conversation_key") or f"field:{field_context_id}"),
            "field_record_updated_at": record.get("updated_at"),
            "field_access_authorized": True,
            "field_access_workspace_id": record["workspace_id"],
            "geo_context_binding_status": "stored_field_snapshot" if stored_geo_priors else "not_available",
            "geo_context_snapshot_sha256": geo_context_lineage.get("snapshot_sha256"),
            "field_context": inner,
        }
    )
    return outer


def _field_event_sync_http_error(exc: FieldEventSyncError) -> HTTPException:
    conflict_codes = {
        "divergent_head",
        "partial_overlap",
        "event_id_collision",
        "local_chain_invalid",
        "unknown_base_head",
    }
    return HTTPException(
        status_code=409 if exc.code in conflict_codes else 422,
        detail={
            "code": exc.code,
            "message": str(exc),
            **exc.context,
            "boundary": (
                "Field-history synchronization is fast-forward only. Divergent histories are preserved "
                "for human reconciliation and are never silently merged."
            ),
        },
    )


def _plan_quebec_lidar_pack_for_web(field_geometry: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    from agronomy_agent.offline_context_packs import (
        plan_quebec_lidar_field_pack,
        public_quebec_lidar_pack_receipt,
    )

    plan = plan_quebec_lidar_field_pack(field_geometry=field_geometry)
    return plan, public_quebec_lidar_pack_receipt(plan)


def register_field_routes(app: FastAPI, ctx: AppContext) -> None:
    def field_event_operation_scope(user: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        return {
            "protocol": FIELD_EVENT_OPERATION_PROTOCOL,
            "actor_user_id": user["id"],
            "workspace_id": record["workspace_id"],
            "field_context_id": record["id"],
        }

    def check_field_event_operation_scope(
        payload: FieldEventCreate, user: dict[str, Any], record: dict[str, Any]
    ) -> None:
        if payload.client_operation_id and getattr(ctx.store, "backend", "sqlite") != "sqlite":
            raise HTTPException(status_code=501, detail={"code": "field_event_idempotency_unavailable"})
        expected = (payload.expected_actor_user_id, payload.expected_workspace_id, payload.expected_operation_protocol)
        if not any(value is not None for value in expected):
            return
        if not payload.client_operation_id or not all(value is not None for value in expected):
            raise HTTPException(status_code=409, detail={"code": "field_event_scope_required"})
        if str(payload.expected_actor_user_id) != user["id"]:
            raise HTTPException(status_code=409, detail={"code": "field_event_actor_changed"})
        if str(payload.expected_workspace_id) != record["workspace_id"]:
            raise HTTPException(status_code=409, detail={"code": "field_event_workspace_changed"})
        if payload.expected_operation_protocol != FIELD_EVENT_OPERATION_PROTOCOL:
            raise HTTPException(status_code=409, detail={"code": "field_event_protocol_changed"})

    def field_event_operation_receipt(
        payload: FieldEventCreate, user: dict[str, Any], record: dict[str, Any], event: dict[str, Any]
    ) -> dict[str, Any]:
        if not payload.client_operation_id:
            return {}
        return {
            "operation": {
                **field_event_operation_scope(user, record),
                "operation_id": str(payload.client_operation_id),
                "event_id": event["id"],
            }
        }

    async def list_fields(request: Request) -> dict[str, Any]:
        user = ctx.resolve_user(request)
        workspace = ctx.local_workspace(user)
        contexts = [
            context
            for context in ctx.store.list_phase4_field_contexts(workspace["id"])
            if field_metadata(context).get("kind") == "map_field"
        ]
        return {
            "schema_version": "open_agronomy_agent.demo_fields.v1",
            "storage": {
                "mode": "account_workspace",
                "workspace_id": workspace["id"],
                "workspace_name": workspace["name"],
                "user_id": user["id"],
                "user_email": user["email"],
                "boundary": "Stored fields are local workspace records; they are not benchmark, RAG, KG, or training data.",
            },
            "fields": [format_field_record(context) for context in contexts],
        }

    async def get_field(field_context_id: str, request: Request) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, False)
        workspace = ctx.require_workspace(user, record["workspace_id"])
        return {
            "schema_version": "open_agronomy_agent.demo_field.v1",
            "storage": {
                "mode": "account_workspace",
                "workspace_id": workspace["id"],
                "workspace_name": workspace["name"],
                "user_id": user["id"],
            },
            "field": format_field_record(record),
        }

    async def create_field(payload: dict[str, Any], request: Request) -> dict[str, Any]:
        if len(json.dumps(payload, default=str)) > 200_000:
            raise HTTPException(status_code=413, detail="field payload is too large")
        user = ctx.resolve_user(request)
        workspace = ctx.local_workspace(user)
        normalized = build_field_write_payload(ctx, payload)
        ctx.require_workspace_write(user, workspace["id"])
        farm_id = payload.get("farmId", payload.get("farm_id"))
        operation_id = payload.get("operationId", payload.get("operation_id"))
        if any(value is not None and (not isinstance(value, str) or not value or len(value) > 80) for value in (farm_id, operation_id)):
            raise HTTPException(422, "Farm and save identities must be bounded strings")
        from agronomy_agent.server.storage.farm_store import create_field_in_farm

        try:
            record = create_field_in_farm(ctx.store, workspace, user["id"], normalized, farm_id, operation_id, payload)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {
            "schema_version": "open_agronomy_agent.demo_field_saved.v1",
            "storage": {
                "mode": "account_workspace",
                "workspace_id": workspace["id"],
                "workspace_name": workspace["name"],
                "user_id": user["id"],
            },
            "field": format_field_record(record),
        }

    async def update_field(field_context_id: str, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        if len(json.dumps(payload, default=str)) > 200_000:
            raise HTTPException(status_code=413, detail="field payload is too large")
        current, user = ctx.authorize_field(request, field_context_id, True)
        workspace = ctx.require_workspace_write(user, current["workspace_id"])
        merged_payload = _merge_partial_field_patch(current, payload)
        expected_updated_at = payload.get("expectedUpdatedAt", payload.get("expected_updated_at"))
        try:
            updated = ctx.store.update_phase4_field_context(
                field_context_id=field_context_id,
                actor_user_id=user["id"],
                expected_updated_at=expected_updated_at,
                payload=build_field_write_payload(
                    ctx,
                    merged_payload,
                    previous_open_metadata=field_metadata(current),
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="field not found")
        return {
            "schema_version": "open_agronomy_agent.demo_field_updated.v1",
            "storage": {
                "mode": "account_workspace",
                "workspace_id": workspace["id"],
                "workspace_name": workspace["name"],
                "user_id": user["id"],
            },
            "field": format_field_record(updated),
        }

    async def delete_field(field_context_id: str, request: Request) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, True)
        workspace = ctx.require_workspace_write(user, record["workspace_id"])
        deleted = ctx.store.delete_phase4_field_context(field_context_id=field_context_id, deleted_by_user_id=user["id"])
        return {
            "schema_version": "open_agronomy_agent.demo_field_deleted.v1",
            "storage": {"mode": "account_workspace", "workspace_id": workspace["id"], "user_id": user["id"]},
            "field": format_field_record(deleted or record),
        }

    async def plan_quebec_lidar_pack(field_context_id: str, request: Request) -> dict[str, Any]:
        record, _ = ctx.authorize_field(request, field_context_id, False)
        field_record = format_field_record(record)
        jurisdiction = str(field_record.get("jurisdiction") or "").strip().lower()
        if jurisdiction not in {"quebec", "québec", "qc"}:
            raise HTTPException(status_code=422, detail="Quebec LiDAR context packs require a saved Quebec field")
        try:
            geometry = geometry_to_geojson(field_record["geometry"])
            plan, receipt = _plan_quebec_lidar_pack_for_web(geometry)
        except ValueError as exc:
            message = str(exc)
            if any(marker in message.lower() for marker in ("is missing", "byte count mismatch", "sha256 mismatch")):
                raise HTTPException(
                    status_code=503,
                    detail={
                        "status": "source_index_not_prepared",
                        "message": (
                            "The verified Quebec LiDAR index is unavailable or changed. "
                            "An operator must run the fetch-index command while connected."
                        ),
                        "network_request_attempted": False,
                    },
                ) from exc
            raise HTTPException(status_code=422, detail=message) from exc
        return {
            "schema_version": "open_agronomy_agent.demo_quebec_lidar_pack_plan.v1",
            "status": receipt["status"],
            "field_context_id": field_context_id,
            "plan_sha256": plan["plan_sha256"],
            "receipt": receipt,
            "preparation": {
                "planning_network_request_attempted": False,
                "private_plan_retained_by_server": False,
                "automatic_download_started": False,
                "download_requires_explicit_operator_network_permission": True,
                "operator_workflow": "docs/public/operations/quebec-terrain.md",
            },
            "boundary": (
                "This local check reports source availability only. It does not download "
                "tiles, establish current field conditions, or create recommendation-grade evidence."
            ),
        }

    async def list_field_events(field_context_id: str, request: Request) -> dict[str, Any]:
        ctx.authorize_field(request, field_context_id, False)
        events = ctx.store.list_phase4_field_events(field_context_id)
        return {
            "schema_version": "open_agronomy_agent.demo_field_events.v1",
            "field_context_id": field_context_id,
            "event_count": len(events),
            "events": events,
            "chain": ctx.store.verify_phase4_field_event_chain(field_context_id),
            "boundary": "Field records are append-only. A correction points to an earlier record without erasing it.",
        }

    async def get_field_event_operation_scope(field_context_id: str, request: Request) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, True)
        if getattr(ctx.store, "backend", "sqlite") != "sqlite":
            raise HTTPException(status_code=501, detail={"code": "field_event_idempotency_unavailable"})
        return field_event_operation_scope(user, record)

    async def append_field_event(field_context_id: str, payload: FieldEventCreate, request: Request) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, True)
        check_field_event_operation_scope(payload, user, record)
        try:
            event = ctx.store.append_phase4_field_event(
                field_context=record,
                recorded_by_user_id=user["id"],
                payload=payload.model_dump(mode="json", exclude_none=True),
            )
        except FieldEventOperationConflict as exc:
            raise HTTPException(status_code=409, detail={"code": "field_event_operation_conflict", "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "schema_version": "open_agronomy_agent.demo_field_event_appended.v1",
            **field_event_operation_receipt(payload, user, record, event),
            "event": event,
            "chain": ctx.store.verify_phase4_field_event_chain(field_context_id),
        }

    async def export_field_event_sync(
        field_context_id: str,
        request: Request,
        after_sha256: str | None = None,
    ) -> dict[str, Any]:
        ctx.authorize_field(request, field_context_id, False)
        try:
            return ctx.store.export_phase4_field_event_sync(field_context_id, after_sha256=after_sha256)
        except FieldEventSyncError as exc:
            raise _field_event_sync_http_error(exc) from exc

    async def import_field_event_sync(
        field_context_id: str,
        payload: FieldEventSyncRequest,
        request: Request,
    ) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, True)
        try:
            return ctx.store.import_phase4_field_event_sync(
                field_context=record,
                syncing_user_id=user["id"],
                source_device_id=payload.source_device_id,
                base_head_sha256=payload.base_head_sha256,
                events=[event.model_dump(mode="json", exclude_none=False) for event in payload.events],
            )
        except FieldEventSyncError as exc:
            raise _field_event_sync_http_error(exc) from exc

    async def field_history(field_context_id: str, request: Request) -> dict[str, Any]:
        record, user = ctx.authorize_field(request, field_context_id, False)
        history: list[dict[str, Any]] = []
        for session in ctx.store.list_sessions(include_archived=True):
            if not ctx.session_visible_to_user(session, request=request, user=user):
                continue
            session_context = session.get("context") if isinstance(session.get("context"), dict) else {}
            session_extra = session_context.get("extra") if isinstance(session_context.get("extra"), dict) else {}
            session_field_id = session_context.get("field_context_id") or session_extra.get("field_context_id")
            for turn in session.get("turns", []):
                trace = turn.get("trace") if isinstance(turn.get("trace"), dict) else {}
                metadata = trace.get("metadata") if isinstance(trace.get("metadata"), dict) else {}
                lineage = metadata.get("field_lineage") if isinstance(metadata.get("field_lineage"), dict) else {}
                lineage_field_id = lineage.get("field_context_id")
                if lineage_field_id != field_context_id and not (
                    not lineage_field_id and session_field_id == field_context_id
                ):
                    continue
                stored_turn = ctx.store.get_turn(str(turn.get("turn_id") or ""))
                feedback = (
                    stored_turn.get("feedback")
                    if isinstance(stored_turn, dict) and isinstance(stored_turn.get("feedback"), dict)
                    else {}
                )
                history.append(
                    {
                        "session_id": session["session_id"],
                        "session_title": session.get("title"),
                        "turn_id": turn.get("turn_id"),
                        "created_at": turn.get("created_at"),
                        "question": turn.get("user_message"),
                        "answer": turn.get("answer"),
                        "answer_status": turn.get("answer_status"),
                        "answer_integrity_receipt": (
                            stored_turn.get("answer_integrity_receipt")
                            if isinstance(stored_turn, dict)
                            else turn.get("answer_integrity_receipt")
                        ),
                        "feedback": {
                            key: feedback.get(key)
                            for key in ("rating", "accepted", "correction", "reviewer_notes", "answer_status")
                            if feedback.get(key) is not None
                        },
                        "route": trace.get("route"),
                        "field_lineage": lineage or None,
                        "binding_status": (
                            "verified_snapshot" if lineage_field_id == field_context_id else "legacy_session_binding"
                        ),
                        "knowledge_coverage": answer_time_knowledge_coverage(trace),
                        "retrieved_document_count": len(trace.get("retrieved_docs") or []),
                        "tool_invocation_count": len(trace.get("tool_invocations") or []),
                    }
                )
        history.sort(key=lambda item: str(item.get("created_at") or ""))
        field_events = ctx.store.list_phase4_field_events(field_context_id)
        field_event_chain = ctx.store.verify_phase4_field_event_chain(field_context_id)
        field_record = format_field_record(record)
        return {
            "schema_version": "open_agronomy_agent.demo_field_history.v4",
            "field": {
                key: field_record.get(key)
                for key in (
                    "id",
                    "field_context_id",
                    "name",
                    "crop",
                    "region",
                    "jurisdiction",
                    "acres",
                    "createdAt",
                    "updatedAt",
                    "storageMode",
                )
            },
            "event_count": len(field_events),
            "events": field_events,
            "event_chain": field_event_chain,
            "turn_count": len(history),
            "turns": history,
            "boundary": (
                "Field records are append-only and corrections preserve the prior record. "
                "verified_snapshot answers carry a hash of the exact field context used; "
                "verified answer_integrity_receipt records bind immutable answer content and trace hashes; "
                "this verifies context lineage, not answer correctness. "
                "Later turns may use prior questions and human review for continuity, but prior model answers "
                "are never promoted to agronomic evidence and rejected outputs must not be repeated. "
                "Canadian knowledge coverage is the minimized answer-time trace snapshot, not a current-coverage lookup. "
                "legacy_session_binding, legacy_not_captured receipts, or not_captured coverage must be reviewed before action."
            ),
        }

    # Register canonical /api/fields/* endpoints AND thin /api/demo/fields/* compatibility aliases.
    for prefix in ("/api/fields", "/api/demo/fields"):
        app.add_api_route(prefix, list_fields, methods=["GET"])
        app.add_api_route(prefix, create_field, methods=["POST"], status_code=201)
        app.add_api_route(f"{prefix}/{{field_context_id}}", get_field, methods=["GET"])
        app.add_api_route(f"{prefix}/{{field_context_id}}", update_field, methods=["PATCH"])
        app.add_api_route(f"{prefix}/{{field_context_id}}", delete_field, methods=["DELETE"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/context-packs/quebec-lidar/plan", plan_quebec_lidar_pack, methods=["POST"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/events", list_field_events, methods=["GET"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/events/operation-scope", get_field_event_operation_scope, methods=["GET"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/events", append_field_event, methods=["POST"], status_code=201)
        app.add_api_route(f"{prefix}/{{field_context_id}}/events/sync", export_field_event_sync, methods=["GET"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/events/sync", import_field_event_sync, methods=["POST"])
        app.add_api_route(f"{prefix}/{{field_context_id}}/history", field_history, methods=["GET"])

"""Geospatial layer catalog, regional intersections, priors, and boundary upload routes."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile

from agronomy_agent.server.deps import AppContext
from agronomy_agent.server.services.geospatial_service import (
    REGION_LAYERS,
    attach_region_intersections_to_upload,
    intersect_region_layers,
    layer_catalog,
    official_layer_status,
    parse_boundary_upload,
    query_region_layers,
)
from agronomy_agent.server.services.spatial_pack_manager import (
    SpatialPackConflictError,
    SpatialPackInstallError,
    SpatialPackNotFoundError,
    SpatialPackOfflineError,
    SpatialPackUnmanagedError,
)


def _active_region_layers() -> Any:
    import agronomy_agent.server.app as app_module

    return getattr(app_module, "REGION_LAYERS", REGION_LAYERS)


def unregistered_catalog_row(row: dict[str, Any]) -> bool:
    active_layers = _active_region_layers()
    return (
        row.get("source") in ("bundled_official_geospatial_layer", "official_arcgis_feature_service")
        and str(row.get("layer_id") or row.get("layer") or "") not in active_layers
    )


def present_geo_label(label: str, priors: Any) -> str:
    if not label or not isinstance(priors, dict):
        return label
    for key in ("candidate_regions", "regional_intersections"):
        rows = priors.get(key)
        if isinstance(rows, list) and any(
            isinstance(row, dict)
            and unregistered_catalog_row(row)
            and label == f"{row.get('system')} {row.get('code')}"
            for row in rows
        ):
            return ""
    return label


def present_geo_priors(value: Any) -> dict[str, Any] | None:
    """Project current mapped context without rewriting the stored snapshot."""
    if not isinstance(value, dict):
        return None
    result = deepcopy(value)
    legacy_codes = {"CA_PRAIRIES_STUB", "GL_ON_STUB", "CORN_BELT_STUB"}
    candidates = result.get("candidate_regions")
    candidates = candidates if isinstance(candidates, list) else []
    kept = [
        candidate
        for candidate in candidates
        if not (
            isinstance(candidate, dict)
            and (
                candidate.get("source") == "local_rule_stub"
                or str(candidate.get("code") or "").upper() in legacy_codes
            )
        )
    ]
    previous = result.get("presentation") or {}
    excluded = len(kept) != len(candidates) or (
        isinstance(previous, dict)
        and previous.get("schema_version") == "open_agronomy_agent.geo_prior_presentation.v1"
        and previous.get("legacy_text_candidates_excluded") is True
    )
    result["candidate_regions"] = [row for row in kept if isinstance(row, dict) and not unregistered_catalog_row(row)]
    original_intersections = result.get("regional_intersections")
    if isinstance(original_intersections, list):
        result["regional_intersections"] = [
            row for row in original_intersections if isinstance(row, dict) and not unregistered_catalog_row(row)
        ]
    active_layers = _active_region_layers()
    for key in ("geo_errors", "official_layer_status"):
        if isinstance(result.get(key), list):
            result[key] = [
                row
                for row in result[key]
                if isinstance(row, dict) and str(row.get("layer_id") or "") in active_layers
            ]
    feature_collection = result.get("regional_feature_collection")
    if isinstance(feature_collection, dict) and isinstance(feature_collection.get("features"), list):
        feature_collection["features"] = [
            feature
            for feature in feature_collection["features"]
            if isinstance(feature, dict)
            and isinstance(feature.get("properties"), dict)
            and str(feature["properties"].get("layer_id") or "") in active_layers
        ]
    if excluded:
        legacy_evidence = {
            "string_match:iowa",
            "string_match:des_moines_lobe",
            "string_match:ia",
            "string_match:canadian_prairies",
            "string_match:great_lakes",
            "string_match:central_corn_belt",
        }
        if isinstance(result.get("evidence"), list):
            result["evidence"] = [
                item for item in result["evidence"] if not (isinstance(item, str) and item in legacy_evidence)
            ]
    if (
        not result["candidate_regions"]
        and not result.get("regional_intersections")
        and (excluded or candidates or original_intersections)
    ):
        if isinstance(result.get("evidence"), list):
            result["evidence"] = [item for item in result["evidence"] if item != "official_polygon_intersection"]
        result["uncertainty"] = "unknown"
        result["disclaimer"] = "No verified mapped regional context is available. Location text remains declared context."
        result["ui_notice"] = result["disclaimer"]
    result["presentation"] = {
        "schema_version": "open_agronomy_agent.geo_prior_presentation.v1",
        "legacy_text_candidates_excluded": excluded,
        "boundary": "Stored source snapshots are preserved; legacy text proxies do not establish mapped coverage.",
    }
    return result


def geo_priors_for_location(location_text: str) -> dict[str, Any]:
    disclaimer = "No verified mapped regional context is available from location text alone."
    return {
        "location_text": location_text.strip(),
        "candidate_regions": [],
        "boosted_namespaces": ["regional_environment"],
        "evidence": [],
        "missing_context": ["province/state", "county/RM", "soil series or texture", "drainage class"],
        "uncertainty": "unknown",
        "used_as_prior_only": True,
        "not_field_specific_fact": True,
        "disclaimer": disclaimer,
        "ui_notice": disclaimer,
        "recommended_followups": [
            "Confirm administrative region and nearest extension jurisdiction.",
            "Use verified mapped layers before interpreting regional coverage.",
        ],
    }


def register_geo_routes(app: FastAPI, ctx: AppContext) -> None:
    @app.get("/api/geo/layers")
    async def public_geo_layer_catalog() -> dict[str, Any]:
        return layer_catalog(network_mode=ctx.settings.network_mode)

    @app.get("/api/geo/packs")
    def list_spatial_packs() -> dict[str, Any]:
        return ctx.get_spatial_pack_manager().list_packs(network_mode=ctx.settings.network_mode)

    @app.post("/api/geo/packs/{profile_id}/install", status_code=202)
    def install_spatial_pack(
        profile_id: str,
        request: Request,
        background: BackgroundTasks,
    ) -> dict[str, Any]:
        ctx.resolve_user(request)
        manager = ctx.get_spatial_pack_manager()
        try:
            started, pack = manager.start_install(
                profile_id,
                network_mode=ctx.settings.network_mode,
            )
        except SpatialPackNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (
            SpatialPackOfflineError,
            SpatialPackConflictError,
            SpatialPackUnmanagedError,
            SpatialPackInstallError,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if started:
            background.add_task(manager.run_install, profile_id)
        return {"status": "installing", "pack": pack}

    @app.post("/api/geo/packs/{profile_id}/verify")
    def verify_spatial_pack(profile_id: str, request: Request) -> dict[str, Any]:
        ctx.resolve_user(request)
        manager = ctx.get_spatial_pack_manager()
        try:
            return manager.verify_pack(profile_id)
        except SpatialPackNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/geo/packs/{profile_id}")
    def remove_spatial_pack(profile_id: str, request: Request) -> dict[str, Any]:
        ctx.resolve_user(request)
        manager = ctx.get_spatial_pack_manager()
        try:
            return manager.remove_pack(profile_id)
        except SpatialPackNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (SpatialPackConflictError, SpatialPackUnmanagedError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/geo/regions")
    async def public_geo_regions(bbox: str, layers: str | None = None) -> dict[str, Any]:
        try:
            bbox_values = tuple(float(value.strip()) for value in bbox.split(","))
            if len(bbox_values) != 4:
                raise ValueError("bbox must contain four comma-separated values")
            layer_ids = [value.strip() for value in layers.split(",") if value.strip()] if layers else None
            return query_region_layers(
                bbox=bbox_values,
                layer_ids=layer_ids,
                network_mode=ctx.settings.network_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/geo/intersections")
    async def public_geo_intersections(payload: dict[str, Any]) -> dict[str, Any]:
        import agronomy_agent.server.app as app_module

        intersect_fn = getattr(app_module, "intersect_region_layers", intersect_region_layers)
        geometry = payload.get("geometry")
        layers = payload.get("layers")
        layer_ids = [str(value) for value in layers] if isinstance(layers, list) else None
        try:
            return intersect_fn(
                geometry=geometry,
                layer_ids=layer_ids,
                network_mode=ctx.settings.network_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/geo/boundary-upload")
    async def public_geo_boundary_upload(file: UploadFile = File(...), intersect: bool = False) -> dict[str, Any]:
        raw = await file.read()
        try:
            parsed = parse_boundary_upload(
                filename=str(file.filename or "boundary"),
                content_type=str(file.content_type or "application/octet-stream"),
                raw=raw,
            )
            if intersect:
                return attach_region_intersections_to_upload(
                    parsed,
                    network_mode=ctx.settings.network_mode,
                )
            return parsed
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/geo/priors")
    async def public_geo_priors(payload: dict[str, Any]) -> dict[str, Any]:
        location_text = str(payload.get("location_text") or "").strip()
        if not location_text:
            raise HTTPException(status_code=422, detail="location_text is required")
        if len(location_text) > 500:
            raise HTTPException(status_code=422, detail="location_text must be 500 characters or fewer")
        priors = geo_priors_for_location(location_text)
        geometry = payload.get("geometry")
        if isinstance(geometry, dict):
            import agronomy_agent.server.app as app_module

            intersect_fn = getattr(app_module, "intersect_region_layers", intersect_region_layers)
            layer_status_fn = getattr(app_module, "official_layer_status", official_layer_status)
            try:
                intersections = intersect_fn(
                    geometry=geometry,
                    layer_ids=None,
                    network_mode=ctx.settings.network_mode,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if intersections["intersections"]:
                priors["candidate_regions"] = [
                    {
                        "label": item["name"],
                        "name": item["name"],
                        "layer": item["layer_id"],
                        "system": item["system"],
                        "code": item["code"],
                        "confidence": item["confidence"],
                        "match_reason": item["match_reason"],
                        "priors": ["official polygon intersection", "use as regional context prior"],
                        "evidence_terms": [item["code"], item["name"]],
                        "source": item["source"],
                    }
                    for item in intersections["intersections"]
                ]
                priors["evidence"] = [*priors.get("evidence", []), "official_polygon_intersection"]
                priors["uncertainty"] = "low" if intersections["intersections"][0]["confidence"] >= 0.9 else "medium"
            priors["regional_intersections"] = intersections["intersections"]
            priors["regional_feature_collection"] = intersections["feature_collection"]
            priors["geo_errors"] = intersections["errors"]
            priors["official_layer_status"] = layer_status_fn(intersections)
        return present_geo_priors(priors) or priors

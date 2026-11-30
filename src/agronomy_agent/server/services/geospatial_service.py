from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from agronomy_agent.paths import repo_path
from agronomy_agent.geospatial import source_integrity as _source_integrity
from agronomy_agent.geospatial.geometry import canonical_geometry, geodesic_metrics, geometry_shape
from agronomy_agent.geospatial.vector_io import read_vector_upload
from agronomy_agent.geospatial.json_properties import bounded_json_properties, bounded_json_value
from agronomy_agent.geospatial.source_integrity import local_layer_integrity
from agronomy_agent.server.settings import is_test_runtime, platform_app_data_dir

if TYPE_CHECKING:
    from shapely.geometry.base import BaseGeometry


GEO_SERVICE_SCHEMA_VERSION = "open_agronomy_agent.geo_service.v1"
BOUNDARY_UPLOAD_SCHEMA_VERSION = "open_agronomy_agent.boundary_upload.v1"
CACHE_DIR = repo_path(os.getenv("AGRONOMY_AGENT_GEO_CACHE_DIR", "data/derived/geo_cache"))
HTTP_TIMEOUT_SECONDS = 25
MAX_FEATURES_PER_LAYER = 80
MAX_REMOTE_REGION_VERTICES = 20_000
MAX_BBOX_SPAN_DEGREES = 12.0
OFFLINE_INTERSECTION_CACHE_TTL_SECONDS = 300
OFFLINE_INTERSECTION_CACHE_MAX_ENTRIES = 8
_OFFLINE_INTERSECTION_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
_OFFLINE_INTERSECTION_CACHE_LOCK = threading.Lock()
UPLOAD_LABEL_FIELDS = (
    "name",
    "Name",
    "NAME",
    "field",
    "FIELD",
    "field_name",
    "FieldName",
    "FIELD_NAME",
    "farm",
    "FARM",
)


@dataclass(frozen=True)
class RegionLayer:
    id: str
    label: str
    system: str
    service_url: str
    source_url: str
    color: str
    code_fields: tuple[str, ...]
    name_fields: tuple[str, ...]
    query_backend: str = "arcgis_feature_service"
    local_database: str | None = None
    local_match_reason: str = "Bundled official polygon intersection"
    boundary: str = "Official regional map context; not field truth or a legal boundary."
    country_code: str | None = None


_ACTIVE_APP_DATA_DIR_LOCK = threading.Lock()
_ACTIVE_APP_DATA_DIR: Path | None = None

_LOCAL_LAYER_SPECS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "ca_statcan_2021_provinces_territories": (
        "AGRONOMY_AGENT_CA_STATCAN_2021_PR_DB_PATH",
        "ca_statcan_2021_provinces_territories.sqlite3",
        ("canada-context-boundaries-v1", "field-location-v1"),
    ),
    "ca_statcan_2021_census_agricultural_regions": (
        "AGRONOMY_AGENT_CA_STATCAN_2021_CAR_DB_PATH",
        "ca_statcan_2021_census_agricultural_regions.sqlite3",
        ("canada-context-boundaries-v1",),
    ),
    "ca_aafc_terrestrial_ecoregions_v2_2": (
        "AGRONOMY_AGENT_CA_AAFC_ECOREGION_DB_PATH",
        "ca_aafc_terrestrial_ecoregions_v2_2.sqlite3",
        ("canada-context-boundaries-v1",),
    ),
    "sk_detailed_soil": (
        "AGRONOMY_AGENT_SK_DETAILED_SOIL_DB_PATH",
        "sk_detailed_soil.sqlite3",
        ("prairie-dss-v1",),
    ),
    "ab_detailed_soil": (
        "AGRONOMY_AGENT_AB_DETAILED_SOIL_DB_PATH",
        "ab_detailed_soil.sqlite3",
        ("prairie-dss-v1",),
    ),
    "mb_detailed_soil": (
        "AGRONOMY_AGENT_MB_DETAILED_SOIL_DB_PATH",
        "mb_detailed_soil.sqlite3",
        ("prairie-dss-v1",),
    ),
}
_BUILTIN_LAYER_OBJECTS: dict[str, RegionLayer] = {}


def get_managed_app_data_dir() -> Path | None:
    """Return the active managed app-data root for spatial pack auto-discovery.

    Under pytest, returns None unless an explicit app-data dir was configured via
    set_managed_app_data_dir() or AGRONOMY_AGENT_APP_DATA_DIR so tests remain hermetic.
    """
    with _ACTIVE_APP_DATA_DIR_LOCK:
        active = _ACTIVE_APP_DATA_DIR
    if active is not None:
        return active
    env_value = os.getenv("AGRONOMY_AGENT_APP_DATA_DIR")
    if env_value and env_value.strip():
        return Path(env_value).expanduser().resolve()
    if is_test_runtime():
        return None
    return platform_app_data_dir().expanduser().resolve()


def set_managed_app_data_dir(app_data_dir: Path | None) -> None:
    """Bind or clear the active managed app-data directory for in-process discovery."""
    resolved = app_data_dir.expanduser().resolve() if app_data_dir is not None else None
    with _ACTIVE_APP_DATA_DIR_LOCK:
        global _ACTIVE_APP_DATA_DIR
        _ACTIVE_APP_DATA_DIR = resolved


def _managed_database_candidate(
    *,
    filename: str,
    profile_ids: tuple[str, ...],
    app_data_dir: Path | None = None,
) -> Path | None:
    root = app_data_dir if app_data_dir is not None else get_managed_app_data_dir()
    if root is None or not profile_ids:
        return None
    packs_root = root / "spatial-packs"
    for profile_id in profile_ids:
        candidate = packs_root / profile_id / filename
        if candidate.is_file():
            return candidate
    return None


def _local_database_path(
    *,
    environment_variable: str,
    filename: str,
    profile_ids: tuple[str, ...] = (),
    app_data_dir: Path | None = None,
) -> str:
    explicit = os.getenv(environment_variable)
    if explicit:
        return explicit
    spatial_pack_root = os.getenv("AGRONOMY_AGENT_SPATIAL_PACK_ROOT")
    managed = _managed_database_candidate(
        filename=filename,
        profile_ids=profile_ids,
        app_data_dir=app_data_dir,
    )
    if spatial_pack_root:
        override_path = Path(spatial_pack_root).expanduser() / filename
        if override_path.is_file() or managed is None:
            return str(override_path)
    if managed is not None:
        return str(managed)
    return str(repo_path(f"data/derived/geo_layers/{filename}"))


def _effective_local_database(layer: RegionLayer) -> Path:
    """Resolve the active SQLite path for a layer, preserving test-monkeypatched layers."""
    if layer.id in _LOCAL_LAYER_SPECS and layer is _BUILTIN_LAYER_OBJECTS.get(layer.id):
        env_var, filename, profile_ids = _LOCAL_LAYER_SPECS[layer.id]
        return Path(
            _local_database_path(
                environment_variable=env_var,
                filename=filename,
                profile_ids=profile_ids,
            )
        )
    return Path(str(layer.local_database or ""))


def refresh_local_layers(*, app_data_dir: Path | None = None) -> dict[str, str]:
    """Refresh built-in local layer database paths and invalidate caches in-process."""
    if app_data_dir is not None:
        set_managed_app_data_dir(app_data_dir)
    updated: dict[str, str] = {}
    for layer_id, (env_var, filename, profile_ids) in _LOCAL_LAYER_SPECS.items():
        current = REGION_LAYERS.get(layer_id)
        if current is None or current is not _BUILTIN_LAYER_OBJECTS.get(layer_id):
            continue
        resolved_path = _local_database_path(
            environment_variable=env_var,
            filename=filename,
            profile_ids=profile_ids,
            app_data_dir=app_data_dir,
        )
        refreshed = replace(current, local_database=resolved_path)
        REGION_LAYERS[layer_id] = refreshed
        _BUILTIN_LAYER_OBJECTS[layer_id] = refreshed
        updated[layer_id] = resolved_path
    _clear_offline_intersection_cache()
    with _source_integrity._CACHE_LOCK:
        _source_integrity._CACHE.clear()
    return updated


def _local_layer_installed(layer: RegionLayer) -> bool:
    return layer.query_backend == "local_sqlite" and _local_layer_readiness(layer)["status"] == "verified"


ADMINISTRATIVE_LAYER_IDS = frozenset({
    "ca_statcan_2021_census_subdivisions", "ab_municipal_districts",
    "us_tiger_2026_states", "us_tiger_2026_counties",
})


def _local_layer_readiness(layer: RegionLayer) -> dict[str, Any]:
    database = _effective_local_database(layer)
    if layer.id in ADMINISTRATIVE_LAYER_IDS:
        return local_layer_integrity(database, layer_id=layer.id,
                                     registry_path=repo_path("data/manifests/administrative_geospatial_sources.json"))
    return local_layer_integrity(database, layer_id=layer.id)


class LocalLayerIntegrityError(ValueError):
    """A local read crossed a source identity boundary; no rows may be used."""

    def __init__(self, layer: RegionLayer, receipt: dict[str, Any], *, reason: str):
        self.receipt = deepcopy(receipt)
        self.receipt["status"] = "integrity_failed"
        self.receipt["errors"] = [*self.receipt.get("errors", []), reason]
        self.receipt.pop("fingerprint", None)
        self.receipt["fingerprint"] = hashlib.sha256(
            json.dumps(self.receipt, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        super().__init__(f"bundled layer source is integrity_failed: {layer.id}: {reason}")


def _assert_stable_local_source(layer: RegionLayer, expected: dict[str, Any]) -> None:
    observed = _local_layer_readiness(layer)
    if observed.get("status") != "verified" or observed != expected:
        raise LocalLayerIntegrityError(layer, observed, reason="source_changed_during_query")


def _retain_stable_local_sources(
    layers: list[RegionLayer], readiness: dict[str, Any],
    features: list[dict[str, Any]], errors: list[dict[str, Any]],
    intersections: list[dict[str, Any]] | None = None,
) -> bool:
    """Recheck source identity before publishing fresh or cached projections."""
    rejected = False
    for layer in layers:
        if layer.query_backend != "local_sqlite":
            continue
        try:
            _assert_stable_local_source(layer, readiness[layer.id])
        except LocalLayerIntegrityError as exc:
            rejected = True
            readiness[layer.id] = exc.receipt
            errors[:] = [error for error in errors if error.get("layer_id") != layer.id]
            errors.append({"layer_id": layer.id, "message": str(exc), "status": "integrity_failed"})
            features[:] = [feature for feature in features
                if (feature.get("properties") or {}).get("layer_id") != layer.id]
            if intersections is not None:
                intersections[:] = [item for item in intersections if item.get("layer_id") != layer.id]
    return rejected


REGION_LAYERS: dict[str, RegionLayer] = {
    "nrcs_mlra": RegionLayer(
        id="nrcs_mlra",
        country_code="US",
        label="USDA NRCS Major Land Resource Areas",
        system="NRCS MLRA",
        service_url="https://services.arcgis.com/SXbDpmb7xQkk44JV/ArcGIS/rest/services/Major_Land_Resource_Areas/FeatureServer/0",
        source_url="https://www.nrcs.usda.gov/resources/data-and-reports/major-land-resource-area-mlra",
        color="#f1c84b",
        code_fields=("MLRARSYM", "MLRA_ID"),
        name_fields=("MLRA_NAME",),
    ),
    "epa_l3_us": RegionLayer(
        id="epa_l3_us",
        country_code="US",
        label="EPA Level III Ecoregions of the Continental United States",
        system="EPA Level III Ecoregion",
        service_url="https://services2.arcgis.com/FiaPA4ga0iQKduv3/arcgis/rest/services/Level_III_Ecoregions_in_the_US_v1/FeatureServer/0",
        source_url="https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states",
        color="#65a9d4",
        code_fields=("US_L3CODE", "NA_L3CODE"),
        name_fields=("US_L3NAME", "NA_L3NAME"),
    ),
    "canada_ecozones": RegionLayer(
        id="canada_ecozones",
        country_code="CA",
        label="Terrestrial Ecozones of Canada",
        system="AAFC Canada Ecozone",
        service_url="https://services.arcgis.com/lGOekm0RsNxYnT3j/ArcGIS/rest/services/National_ecological_framework_of_Canada_ecozones/FeatureServer/0",
        source_url="https://open.canada.ca/data/en/dataset/3ef8e8a9-8d05-4fea-a8bf-7f5023d2b6e1",
        color="#80b26d",
        code_fields=("ECOZONE_ID", "EZ_CODE", "ECONUM", "OBJECTID"),
        name_fields=("ECOZONE_NAME_EN", "ECOZONE_NAME", "EZ_NAME", "ENAME", "NAME"),
    ),
    "ca_statcan_2021_provinces_territories": RegionLayer(
        id="ca_statcan_2021_provinces_territories",
        country_code="CA",
        label="Statistics Canada Provinces and Territories (2021 Census)",
        system="Statistics Canada 2021 Census geography",
        service_url="",
        source_url="https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/index2021-eng.cfm?year=21",
        color="#667f94",
        code_fields=("code",),
        name_fields=("province_name",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_CA_STATCAN_2021_PR_DB_PATH",
            filename="ca_statcan_2021_provinces_territories.sqlite3",
            profile_ids=("canada-context-boundaries-v1", "field-location-v1"),
        ),
        local_match_reason="Installed Statistics Canada 2021 cartographic-boundary intersection",
        boundary=(
            "A 2021 Census cartographic boundary for geographic orientation and source routing. It is not a "
            "surveyed farm boundary, proof of legal land location or jurisdiction, crop-production evidence, "
            "current field condition, or management authorization."
        ),
    ),
    "ca_statcan_2021_census_agricultural_regions": RegionLayer(
        id="ca_statcan_2021_census_agricultural_regions",
        country_code="CA",
        label="Statistics Canada Census Agricultural Regions (2021 Census)",
        system="Statistics Canada 2021 Census agricultural geography",
        service_url="",
        source_url="https://www12.statcan.gc.ca/census-recensement/2021/geo/sip-pis/boundary-limites/index2021-eng.cfm?year=21",
        color="#849668",
        code_fields=("code",),
        name_fields=("census_agricultural_region",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_CA_STATCAN_2021_CAR_DB_PATH",
            filename="ca_statcan_2021_census_agricultural_regions.sqlite3",
            profile_ids=("canada-context-boundaries-v1",),
        ),
        local_match_reason="Installed Statistics Canada 2021 Census Agricultural Region intersection",
        boundary=(
            "A 2021 Census statistical dissemination geography for organizing region-tagged evidence. It is not "
            "an agronomic management zone, a field boundary, proof of crop production or farm practice, or "
            "authority for a field-specific recommendation."
        ),
    ),
    "ca_aafc_terrestrial_ecoregions_v2_2": RegionLayer(
        id="ca_aafc_terrestrial_ecoregions_v2_2",
        country_code="CA",
        label="AAFC Terrestrial Ecoregions of Canada (v2.2)",
        system="AAFC National Ecological Framework",
        service_url="",
        source_url="https://open.canada.ca/data/en/dataset/ade80d26-61f5-439e-8966-73b352811fe6",
        color="#80b26d",
        code_fields=("code",),
        name_fields=("ecoregion",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_CA_AAFC_ECOREGION_DB_PATH",
            filename="ca_aafc_terrestrial_ecoregions_v2_2.sqlite3",
            profile_ids=("canada-context-boundaries-v1",),
        ),
        local_match_reason="Installed AAFC National Ecological Framework ecoregion intersection",
        boundary=(
            "A National Ecological Framework ecoregion is broad ecological context for organizing evidence by "
            "regional climate, physiography, vegetation, soil, water, and fauna. It is not a current field "
            "observation, a soil test, a crop-suitability decision, a diagnosis, or management-rate authority."
        ),
    ),
    "sk_detailed_soil": RegionLayer(
        id="sk_detailed_soil",
        country_code="CA",
        label="Saskatchewan Detailed Soil Survey (DSS v3, 1:100,000)",
        system="AAFC Saskatchewan Detailed Soil Survey",
        service_url="",
        source_url="https://open.canada.ca/data/en/dataset/3734623c-25c5-4e69-936d-26f764a2807f",
        color="#637d68",
        code_fields=("code",),
        name_fields=("soil_summary",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_SK_DETAILED_SOIL_DB_PATH",
            filename="sk_detailed_soil.sqlite3",
            profile_ids=("prairie-dss-v1",),
        ),
        local_match_reason="Installed OGL-Canada Saskatchewan DSS v3 intersection",
        boundary=(
            "Historical 1:100,000 soil-landscape mapping for nearly all agricultural areas in southern "
            "Saskatchewan. A polygon and its listed components are mapped priors, not proof of soil at a "
            "point or present nutrient supply, pH, drainage performance, compaction, salinity, crop "
            "suitability, or a management rate. Ground-truth mapped differences and use current soil tests "
            "and Saskatchewan guidance."
        ),
    ),
    "ab_detailed_soil": RegionLayer(
        id="ab_detailed_soil",
        country_code="CA",
        label="Alberta Detailed Soil Survey (DSS v3, 1:100,000)",
        system="AAFC Alberta Detailed Soil Survey",
        service_url="",
        source_url="https://sis.agr.gc.ca/cansis/nsdb/dss/v3/index.html",
        color="#7d876e",
        code_fields=("code",),
        name_fields=("soil_summary",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_AB_DETAILED_SOIL_DB_PATH",
            filename="ab_detailed_soil.sqlite3",
            profile_ids=("prairie-dss-v1",),
        ),
        local_match_reason="Bundled OGL-Canada Alberta DSS v3 intersection",
        boundary=(
            "Historical DSS v3 soil-landscape mapping at 1:100,000 for Alberta's agricultural region. "
            "A polygon and its listed components are mapped priors, not proof of soil at a point or present "
            "nutrient supply, pH, drainage performance, compaction, salinity, crop suitability, or a management "
            "rate. Ground-truth mapped differences and use current soil tests and Alberta guidance."
        ),
    ),
    "mb_detailed_soil": RegionLayer(
        id="mb_detailed_soil",
        country_code="CA",
        label="Manitoba Detailed Soil Survey (DSS v3, multiple scales)",
        system="AAFC Manitoba Detailed Soil Survey",
        service_url="",
        source_url="https://sis.agr.gc.ca/cansis/nsdb/dss/v3/index.html",
        color="#7d8875",
        code_fields=("code",),
        name_fields=("soil_summary",),
        query_backend="local_sqlite",
        local_database=_local_database_path(
            environment_variable="AGRONOMY_AGENT_MB_DETAILED_SOIL_DB_PATH",
            filename="mb_detailed_soil.sqlite3",
            profile_ids=("prairie-dss-v1",),
        ),
        local_match_reason="Bundled OGL-Canada Manitoba DSS v3 intersection",
        boundary=(
            "Historical stitched DSS v3 soil-landscape compilation at multiple published scales, concentrated "
            "in agricultural Manitoba with additional mapped areas. A polygon and its listed components are "
            "mapped priors, not proof of soil at a point or present nutrient supply, pH, drainage performance, "
            "compaction, salinity, crop suitability, or a management rate. Ground-truth mapped differences and "
            "use current soil tests and Manitoba guidance."
        ),
    ),
}

_BUILTIN_LAYER_OBJECTS.update(
    {layer_id: REGION_LAYERS[layer_id] for layer_id in _LOCAL_LAYER_SPECS if layer_id in REGION_LAYERS}
)


def layer_catalog(*, network_mode: str = "online") -> dict[str, Any]:
    _validate_network_mode(network_mode)
    readiness = {
        layer.id: _local_layer_readiness(layer)
        for layer in REGION_LAYERS.values() if layer.query_backend == "local_sqlite"
    }
    return {
        "schema_version": GEO_SERVICE_SCHEMA_VERSION,
        "network_mode": network_mode,
        "layers": [
            {
                "id": layer.id,
                "label": layer.label,
                "system": layer.system,
                "source_url": layer.source_url,
                "color": layer.color,
                "source_mode": layer.query_backend,
                "country_code": layer.country_code,
                "available_in_current_mode": (
                    network_mode == "online"
                    if layer.query_backend != "local_sqlite"
                    else readiness[layer.id]["status"] == "verified"
                ),
                "installation_status": (
                    "installed"
                    if layer.query_backend == "local_sqlite" and readiness[layer.id]["status"] == "verified"
                    else "not_installed"
                    if layer.query_backend == "local_sqlite" and readiness[layer.id]["status"] == "missing"
                    else "integrity_failed"
                    if layer.query_backend == "local_sqlite"
                    else "remote"
                ),
                "source_integrity": readiness.get(layer.id),
                "local_asset": _effective_local_database(layer).name
                if layer.query_backend == "local_sqlite"
                else None,
                "boundary": layer.boundary,
            }
            for layer in REGION_LAYERS.values()
        ],
    }


def parse_boundary_upload(*, filename: str, content_type: str | None, raw: bytes) -> dict[str, Any]:
    """Read bounded vector bytes, retaining holes and multipart field boundaries."""
    safe_filename = Path(filename or "boundary").name
    imported = read_vector_upload(filename=safe_filename, raw=raw, content_type=content_type)
    source_format = imported["source_format"]
    features = [
        _upload_feature(feature["geometry"], {
            **feature["properties"],
            "upload_source_layer": feature["source_layer"],
            "upload_source_feature_index": feature["source_feature_index"],
            "upload_source_feature_id": feature.get("source_feature_id"),
        }, index=index, source_format=source_format)
        for index, feature in enumerate(imported["features"])
    ]
    parsed_feature_count = len(features)

    primary_feature, primary_geometry = _primary_upload_feature(features)
    selected_feature_id = str(primary_feature.get("id") or "")
    bbox = _geometry_bbox(primary_geometry)
    acres = _geometry_area_acres(primary_geometry)
    warnings = _upload_warnings(
        parsed_feature_count=parsed_feature_count,
        primary_geometry=primary_geometry,
    )
    return {
        "schema_version": BOUNDARY_UPLOAD_SCHEMA_VERSION,
        "filename": safe_filename,
        "content_type": content_type or "application/octet-stream",
        "source_format": source_format,
        "import_receipt": {key: imported[key] for key in ("schema_version", "source_sha256", "source_bytes")},
        "feature_count": len(features),
        "parsed_feature_count": parsed_feature_count,
        "selected_feature_id": selected_feature_id,
        "geometry": primary_geometry,
        "geometry_type": primary_geometry["type"],
        "bbox": [round(value, 7) for value in bbox],
        "acres": round(acres, 2) if acres else 0,
        "feature_collection": {"type": "FeatureCollection", "features": features},
        "feature_summaries": _upload_feature_summaries(features, selected_feature_id=selected_feature_id),
        "warnings": warnings,
        "coordinate_reference": imported["coordinate_reference"],
        "status_message": _upload_status_message(safe_filename, source_format, len(features), primary_geometry, acres),
        "boundary": (
            "Uploaded boundaries are treated as user-provided field context in WGS84 coordinates; "
            "they are not cadastral, legal, or surveyed acreage evidence."
        ),
    }


def query_region_layers(
    *,
    bbox: tuple[float, float, float, float],
    layer_ids: list[str] | None = None,
    network_mode: str = "online",
    country_scope: str | None = None,
) -> dict[str, Any]:
    west, south, east, north = _validate_bbox(bbox)
    requested_layers = _selected_layers(layer_ids)
    layers, skipped_payload, readiness = _layers_for_request(
        requested_layers,
        network_mode=network_mode,
        country_scope=country_scope,
    )
    features: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for layer in layers:
        try:
            collection = _query_layer(layer, geometry=_arcgis_envelope(west, south, east, north), geometry_type="esriGeometryEnvelope")
            features.extend(_normalize_feature_collection(collection, layer))
        except Exception as exc:  # pragma: no cover - network failures vary.
            errors.append({"layer_id": layer.id, "message": str(exc)})
    _retain_stable_local_sources(layers, readiness, features, errors)
    return {
        "schema_version": GEO_SERVICE_SCHEMA_VERSION,
        "query": {"bbox": [west, south, east, north], "mode": "viewport"},
        "layers": _layer_payload(layers),
        "skipped_layers": skipped_payload,
        "query_attempted_layer_ids": [layer.id for layer in layers],
        "source_qualified_layer_ids": [layer.id for layer in layers
            if layer.query_backend != "local_sqlite" or readiness[layer.id]["status"] == "verified"],
        "source_query_cache_hit": False,
        "source_integrity": readiness,
        "country_scope": country_scope,
        "feature_collection": {"type": "FeatureCollection", "features": features},
        "feature_count": len(features),
        "errors": errors,
        "source_mode": _source_mode(layers),
        "network_policy": _network_policy_payload(
            network_mode=network_mode,
            skipped_layers=[REGION_LAYERS[item["id"]] for item in skipped_payload if item["status"] == "blocked_offline"],
        ),
    }


def intersect_region_layers(
    *,
    geometry: dict[str, Any],
    layer_ids: list[str] | None = None,
    network_mode: str = "online",
    country_scope: str | None = None,
) -> dict[str, Any]:
    from shapely.geometry import shape

    parsed_geometry = _validate_geojson_geometry(geometry)
    bbox = _geometry_bbox(parsed_geometry)
    try:
        query_bbox = _expanded_bbox(bbox)
    except ValueError:
        # The local field can be stored and measured with its full footprint.
        query_bbox = bbox
    remote_span_supported = max(bbox[2] - bbox[0], bbox[3] - bbox[1]) <= MAX_BBOX_SPAN_DEGREES
    requested_layers = _selected_layers(layer_ids)
    layers, skipped_payload, readiness = _layers_for_request(
        requested_layers,
        network_mode=network_mode,
        country_scope=country_scope,
    )
    if not remote_span_supported:
        remote_layers = [layer for layer in layers if layer.query_backend != "local_sqlite"]
        skipped_payload.extend({
            **layer, "status": "unsupported_geometry", "reason": "remote_geometry_span_unsupported",
        } for layer in _layer_payload(remote_layers))
        layers = [layer for layer in layers if layer.query_backend == "local_sqlite"]
    offline_cache_key = (
        _offline_intersection_cache_key(
            parsed_geometry=parsed_geometry, layers=layers,
            request_state={"country_scope": country_scope, "skipped_layers": skipped_payload, "source_integrity": readiness},
        )
        if network_mode == "offline"
        else None
    )
    if offline_cache_key:
        cached = _offline_intersection_cache_get(offline_cache_key)
        if cached is not None:
            cached["query_attempted_layer_ids"] = []
            cached["source_query_cache_hit"] = True
            if _retain_stable_local_sources(layers, readiness,
                    cached["feature_collection"]["features"], cached["errors"], cached["intersections"]):
                cached["source_integrity"] = readiness
                cached["feature_count"] = len(cached["feature_collection"]["features"])
                cached["source_qualified_layer_ids"] = [layer.id for layer in layers
                    if layer.query_backend != "local_sqlite" or readiness[layer.id]["status"] == "verified"]
                cached["source_query_cache_hit"] = False
                cached["source_query_cache_rejected"] = True
            return cached
    field_shape = shape(parsed_geometry)
    field_area_m2 = geodesic_metrics(field_shape)["area_m2"]
    features: list[dict[str, Any]] = []
    intersections: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    source_collection_status: list[dict[str, Any]] = []
    for layer in layers:
        try:
            is_local = layer.query_backend == "local_sqlite"
            if is_local:
                collection = _query_layer(layer, geometry=_arcgis_envelope(*bbox), geometry_type="esriGeometryEnvelope")
            else:
                collection = _query_layer(layer, geometry=_arcgis_geometry(parsed_geometry), geometry_type=_arcgis_geometry_type(parsed_geometry))
            source_collection_status.append(_source_collection_status(collection, layer_id=layer.id))
            layer_features = []
            layer_matches = []
            for feature in _normalize_feature_collection(collection, layer):
                # Installed polygons have already passed layer identity verification.
                # Their coordinate numbers and topology still need validation.
                region_shape = geometry_shape(
                    feature["geometry"], max_vertices=None if is_local else MAX_REMOTE_REGION_VERTICES,
                )
                if is_local and not field_shape.intersects(region_shape):
                    continue
                layer_features.append(feature)
                layer_matches.append(_intersection_record(
                    feature=feature, layer=layer, field=field_shape, region=region_shape, field_area_m2=field_area_m2,
                ))
            features.extend(layer_features)
            intersections.extend(layer_matches)
        except Exception as exc:  # pragma: no cover - network failures vary.
            errors.append({"layer_id": layer.id, "message": str(exc)})
    _retain_stable_local_sources(layers, readiness, features, errors, intersections)
    intersections.sort(key=lambda item: (item["confidence"], item["coverage_estimate"]), reverse=True)
    result = {
        "schema_version": GEO_SERVICE_SCHEMA_VERSION,
        "query": {"bbox": list(query_bbox), "mode": "field_intersection"},
        "layers": _layer_payload(layers),
        "skipped_layers": skipped_payload,
        "query_attempted_layer_ids": [layer.id for layer in layers],
        "source_qualified_layer_ids": [layer.id for layer in layers
            if layer.query_backend != "local_sqlite" or readiness[layer.id]["status"] == "verified"],
        "source_query_cache_hit": False,
        "source_integrity": readiness,
        "country_scope": country_scope,
        "input_geometry": parsed_geometry,
        "intersections": intersections,
        "feature_collection": {"type": "FeatureCollection", "features": features},
        "feature_count": len(features),
        "errors": errors,
        "source_collection_status": source_collection_status,
        "source_mode": _source_mode(layers),
        "network_policy": _network_policy_payload(
            network_mode=network_mode,
            skipped_layers=[REGION_LAYERS[item["id"]] for item in skipped_payload if item["status"] == "blocked_offline"],
        ),
    }
    if offline_cache_key and not errors:
        _offline_intersection_cache_put(offline_cache_key, result)
    return result


def _source_collection_status(collection: Any, *, layer_id: str) -> dict[str, Any]:
    """Retain raw completeness signals lost during feature normalization.

    This does not change the existing provider request or normalized results.
    The bounded analysis consumer can distinguish true empty coverage from a
    malformed or transfer-limited source response.
    """
    valid = (
        isinstance(collection, dict)
        and collection.get("type") == "FeatureCollection"
        and isinstance(collection.get("features"), list)
    )
    if not valid:
        return {
            "layer_id": layer_id,
            "valid": False,
            "raw_feature_count": None,
            "invalid_feature_count": None,
            "exceeded_transfer_limit": None,
        }
    raw_features = collection["features"]
    invalid_count = sum(
        not isinstance(feature, dict)
        or feature.get("type") != "Feature"
        or not isinstance(feature.get("geometry"), dict)
        or not isinstance(feature.get("properties"), dict)
        for feature in raw_features
    )
    transfer = collection.get("exceededTransferLimit")
    return {
        "layer_id": layer_id,
        "valid": isinstance(transfer, bool) or transfer is None,
        "raw_feature_count": len(raw_features),
        "invalid_feature_count": invalid_count,
        "exceeded_transfer_limit": transfer if isinstance(transfer, bool) else None,
    }


def _offline_intersection_cache_key(
    *,
    parsed_geometry: dict[str, Any],
    layers: list[RegionLayer],
    request_state: dict[str, Any] | None = None,
) -> str:
    layer_fingerprints: list[dict[str, Any]] = []
    for layer in layers:
        database = _effective_local_database(layer)
        try:
            stat = database.stat()
            database_identity: dict[str, Any] = {
                "path": str(database.resolve()),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        except OSError:
            database_identity = {"path": str(database)}
        layer_fingerprints.append({"id": layer.id, "database": database_identity})
    payload = {
        "geometry": parsed_geometry,
        "layers": layer_fingerprints,
        "schema_version": GEO_SERVICE_SCHEMA_VERSION,
        "request_state": request_state,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _offline_intersection_cache_get(key: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _OFFLINE_INTERSECTION_CACHE_LOCK:
        cached = _OFFLINE_INTERSECTION_CACHE.get(key)
        if cached is None:
            return None
        created_at, result = cached
        if now - created_at > OFFLINE_INTERSECTION_CACHE_TTL_SECONDS:
            _OFFLINE_INTERSECTION_CACHE.pop(key, None)
            return None
        _OFFLINE_INTERSECTION_CACHE.move_to_end(key)
        return deepcopy(result)


def _offline_intersection_cache_put(key: str, result: dict[str, Any]) -> None:
    with _OFFLINE_INTERSECTION_CACHE_LOCK:
        _OFFLINE_INTERSECTION_CACHE[key] = (time.monotonic(), deepcopy(result))
        _OFFLINE_INTERSECTION_CACHE.move_to_end(key)
        while len(_OFFLINE_INTERSECTION_CACHE) > OFFLINE_INTERSECTION_CACHE_MAX_ENTRIES:
            _OFFLINE_INTERSECTION_CACHE.popitem(last=False)


def _clear_offline_intersection_cache() -> None:
    with _OFFLINE_INTERSECTION_CACHE_LOCK:
        _OFFLINE_INTERSECTION_CACHE.clear()


def attach_region_intersections_to_upload(
    parsed_upload: dict[str, Any],
    *,
    layer_ids: list[str] | None = None,
    network_mode: str = "online",
    country_scope: str | None = None,
) -> dict[str, Any]:
    """Attach official regional polygon intersections to a parsed upload payload."""

    intersections = intersect_region_layers(
        geometry=parsed_upload["geometry"],
        layer_ids=layer_ids,
        network_mode=network_mode,
        country_scope=country_scope,
    )
    return {
        **parsed_upload,
        "regional_intersections": intersections["intersections"],
        "regional_feature_collection": intersections["feature_collection"],
        "geo_errors": intersections["errors"],
        "official_layer_status": official_layer_status(intersections),
        "regional_source_mode": intersections["source_mode"],
        "geo_network_policy": intersections["network_policy"],
        "geo_country_scope": intersections["country_scope"],
        "query_attempted_layer_ids": intersections["query_attempted_layer_ids"],
        "source_integrity": intersections["source_integrity"],
    }


def _selected_layers(layer_ids: list[str] | None) -> list[RegionLayer]:
    if not layer_ids:
        return [
            layer
            for layer in REGION_LAYERS.values()
            if layer.query_backend != "local_sqlite" or _local_layer_installed(layer)
        ]
    selected: list[RegionLayer] = []
    for layer_id in layer_ids:
        if layer_id not in REGION_LAYERS:
            raise ValueError(f"unknown geospatial layer: {layer_id}")
        selected.append(REGION_LAYERS[layer_id])
    return selected


def _validate_network_mode(network_mode: str) -> None:
    if network_mode not in {"online", "offline"}:
        raise ValueError("network_mode must be 'online' or 'offline'")


def _layers_for_network_mode(
    layers: list[RegionLayer],
    *,
    network_mode: str,
) -> tuple[list[RegionLayer], list[RegionLayer]]:
    _validate_network_mode(network_mode)
    if network_mode == "online":
        return layers, []
    return (
        [layer for layer in layers if layer.query_backend == "local_sqlite"],
        [layer for layer in layers if layer.query_backend != "local_sqlite"],
    )


def _layers_for_request(
    layers: list[RegionLayer],
    *,
    network_mode: str,
    country_scope: str | None,
) -> tuple[list[RegionLayer], list[dict[str, Any]], dict[str, Any]]:
    """Select by asserted jurisdiction, policy and verified source readiness.

    ``None`` is an explicit GIS request without automatic jurisdiction scope.
    Saved-field callers pass a recognized country or ``unknown``. Coordinates
    never manufacture a country and skipped sources never imply zero coverage.
    """
    _validate_network_mode(network_mode)
    if country_scope is not None and not isinstance(country_scope, str):
        raise ValueError("country_scope must be a country string or null")
    country = {"canada": "CA", "ca": "CA", "united states": "US", "us": "US", "usa": "US"}.get(
        country_scope.strip().lower() if country_scope is not None else ""
    )
    selected: list[RegionLayer] = []
    skipped: list[dict[str, Any]] = []
    readiness: dict[str, Any] = {}
    for layer in layers:
        status = reason = None
        if country_scope is not None and country is None:
            status, reason = "jurisdiction_unknown", "field_country_unknown_or_unsupported"
        elif country_scope is not None and layer.country_code is None:
            status, reason = "source_jurisdiction_unknown", "source_country_not_declared"
        elif country_scope is not None and layer.country_code != country:
            status, reason = "inapplicable_country", "source_country_differs_from_field"
        elif network_mode == "offline" and layer.query_backend != "local_sqlite":
            status, reason = "blocked_offline", "offline_network_policy"
        elif layer.query_backend == "local_sqlite":
            receipt = _local_layer_readiness(layer)
            readiness[layer.id] = receipt
            if receipt["status"] != "verified":
                status = "not_installed" if receipt["status"] == "missing" else "integrity_failed"
                reason = "local_layer_not_installed" if status == "not_installed" else "local_source_identity_failed"
        if status is None:
            selected.append(layer)
        else:
            skipped.append({**_layer_payload([layer])[0], "status": status, "reason": reason})
    return selected, skipped, readiness


def _skipped_layer_payload(layers: list[RegionLayer]) -> list[dict[str, Any]]:
    return [
        {
            **payload,
            "status": "blocked_offline",
            "reason": "offline_network_policy",
        }
        for payload in _layer_payload(layers)
    ]


def _network_policy_payload(
    *,
    network_mode: str,
    skipped_layers: list[RegionLayer],
) -> dict[str, Any]:
    return {
        "mode": network_mode,
        "external_calls_allowed": network_mode == "online",
        "external_requests_attempted": 0 if network_mode == "offline" else None,
        "remote_layers_skipped": len(skipped_layers),
        "boundary": (
            "Offline mode skips remote geospatial adapters before any request is made."
            if network_mode == "offline"
            else "Online mode may query configured official geospatial services."
        ),
    }


def _layer_payload(layers: list[RegionLayer]) -> list[dict[str, Any]]:
    return [
        {
            "id": layer.id,
            "label": layer.label,
            "system": layer.system,
            "source_url": layer.source_url,
            "color": layer.color,
            "source_mode": layer.query_backend,
            "country_code": layer.country_code,
            "boundary": layer.boundary,
        }
        for layer in layers
    ]


def _query_layer(layer: RegionLayer, *, geometry: str, geometry_type: str) -> dict[str, Any]:
    if layer.query_backend == "local_sqlite":
        return _query_local_sqlite_layer(layer, geometry=geometry, geometry_type=geometry_type)
    params = {
        "where": "1=1",
        "geometry": geometry,
        "geometryType": geometry_type,
        "inSR": "4326",
        "spatialRel": "esriSpatialRelIntersects",
        "outFields": "*",
        "returnGeometry": "true",
        "outSR": "4326",
        "maxAllowableOffset": "0.001",
        "geometryPrecision": "5",
        "resultRecordCount": str(MAX_FEATURES_PER_LAYER),
        "f": "geojson",
    }
    url = f"{layer.service_url}/query?{urlencode(params)}"
    return _fetch_json_cached(url)


def _source_mode(layers: list[RegionLayer]) -> str:
    modes = {layer.query_backend for layer in layers}
    if not modes:
        return "no_geospatial_layers_available_in_current_mode"
    if modes == {"arcgis_feature_service"}:
        return "official_arcgis_feature_services"
    if modes == {"local_sqlite"}:
        return "bundled_official_geospatial_layers"
    return "hybrid_official_remote_and_bundled_layers"


def verified_local_candidates(layer: RegionLayer, bounds: tuple[float, float, float, float]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read all bounded candidates for an offline containment decision."""
    readiness = _local_layer_readiness(layer)
    if readiness.get("status") != "verified":
        return readiness, []
    result = _query_local_sqlite_layer(layer, geometry=_arcgis_envelope(*_expanded_bbox(bounds)), geometry_type="esriGeometryEnvelope")
    _assert_stable_local_source(layer, readiness)
    if result["exceededTransferLimit"]:
        return {**readiness, "status": "coverage_limited"}, []
    return readiness, result["features"]


@contextmanager
def _local_candidate_rows(
    layer: RegionLayer, envelopes: Iterable[tuple[float, float, float, float]], *, limit: int | None,
) -> Iterator[tuple[Iterator[sqlite3.Row], bool, dict[str, Any]]]:
    database = _effective_local_database(layer)
    connection = sqlite3.connect(database.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        metadata = {
            str(row["key"]): json.loads(str(row["value_json"]))
            for row in connection.execute("SELECT key, value_json FROM metadata").fetchall()
        }
        feature_columns = {
            str(row["name"]) for row in connection.execute("PRAGMA table_info(features)").fetchall()
        }
        if {"properties_zlib", "geometry_zlib"} <= feature_columns:
            payload_columns = "f.properties_zlib, f.geometry_zlib"
            compressed_payloads = True
        elif {"properties_json", "geometry_json"} <= feature_columns:
            payload_columns = "f.properties_json, f.geometry_json"
            compressed_payloads = False
        else:
            raise ValueError("bundled layer has no supported feature payload encoding")
        # Coverage streams the RTree result. Viewports retain their bounded ordering.
        limit_clause = "ORDER BY f.fid LIMIT ?" if limit is not None else ""
        sql = f"""
            SELECT f.fid, f.code, f.name, {payload_columns}
            FROM feature_bounds AS bounds
            JOIN features AS f ON f.fid = bounds.fid
            WHERE bounds.max_lon >= ? AND bounds.min_lon <= ?
              AND bounds.max_lat >= ? AND bounds.min_lat <= ?
            {limit_clause}
            """

        def rows() -> Iterator[sqlite3.Row]:
            for west, south, east, north in envelopes:
                parameters = (west, east, south, north)
                yield from connection.execute(sql, (*parameters, limit) if limit is not None else parameters)

        yield rows(), compressed_payloads, metadata
    finally:
        connection.close()


def _local_feature(row: sqlite3.Row, compressed: bool, metadata: dict[str, Any]) -> dict[str, Any]:
    if compressed:
        geometry = json.loads(zlib.decompress(bytes(row["geometry_zlib"])))
        properties = json.loads(zlib.decompress(bytes(row["properties_zlib"])))
    else:
        geometry = json.loads(str(row["geometry_json"]))
        properties = json.loads(str(row["properties_json"]))
    if not isinstance(properties, dict):
        raise ValueError("local feature properties must be an object")
    properties.setdefault("source_scale_range", metadata.get("source_scale_range"))
    properties.setdefault("source_scale_note", metadata.get("source_scale_note"))
    properties.setdefault("source_attribution", metadata.get("attribution"))
    properties.update({"code": str(row["code"]), "name": str(row["name"])})
    return {"type": "Feature", "id": int(row["fid"]), "geometry": geometry, "properties": properties}


@contextmanager
def local_coverage_features(
    layer: RegionLayer, envelopes: tuple[tuple[float, float, float, float], ...], *, readiness: dict[str, Any],
) -> Iterator[Iterator[dict[str, Any] | None]]:
    """Stream every indexed candidate from a verified pack, including malformed rows."""
    _assert_stable_local_source(layer, readiness)
    with _local_candidate_rows(layer, envelopes, limit=None) as (rows, compressed, metadata):
        def records() -> Iterator[dict[str, Any] | None]:
            seen = set() if len(envelopes) > 1 else None
            for row in rows:
                if seen is not None:
                    if row["fid"] in seen:
                        continue
                    seen.add(row["fid"])
                try:
                    feature = _local_feature(row, compressed, metadata)
                except (ValueError, TypeError, RecursionError, zlib.error):
                    yield None
                    continue
                normalized = _normalize_feature_collection({"features": [feature]}, layer)
                yield normalized[0] if normalized else None

        yield records()
    _assert_stable_local_source(layer, readiness)


def _query_local_sqlite_layer(layer: RegionLayer, *, geometry: str, geometry_type: str) -> dict[str, Any]:
    from shapely.geometry import shape

    readiness = _local_layer_readiness(layer)
    if readiness["status"] != "verified":
        raise ValueError(f"bundled layer source is {readiness['status']}: {', '.join(readiness['errors'])}")
    query_geometry, bbox = _local_query_geometry(geometry=geometry, geometry_type=geometry_type)
    query_shape = shape(query_geometry) if query_geometry is not None else None
    with _local_candidate_rows(layer, (bbox,), limit=MAX_FEATURES_PER_LAYER * 8) as (cursor, compressed, metadata):
        rows = list(cursor)
    _assert_stable_local_source(layer, readiness)
    features: list[dict[str, Any]] = []
    for row in rows:
        feature = _local_feature(row, compressed, metadata)
        if query_shape is not None and not query_shape.intersects(geometry_shape(feature["geometry"], max_vertices=None)):
            continue
        features.append(feature)
        if len(features) >= MAX_FEATURES_PER_LAYER:
            break
    return {
        "type": "FeatureCollection", "features": features,
        "exceededTransferLimit": len(rows) >= MAX_FEATURES_PER_LAYER * 8 or len(features) >= MAX_FEATURES_PER_LAYER,
    }


def _local_query_geometry(*, geometry: str, geometry_type: str) -> tuple[dict[str, Any] | None, tuple[float, float, float, float]]:
    if geometry_type == "esriGeometryEnvelope":
        values = tuple(float(value) for value in geometry.split(","))
        if len(values) != 4:
            raise ValueError("local layer envelope must contain four coordinates")
        return None, _validate_bbox(values, limit_span=False)
    payload = json.loads(geometry)
    if geometry_type == "esriGeometryPoint":
        parsed = _validate_geojson_geometry({"type": "Point", "coordinates": [payload["x"], payload["y"]]})
    elif geometry_type == "esriGeometryPolygon":
        parsed = _validate_geojson_geometry({"type": "Polygon", "coordinates": payload["rings"]})
    else:
        raise ValueError(f"unsupported local layer geometry type: {geometry_type}")
    return parsed, _geometry_bbox(parsed)


def _fetch_json_cached(url: str) -> dict[str, Any]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CACHE_DIR / f"{hashlib.sha256(url.encode('utf-8')).hexdigest()}.json"
    if cache_path.exists() and time.time() - cache_path.stat().st_mtime < 86_400:
        return json.loads(cache_path.read_text(encoding="utf-8"))
    request = Request(url, headers={"User-Agent": "OpenAgronomyAgent/0.1 geospatial-proxy"})
    with urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        payload = response.read().decode("utf-8")
    loaded = json.loads(payload)
    if isinstance(loaded, dict) and loaded.get("error"):
        raise ValueError(str(loaded["error"]))
    cache_path.write_text(json.dumps(loaded), encoding="utf-8")
    return loaded


def _normalize_feature_collection(collection: dict[str, Any], layer: RegionLayer) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, feature in enumerate(collection.get("features") or []):
        if not isinstance(feature, dict) or not feature.get("geometry"):
            continue
        properties = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        raw_code = _first_property(properties, layer.code_fields) or str(feature.get("id") or index)
        name = _first_property(properties, layer.name_fields) or layer.label
        code = _normalize_code(layer, raw_code)
        feature_color = str(properties.get("style_color") or layer.color)
        normalized.append(
            {
                "type": "Feature",
                "id": f"{layer.id}:{code}:{feature.get('id', index)}",
                "geometry": feature["geometry"],
                "properties": {
                    **properties,
                    "layer_id": layer.id,
                    "layer_label": layer.label,
                    "system": layer.system,
                    "code": code,
                    "name": name,
                    "label": name,
                    "source_url": layer.source_url,
                    "stroke": feature_color,
                    "fill": feature_color,
                },
            }
        )
    return normalized


def _intersection_record(
    *, feature: dict[str, Any], layer: RegionLayer, field: BaseGeometry, region: BaseGeometry, field_area_m2: float,
) -> dict[str, Any]:
    properties = feature["properties"]
    coverage = _coverage_estimate(field, region, field_area_m2)
    coverage_support_type = "point_membership" if field.geom_type == "Point" else "polygon_area"
    record = {
        "layer_id": layer.id,
        "layer_label": layer.label,
        "system": layer.system,
        "code": properties["code"],
        "name": properties["name"],
        "label": properties["label"],
        "source_url": layer.source_url,
        "confidence": 0.94 if coverage >= 0.5 else 0.82,
        "coverage_estimate": coverage,
        "coverage_support_type": coverage_support_type,
        "coverage_method": "WGS84 geodesic intersection area / complete input area; point uses polygon covers",
        "confidence_kind": "heuristic_not_calibrated",
        "match_reason": (
            layer.local_match_reason
            if layer.query_backend == "local_sqlite"
            else "Official ArcGIS FeatureServer spatial intersection"
        ),
        "source": (
            "bundled_official_geospatial_layer"
            if layer.query_backend == "local_sqlite"
            else "official_arcgis_feature_service"
        ),
        "boundary": layer.boundary,
    }
    for key in (
        "province_uid",
        "province_name",
        "province_abbreviation",
        "census_agricultural_region_code",
        "census_agricultural_region",
        "ecoregion_id",
        "ecoregion",
        "ecozone_id",
        "ecoprovince_id",
        "dissemination_geography_id",
        "source_scale",
        "source_scale_label",
        "source_scale_range",
        "source_scale_note",
        "map_unit",
        "map_name",
        "map_key",
        "hectares",
        "dominant_components",
        "mapping_basis",
        "drainage_class",
        "capability_class",
        "erosion_risk",
        "soil_landscape_id",
        "slope_class",
        "surface_texture_group",
        "salinity_class",
        "salinity_class_source_value",
        "management_limitations",
        "soil_summary",
    ):
        if properties.get(key) not in (None, "", []):
            record[key] = properties[key]
    return record


def _first_property(properties: dict[str, Any], fields: tuple[str, ...]) -> str | None:
    for field in fields:
        value = properties.get(field)
        if value not in (None, ""):
            return str(value)
    return None


def _normalize_code(layer: RegionLayer, raw_code: str) -> str:
    code = raw_code.strip()
    if layer.id == "nrcs_mlra" and not code.startswith("MLRA_"):
        return f"MLRA_{code}"
    return code


def _validate_bbox(
    bbox: tuple[float, float, float, float], *, limit_span: bool = True,
) -> tuple[float, float, float, float]:
    west, south, east, north = bbox
    values = [west, south, east, north]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("bbox must contain finite numbers")
    if west >= east or south >= north:
        raise ValueError("bbox must be west,south,east,north")
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
        raise ValueError("bbox coordinates are outside WGS84 bounds")
    if limit_span and max(east - west, north - south) > MAX_BBOX_SPAN_DEGREES:
        raise ValueError(f"bbox span must be {MAX_BBOX_SPAN_DEGREES} degrees or less")
    return west, south, east, north


def _expanded_bbox(bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    west, south, east, north = bbox
    pad = max(0.01, min(0.1, max(east - west, north - south) * 0.2))
    return _validate_bbox((west - pad, south - pad, east + pad, north + pad))


def _arcgis_envelope(west: float, south: float, east: float, north: float) -> str:
    return f"{west},{south},{east},{north}"


def _arcgis_geometry(geometry: dict[str, Any]) -> str:
    if geometry["type"] == "Point":
        lon, lat = geometry["coordinates"][:2]
        return json.dumps({"x": lon, "y": lat, "spatialReference": {"wkid": 4326}}, separators=(",", ":"))
    if geometry["type"] in {"Polygon", "MultiPolygon"}:
        from shapely.geometry import shape, mapping
        from shapely.geometry.polygon import orient
        parsed = shape(canonical_geometry(geometry))
        polygons = [parsed] if parsed.geom_type == "Polygon" else parsed.geoms
        rings = [ring for polygon in polygons for ring in mapping(orient(polygon, sign=-1.0))["coordinates"]]
        return json.dumps({"rings": rings, "spatialReference": {"wkid": 4326}}, separators=(",", ":"))
    raise ValueError(f"unsupported geometry type: {geometry['type']}")


def _arcgis_geometry_type(geometry: dict[str, Any]) -> str:
    return "esriGeometryPoint" if geometry["type"] == "Point" else "esriGeometryPolygon"


def _validate_geojson_geometry(geometry: dict[str, Any]) -> dict[str, Any]:
    return canonical_geometry(geometry)


def validate_geojson_geometry(geometry: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize user-supplied WGS84 field geometry."""

    return _validate_geojson_geometry(geometry)


def geometry_bbox(
    geometry: dict[str, Any],
) -> tuple[float, float, float, float]:
    """Return the WGS84 bounding box for validated point or polygon geometry."""

    return _geometry_bbox(_validate_geojson_geometry(geometry))


def geometries_intersect(
    left: dict[str, Any],
    right: dict[str, Any],
) -> bool:
    """Return whether two validated WGS84 point/polygon geometries intersect."""

    return bool(geometry_shape(left).intersects(geometry_shape(right)))


def _geometry_bbox(geometry: dict[str, Any]) -> tuple[float, float, float, float]:
    positions = list(_iter_positions(geometry))
    west = min(position[0] for position in positions)
    south = min(position[1] for position in positions)
    east = max(position[0] for position in positions)
    north = max(position[1] for position in positions)
    if west == east:
        west -= 0.01
        east += 0.01
    if south == north:
        south -= 0.01
        north += 0.01
    return west, south, east, north


def _iter_positions(geometry: dict[str, Any]) -> Any:
    if geometry["type"] == "Point":
        yield geometry["coordinates"]
    elif geometry["type"] == "Polygon":
        for ring in geometry["coordinates"]:
            yield from ring
    elif geometry["type"] == "MultiPolygon":
        for polygon in geometry["coordinates"]:
            for ring in polygon:
                yield from ring


def _coverage_estimate(field: BaseGeometry, region: BaseGeometry, field_area_m2: float) -> float:
    if field.geom_type == "Point":
        return 1.0 if region.covers(field) else 0.0
    covered = geodesic_metrics(field.intersection(region))["area_m2"]
    return round(min(1.0, max(0.0, covered / field_area_m2)), 6)


def _upload_feature(
    geometry: dict[str, Any],
    properties: dict[str, Any],
    *,
    index: int,
    source_format: str,
) -> dict[str, Any]:
    normalized = canonical_geometry(geometry)
    return {
        "type": "Feature",
        "id": f"{source_format}:{index}",
        "geometry": normalized,
        "properties": {
            **_json_safe_properties(properties),
            "upload_source_format": source_format,
            "upload_feature_index": index,
        },
    }


def _primary_upload_feature(features: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    best_feature: dict[str, Any] | None = None
    best_geometry: dict[str, Any] | None = None
    best_area = -1.0
    for feature in features:
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            continue
        for candidate in _polygon_upload_candidates(geometry):
            area = _geometry_area_acres(candidate)
            if area > best_area:
                best_feature = feature
                best_geometry = candidate
                best_area = area
    if best_feature and best_geometry:
        return best_feature, best_geometry
    for feature in features:
        geometry = feature.get("geometry")
        if isinstance(geometry, dict) and geometry.get("type") == "Point":
            return feature, geometry
    raise ValueError("boundary upload did not contain a usable field polygon or point")


def _polygon_upload_candidates(geometry: dict[str, Any]) -> list[dict[str, Any]]:
    return [geometry] if geometry.get("type") in {"Polygon", "MultiPolygon"} else []


def _upload_feature_summaries(features: list[dict[str, Any]], *, selected_feature_id: str) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for index, feature in enumerate(features):
        geometry = feature.get("geometry")
        if not isinstance(geometry, dict):
            continue
        feature_id = str(feature.get("id") or f"upload:{index}")
        bbox = _geometry_bbox(geometry)
        acres = _geometry_area_acres(geometry)
        properties = feature.get("properties") if isinstance(feature.get("properties"), dict) else {}
        summaries.append(
            {
                "id": feature_id,
                "label": _upload_feature_label(properties, index=index),
                "geometry_type": str(geometry.get("type") or "Geometry"),
                "bbox": [round(value, 7) for value in bbox],
                "acres": round(acres, 2) if acres else 0,
                "selected": feature_id == selected_feature_id,
                "properties": properties,
            }
        )
    return summaries


def _upload_feature_label(properties: dict[str, Any], *, index: int) -> str:
    label = _first_property(properties, UPLOAD_LABEL_FIELDS)
    return label or f"Uploaded feature {index + 1}"


def _upload_warnings(
    *,
    parsed_feature_count: int,
    primary_geometry: dict[str, Any],
) -> list[str]:
    warnings = ["Coordinates are validated as WGS84 longitude/latitude (EPSG:4326); "
                "the coordinate_reference receipt records original CRS and any reprojection."]
    if parsed_feature_count > 1:
        warnings.append(
            f"{parsed_feature_count} upload features were detected; the largest polygon or first point was selected by default."
        )
    if primary_geometry["type"] == "Point":
        warnings.append("A point can seed regional priors, but field-specific acreage and edge effects need a drawn or uploaded polygon.")
    return warnings


def official_layer_status(intersections: dict[str, Any]) -> list[dict[str, Any]]:
    errors_by_layer = {str(error.get("layer_id")): str(error.get("message")) for error in intersections.get("errors", [])}
    error_statuses = {str(error.get("layer_id")): error.get("status") for error in intersections.get("errors", [])}
    counts: dict[str, int] = {}
    for item in intersections.get("intersections", []):
        layer_id = str(item.get("layer_id") or "")
        counts[layer_id] = counts.get(layer_id, 0) + 1
    status: list[dict[str, Any]] = []
    collection_by_layer = {
        str(item.get("layer_id")): item
        for item in intersections.get("source_collection_status", []) if isinstance(item, dict)
    }
    for layer in intersections.get("layers", []):
        layer_id = str(layer.get("id") or "")
        matched_count = counts.get(layer_id, 0)
        error_message = errors_by_layer.get(layer_id)
        collection = collection_by_layer.get(layer_id)
        incomplete = collection is not None and (
            collection.get("valid") is not True
            or collection.get("invalid_feature_count", 0) != 0
            or collection.get("exceeded_transfer_limit") is True
        )
        source_status = ("integrity_failed" if error_statuses.get(layer_id) == "integrity_failed"
            else "error" if error_message else "partial" if incomplete else "matched" if matched_count else "no_match")
        status.append(
            {
                "layer_id": layer_id,
                "label": layer.get("label") or layer_id,
                "system": layer.get("system") or layer_id,
                "source_url": layer.get("source_url"),
                "status": source_status,
                "match_count": None if error_message or incomplete else matched_count,
                "observed_match_count": matched_count,
                "message": error_message or ("source response is incomplete; total matching coverage is unknown" if incomplete
                    else "matched official polygon" if matched_count else "no polygon intersected the field geometry"),
            }
        )
    for layer in intersections.get("skipped_layers", []):
        layer_id = str(layer.get("id") or "")
        status.append(
            {
                "layer_id": layer_id,
                "label": layer.get("label") or layer_id,
                "system": layer.get("system") or layer_id,
                "source_url": layer.get("source_url"),
                "status": layer.get("status") or "blocked_offline",
                "match_count": None,
                "observed_match_count": None,
                "message": {
                    "blocked_offline": "remote layer skipped before request because runtime network mode is offline",
                    "inapplicable_country": "source country differs from the saved field country; source was not queried",
                    "jurisdiction_unknown": "field country is unknown or unsupported; source was not queried",
                    "source_jurisdiction_unknown": "source country is not declared; source was not queried",
                    "not_installed": "source database is not installed; matching coverage is unknown",
                    "integrity_failed": "source identity verification failed; matching coverage is unknown",
                }.get(str(layer.get("status")), "source was skipped; matching coverage is unknown"),
            }
        )
    return status


def _geometry_area_acres(geometry: dict[str, Any]) -> float:
    return geodesic_metrics(geometry)["area_m2"] / 4046.8564224


def _upload_status_message(filename: str, source_format: str, feature_count: int, geometry: dict[str, Any], acres: float) -> str:
    if geometry["type"] == "Point":
        return f"{filename} loaded as a point boundary source ({source_format}, {feature_count} feature{'s' if feature_count != 1 else ''})."
    return (
        f"{filename} loaded ({source_format}, {feature_count} feature{'s' if feature_count != 1 else ''}); "
        f"using primary field polygon at approximately {round(acres):,} acres."
    )


def _json_safe_properties(properties: dict[str, Any]) -> dict[str, Any]:
    return bounded_json_properties(properties)


def _json_safe_value(value: Any) -> Any:
    return bounded_json_value(value)

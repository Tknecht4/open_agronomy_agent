"""Mapped context projection cannot invent coverage or silently mutate stored snapshots."""
from copy import deepcopy
import json

from fastapi.testclient import TestClient
import pytest

import agronomy_agent.server.app as app_module
from agronomy_agent.server.app import _geo_priors_for_location, _present_geo_label, _present_geo_priors
from agronomy_agent.server.settings import build_settings

OWNER = {"X-Agronomy-User-Email": "checkpoint-owner@example.test"}


@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    root = tmp_path_factory.mktemp("checkpoint-truthfulness")
    settings = build_settings(db_path=root / "synthetic.sqlite3", artifact_root=root / "artifacts", network_mode="offline")
    app = app_module.create_app(settings)
    client = TestClient(app)
    created = client.post(
        "/api/fields",
        headers=OWNER,
        json={"name": "Synthetic legacy snapshot", "field": {}, "geometry": {"kind": "none"}},
    )
    assert created.status_code == 201, created.text
    store = app.state.trace_store
    user = store.get_phase4_user_by_email(OWNER["X-Agronomy-User-Email"])
    yield client, store, user, created.json()["field"]["id"]
    client.close()
    store._conn.close()


@pytest.mark.parametrize("text", ["crop on sandy field", "symptoms on wheat", "Ontario", "Iowa", "Manitoba"])
def test_declared_location_text_does_not_fabricate_mapped_candidates(text):
    priors = _geo_priors_for_location(text)
    assert priors["location_text"] == text
    assert priors["candidate_regions"] == []
    assert priors["evidence"] == []
    assert priors["uncertainty"] == "unknown"
    assert "confidence" not in json.dumps(priors)


def verified_intersection():
    # The legitimate code deliberately contains STUB; only known legacy IDs may be removed.
    return {
        "layer_id": "reviewed_survey",
        "name": "Synthetic source polygon",
        "system": "Verified survey",
        "code": "SURVEY_STUB_VALID",
        "source": "synthetic-hash-bound-map",
        "source_sha256": "1" * 64,
        "confidence": 0.91,
        "coverage_estimate": 0.75,
        "match_reason": "polygon intersection",
    }


def old_geo_snapshot():
    official = verified_intersection()
    return {
        "location_text": "Declared region retained",
        "uncertainty": "medium",
        "used_as_prior_only": True,
        "candidate_regions": [
            {"source": "local_rule_stub", "code": "MLRA_103", "confidence": 0.58},
            {"source": "old_unknown", "code": "GL_ON_STUB", "confidence": 0.6},
            official,
        ],
        "regional_intersections": [official],
        "evidence": ["string_match:great_lakes", "official_polygon_intersection"],
        "regional_feature_collection": {"type": "FeatureCollection", "features": []},
    }


def test_legacy_projection_is_nonmutating_idempotent_and_preserves_verified_coverage():
    stored = old_geo_snapshot()
    before = json.dumps(stored, sort_keys=True)
    result = _present_geo_priors(stored)
    assert result["candidate_regions"] == [verified_intersection()]
    assert result["regional_intersections"] == stored["regional_intersections"]
    assert result["location_text"] == stored["location_text"]
    assert result["evidence"] == ["official_polygon_intersection"]
    assert result["presentation"]["legacy_text_candidates_excluded"] is True
    assert _present_geo_priors(result) == result
    result["regional_intersections"][0]["coverage_estimate"] = 0
    assert json.dumps(stored, sort_keys=True) == before


def test_legacy_only_projection_remains_unknown_and_idempotent():
    snapshot = old_geo_snapshot()
    snapshot["candidate_regions"] = snapshot["candidate_regions"][:2]
    snapshot["regional_intersections"] = []
    result = _present_geo_priors(snapshot)
    assert result["candidate_regions"] == []
    assert result["uncertainty"] == "unknown"
    assert _present_geo_priors(result) == result


def test_saved_legacy_geo_response_excludes_stubs_without_rewriting_storage(runtime):
    client, store, user, field_id = runtime
    record = store.get_phase4_field_context(field_id)
    metadata = deepcopy(record["metadata"])
    metadata["open_agronomy_agent"]["geo_priors"] = old_geo_snapshot()
    store.update_phase4_field_context(field_context_id=field_id, actor_user_id=user["id"], payload={"metadata": metadata})
    raw = lambda: store._conn.execute("SELECT metadata FROM phase4_field_contexts WHERE id = ?", (field_id,)).fetchone()[0]
    before = raw()
    views = []
    for _ in range(2):
        response = client.get("/api/fields", headers=OWNER)
        assert response.status_code == 200, response.text
        field = next(row for row in response.json()["fields"] if row["id"] == field_id)
        views.append(field["geoPriors"])
        assert field["geoPriors"]["candidate_regions"] == [verified_intersection()]
        assert field["geoPriors"]["regional_intersections"] == [verified_intersection()]
        assert raw() == before
    assert views[0] == views[1]


def test_unregistered_official_layer_is_omitted_from_saved_context_projection():
    retired = {
        **verified_intersection(),
        "layer_id": "unregistered_official_layer",
        "source": "bundled_official_geospatial_layer",
    }
    priors = {
        "candidate_regions": [{**retired, "layer": retired["layer_id"]}],
        "regional_intersections": [retired],
        "official_layer_status": [retired],
        "geo_errors": [retired],
        "regional_feature_collection": {"type": "FeatureCollection", "features": [{"properties": retired}]},
        "evidence": ["official_polygon_intersection"],
        "uncertainty": "low",
    }
    before = deepcopy(priors)
    presented = _present_geo_priors(priors)
    for key in ("candidate_regions", "regional_intersections", "official_layer_status", "geo_errors", "evidence"):
        assert presented[key] == []
    assert presented["regional_feature_collection"]["features"] == []
    assert presented["uncertainty"] == "unknown"
    assert _present_geo_label(f"{retired['system']} {retired['code']}", priors) == ""
    assert _present_geo_label("Declared field region", priors) == "Declared field region"
    assert _present_geo_priors(presented) == presented
    assert priors == before


@pytest.mark.parametrize("mapped", [False, True])
def test_public_lookup_preserves_official_geometry_result_and_unknown_coverage(runtime, monkeypatch, mapped):
    client, _, _, _ = runtime
    layer_id = "canada_ecozones"
    intersections = [{**verified_intersection(), "layer_id": layer_id}] if mapped else []
    monkeypatch.setattr(
        app_module,
        "intersect_region_layers",
        lambda **kwargs: {
            "intersections": intersections,
            "feature_collection": {"type": "FeatureCollection", "features": []},
            "errors": [],
        },
    )
    statuses = [{"layer_id": layer_id, "status": "available" if mapped else "not_installed"}]
    monkeypatch.setattr(app_module, "official_layer_status", lambda result: statuses)
    response = client.post(
        "/api/geo/priors",
        json={"location_text": "crop on sandy field", "geometry": {"type": "Point", "coordinates": [-100, 50]}},
    )
    assert response.status_code == 200, response.text
    priors = response.json()
    assert priors["location_text"] == "crop on sandy field"
    assert priors["regional_intersections"] == intersections
    assert priors["official_layer_status"] == statuses
    if mapped:
        assert priors["candidate_regions"][0]["source"] == intersections[0]["source"]
        assert priors["candidate_regions"][0]["code"] == intersections[0]["code"]
        assert priors["candidate_regions"][0]["confidence"] == intersections[0]["confidence"]
    else:
        assert priors["candidate_regions"] == []
        assert priors["uncertainty"] == "unknown"

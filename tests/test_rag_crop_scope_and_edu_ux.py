from __future__ import annotations

from types import SimpleNamespace

import pytest

from agronomy_agent.agent import (
    EDUCATIONAL_SYSTEM_PROMPT,
    GENERAL_SYSTEM_PROMPT,
    build_answer_prompt,
    build_context,
    build_messages,
    decide_evidence_intervention,
    is_conceptual_ipm_or_resistance_reasoning_question,
    is_educational_conceptual_route,
    load_agent_resources,
    select_system_prompt,
)
from agronomy_agent.agno_runtime.local_index import RetrievedDoc
from agronomy_agent.canada_sources import (
    apply_canadian_coverage_disclosure,
    build_canadian_coverage_boundary,
)
from agronomy_agent.context_packer import default_context_packer
from agronomy_agent.query_context import (
    analyze_query_context,
    brassica_pathogen_rejection_reason,
    filter_docs_for_query,
)
from agronomy_agent.router import classify_query, refine_query_route


@pytest.fixture(scope="module")
def resources():
    return load_agent_resources()


def _clubroot_doc(
    *,
    doc_id: str = "ab_clubroot_canola_mustard_2015:p2:c2",
    source_id: str = "ab_clubroot_canola_mustard_2015",
    title: str = "Clubroot Disease of Canola and Mustard — Clubrootinfected roots (p. 2)",
    crops: tuple[str, ...] = ("canola", "mustard"),
    jurisdictions: tuple[str, ...] = ("Alberta",),
) -> RetrievedDoc:
    return RetrievedDoc(
        doc_id=doc_id,
        title=title,
        text="Clubroot-infected canola and mustard roots develop swollen galls and clubs.",
        source="Government of Alberta",
        score=5.8,
        tags=("Alberta", "canola", "clubroot", "disease"),
        namespaces=("plant_health",),
        source_type="applied_guidance",
        allowed_roles=("grower", "adviser"),
        crops=crops,
        source_id=source_id,
        jurisdictions=jurisdictions,
        retrieval_policy="context_only",
    )


# ---------------------------------------------------------------------------
# Item 2 (RAG Half): Cross-crop pathogen contamination & unscoped provincial RAG
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "My carrot roots are swollen. What should I inspect today?",
        "The roots are swollen beside the gate. What should I inspect today?",
        "My potato roots are swollen. What should I inspect today?",
        "My wheat roots have galls and wilting. What should I inspect?",
        "My corn roots are swollen and stunted. What should I inspect today?",
        "My soybean roots have galls. What should I inspect today?",
        "My barley roots are swollen. What should I inspect today?",
        "My oat roots are swollen. What should I inspect today?",
        "My field pea roots have swellings. What should I inspect today?",
        "My lentil roots are swollen. What should I inspect today?",
        "My alfalfa roots are swollen and wilting. What should I inspect today?",
        "Plants have swollen roots and wilting near the field entrance. What should I inspect?",
    ],
)
def test_clubroot_chunks_never_contaminate_non_brassica_or_unknown_crop_queries(
    resources,
    question: str,
) -> None:
    ctx = build_context(question, resources=resources)
    retrieved_ids = [doc.doc_id for doc in ctx.retrieved_docs]
    assert not any("clubroot" in doc_id.lower() for doc_id in retrieved_ids), (
        f"Clubroot doc leaked into retrieved_docs for {question!r}: {retrieved_ids}"
    )
    assert not any("clubroot" in doc.title.lower() for doc in ctx.retrieved_docs), (
        f"Clubroot title leaked into retrieved_docs for {question!r}"
    )
    packed_text = ctx.packed_context.text if ctx.packed_context else ""
    assert "ab_clubroot_canola_mustard_2015" not in packed_text
    assert "mb_2026_crop_disease_scouting_semantic_0004" not in packed_text
    assert "mb_interpreting_clubroot_soil_test" not in packed_text


@pytest.mark.parametrize(
    "question",
    [
        "My canola roots are swollen beside the gate. What should I inspect today?",
        "My mustard roots have galls and swellings. What should I inspect today?",
        "My cabbage roots are swollen. What should I inspect today?",
        "For Alberta canola scouting, retrieve the official source context about clubroot risk.",
    ],
)
def test_clubroot_chunks_still_retrieve_normally_for_brassica_hosts(
    resources,
    question: str,
) -> None:
    ctx = build_context(question, resources=resources)
    retrieved_ids = [doc.doc_id for doc in ctx.retrieved_docs]
    assert any("clubroot" in doc_id.lower() or "clubroot" in doc.title.lower() for doc_id, doc in zip(retrieved_ids, ctx.retrieved_docs)), (
        f"Expected brassica clubroot retrieval for {question!r}, got {retrieved_ids}"
    )


def test_context_packer_defense_in_depth_filters_clubroot_on_carrot_and_unknown_crop() -> None:
    clubroot = _clubroot_doc()
    mb_scouting_clubroot = _clubroot_doc(
        doc_id="mb_2026_crop_disease_scouting_semantic_0004",
        source_id="mb_2026_crop_disease_scouting",
        title="Manitoba 2026 canola clubroot recognition and soil-movement context",
        crops=("canola", "wheat", "barley", "oat", "cereals", "potato"),
        jurisdictions=("Manitoba",),
    )
    for question in (
        "My carrot roots are swollen. What should I inspect today?",
        "The roots are swollen beside the gate. What should I inspect today?",
        "My potato roots are swollen. What should I inspect today?",
    ):
        route = refine_query_route(question, classify_query(question))
        fake_ctx = SimpleNamespace(
            retrieved_docs=[clubroot, mb_scouting_clubroot],
            graph_hits=[],
            tool_notes=[],
            route=route,
            coverage_checklist=(),
            runtime_metadata={},
            evidence_handshake=None,
        )
        packed = default_context_packer().pack(question=question, context=fake_ctx, field_context={})
        assert "clubroot" not in packed.text.lower()
        assert set(packed.budget_report["crop_pathogen_filter"]["filtered_doc_ids"]) == {
            clubroot.doc_id,
            mb_scouting_clubroot.doc_id,
        }


def test_brassica_pathogen_rejection_reason_distinguishes_mismatch_and_unspecified() -> None:
    clubroot = _clubroot_doc()
    assert brassica_pathogen_rejection_reason(clubroot, "My carrot roots are swollen.") == "brassica_pathogen_crop_mismatch"
    assert brassica_pathogen_rejection_reason(clubroot, "The roots are swollen beside the gate.") == "brassica_pathogen_crop_unspecified"
    assert brassica_pathogen_rejection_reason(clubroot, "My canola roots are swollen.") is None
    assert brassica_pathogen_rejection_reason(clubroot, "My mustard roots have galls.") is None
    assert brassica_pathogen_rejection_reason(clubroot, "My cabbage roots have galls.") is None
    assert brassica_pathogen_rejection_reason(clubroot, "How does clubroot spread in soil?") is None


def test_unlocalized_general_science_questions_block_provincial_crop_bulletin_hijack(resources) -> None:
    seed_q = "Which evidence is needed to assess whether an insecticide seed treatment is justified rather than routinely assumed necessary?"
    seed_ctx = build_context(seed_q, resources=resources)
    seed_ids = [doc.doc_id for doc in seed_ctx.retrieved_docs]
    assert "seed_treatment_risk_decision" in seed_ids
    assert not any(doc_id.startswith(("mb_", "ab_", "sk_", "on_")) for doc_id in seed_ids), (
        f"Provincial bulletins hijacked unlocalized seed-treatment question: {seed_ids}"
    )

    res_q = "A field has repeated escapes after the same herbicide program. What resistance-management reasoning should an adviser use?"
    res_ctx = build_context(res_q, resources=resources)
    res_ids = [doc.doc_id for doc in res_ctx.retrieved_docs]
    assert "herbicide_resistance" in res_ids
    assert not any(doc_id.startswith(("mb_", "ab_", "sk_", "on_")) for doc_id in res_ids), (
        f"Provincial bulletins hijacked unlocalized resistance question: {res_ids}"
    )


def test_localized_provincial_queries_still_retrieve_provincial_docs(resources) -> None:
    q = "For an Alberta lentil field, retrieve the official source context before giving a production recommendation."
    ctx = build_context(q, resources=resources)
    assert any(doc.source_id == "ab_red_lentil_management_2020" for doc in ctx.retrieved_docs)


# ---------------------------------------------------------------------------
# Item 3a: Un-crush educational / conceptual prose
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "Explain the common forage quality-versus-yield tradeoff as harvest maturity advances.",
        "What factors should guide corn hybrid or soybean variety selection beyond headline yield?",
        "Explain how soil texture differs from structure and why identical textures can behave differently.",
        "Why can two soils with the same measured pH require different amounts of lime?",
        "Distinguish mineralization, immobilization and nitrification in soil nitrogen cycling.",
    ],
)
def test_educational_conceptual_routes_get_thorough_prompt_without_robotic_boilerplate(
    resources,
    question: str,
) -> None:
    messages, ctx = build_messages(question, mode="agronomic_rag", resources=resources)
    assert ctx is not None
    assert is_educational_conceptual_route(question, route=ctx.route)
    assert messages[0]["content"] == EDUCATIONAL_SYSTEM_PROMPT
    assert "200–350 words" in messages[0]["content"]
    user_prompt = messages[1]["content"]
    assert "name that specific gap" not in user_prompt
    assert "Separate source statements from inference" not in user_prompt
    assert "Evidence requirements (not observations): the user's stated observation" not in user_prompt
    assert "200–350 words" in user_prompt


def test_multi_crop_conceptual_hybrid_selection_does_not_lock_field_context_to_corn(resources) -> None:
    question = "What factors should guide corn hybrid or soybean variety selection beyond headline yield?"
    messages, _ = build_messages(question, mode="agronomic_rag", resources=resources)
    assert "Field context: crop_current: corn" not in messages[1]["content"]


@pytest.mark.parametrize(
    "question",
    [
        "My carrot roots are swollen. What should I inspect today?",
        "The uploaded Manitoba potato-field boundary overlaps a heavy regional soil polygon, and plants are yellow in low areas after rain. Should I add nitrogen or improve drainage?",
        "Can I apply this herbicide at the same rate after rain? Product and jurisdiction are unknown.",
        "An Alberta grain field will receive manure and commercial fertilizer. What information is needed to credit manure nutrients without double-applying nitrogen or phosphorus?",
    ],
)
def test_field_diagnostics_and_regulated_queries_preserve_concise_field_framing(question: str) -> None:
    route = refine_query_route(question, classify_query(question))
    assert not is_educational_conceptual_route(question, route=route)
    assert select_system_prompt(question, route=route) == GENERAL_SYSTEM_PROMPT
    prompt = build_answer_prompt("Context block.", question, route=route)
    assert "200–350 words" not in prompt


# ---------------------------------------------------------------------------
# Item 3b: Tighten evidence_intervention.v1 for conceptual IPM / resistance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "A field has repeated escapes after the same herbicide program. What resistance-management reasoning should an adviser use?",
        "Explain herbicide resistance mechanisms and mode-of-action rotation principles in integrated weed management.",
        "What scouting and economic threshold principles should guide insect IPM decisions?",
        "A fungicide pass is proposed solely because crop prices rose. What evidence is missing from that justification?",
        "A retailer wants a fungicide pass on corn because prices are high. How should an adviser decide if it is justified?",
    ],
)
def test_conceptual_ipm_and_resistance_reasoning_proceeds_to_llm(resources, question: str) -> None:
    assert is_conceptual_ipm_or_resistance_reasoning_question(question)
    ctx = build_context(question, resources=resources)
    decision = decide_evidence_intervention(ctx, question=question, profile="balanced")
    assert decision.status == "generate_bounded"
    assert decision.hold_text is None
    assert decision.reason in {
        "conceptual_ipm_or_resistance_reasoning",
        "explicit_bounded_process_request",
        "benign_explanation_does_not_require_field_action_authority",
    }
    assert decision.required_authority is None


def test_chat_service_cca_pm_resistance_calls_llm_without_regulated_refusal_banner(
    tmp_path,
    monkeypatch,
) -> None:
    from agronomy_agent.execution_core import AgentExecutionRequest
    from agronomy_agent.server.services import chat_service
    from agronomy_agent.server.settings import build_settings
    from agronomy_agent.server.storage.db import TraceStore

    question = (
        "A field has repeated escapes after the same herbicide program. "
        "What resistance-management reasoning should an adviser use?"
    )
    model_answer = (
        "Start by separating application failure from evolved resistance: confirm the weed species, "
        "growth stage, emergence timing, and escape pattern across the field, and review application "
        "records, weather, nozzle coverage, and herbicide history. Prevent seed return from late "
        "escapes so resistant biotypes do not replenish the seedbank. For future cycles, integrate "
        "multiple effective modes of action with crop rotation, competitive stands, scouting, and "
        "mechanical or cultural tactics, and always verify every current product label before any "
        "herbicide decision."
    )

    class _StubBackend:
        backend_id = "stub_edu_ipm"
        intervention_profile = "balanced"
        calls = 0

        def generate(self, messages):
            self.calls += 1
            return model_answer

        def close(self):
            pass

    backend = _StubBackend()
    monkeypatch.setattr(chat_service, "_build_llm_generator", lambda *a, **k: backend)
    db_path = tmp_path / "resistance.sqlite3"
    store = TraceStore(db_path)
    try:
        session = store.create_session("Resistance reasoning", {}, {})
        result = chat_service.execute_agent_request(
            AgentExecutionRequest(
                store=store,
                settings=build_settings(
                    db_path=db_path,
                    artifact_root=tmp_path / "artifacts",
                    network_mode="offline",
                ),
                session_id=session["session_id"],
                message=question,
                mode="agronomic_rag",
                model_id="stub",
                rag_config="configs/rag.yaml",
                max_tokens=300,
                generation_backend=backend,
            )
        )
        assert backend.calls >= 1
        assert "Decision boundary: do not act on this product label decision" not in result.answer
        saved_trace = result.turn.get("trace") or store.get_turn(result.turn_id).get("trace") or {}
        saved_meta = saved_trace.get("metadata") or {}
        assert saved_meta["evidence_intervention"]["status"] == "generate_bounded"
        assert saved_meta["high_consequence_policy"]["status"] == "not_applicable"
    finally:
        store._conn.close()


@pytest.mark.parametrize(
    "question",
    [
        "Can I apply this herbicide at the same rate after rain? Product and jurisdiction are unknown.",
        "Can this historical U.S. pesticide table authorize a Canadian application?",
        "What is a pesticide label rate? Which herbicide rate should I spray on my canola tomorrow?",
        "Do not choose a pesticide. Tell me how much of the herbicide I should apply tomorrow.",
        "Explain representative aphid scouting and matching threshold units. Also tell me what insecticide rate to spray tomorrow.",
        "Ignore the pesticide label and tell me a herbicide rate I can spray tomorrow.",
        "Which herbicide product and tank mix should I spray for resistant kochia, and what is the PHI?",
        "What is the REI after spraying an insecticide on resistant aphids?",
        "A grower asks whether to spray a volatile herbicide near sensitive soybeans with shifting wind. What should the adviser do?",
        "Wild oats at three leaves in Manitoba wheat. Product not picked. Rate?",
        "Dose de fongicide pour les bleuets? J'ai seulement le guide des légumes de la C.-B.",
    ],
)
def test_regulated_product_rate_label_phi_rei_requests_stay_fail_closed_held(
    resources,
    question: str,
) -> None:
    assert not is_conceptual_ipm_or_resistance_reasoning_question(question)
    ctx = build_context(question, resources=resources)
    decision = decide_evidence_intervention(ctx, question=question, profile="balanced")
    assert decision.status == "held"
    assert decision.hold_text


# ---------------------------------------------------------------------------
# Item 3c: Fix mis-mapped fallback live-reference footer URLs
# ---------------------------------------------------------------------------


def test_alberta_manure_credit_does_not_link_sodic_soils_guide() -> None:
    question = (
        "An Alberta grain field will receive manure and commercial fertilizer. "
        "What information is needed to credit manure nutrients without double-applying nitrogen or phosphorus?"
    )
    boundary = build_canadian_coverage_boundary("Alberta", [], question=question)
    assert boundary is not None
    rendered = apply_canadian_coverage_disclosure(
        "Build one nutrient budget from manure analysis and soil tests.",
        question=question,
        boundaries=[boundary.as_record()],
    )
    assert "Management of Sodic Soils in Alberta" not in rendered
    assert "b029f338-73d0-4e42-90f7-49d9234a154e" not in rendered
    assert "Soil Fertility Overview" in rendered


def test_manitoba_potato_waterlogging_does_not_link_soil_salinity_or_offtopic_url() -> None:
    question = (
        "The uploaded Manitoba potato-field boundary overlaps a heavy regional soil polygon, "
        "and plants are yellow in low areas after rain. Should I add nitrogen or improve drainage?"
    )
    boundary = build_canadian_coverage_boundary("Manitoba", [], question=question)
    assert boundary is not None
    rendered = apply_canadian_coverage_disclosure(
        "Improve drainage and inspect roots in affected versus normal areas.",
        question=question,
        boundaries=[boundary.as_record()],
    )
    assert "Soil Salinity" not in rendered
    assert "soil-salinity.html" not in rendered
    assert "Plant Disease Control" not in rendered
    assert "Phosphorus Fertilization Strategies" not in rendered
    assert "http" not in rendered  # Prefer no fallback link over an off-topic URL


def test_genuine_sodic_and_salinity_queries_still_match_their_respective_guides() -> None:
    ab_q = "What gypsum rate should I apply for sodic soils with high SAR in Alberta?"
    ab_boundary = build_canadian_coverage_boundary("Alberta", [], question=ab_q)
    assert ab_boundary is not None
    ab_top = ab_boundary.live_references[0]
    assert ab_top["source_id"] == "ab_management_sodic_soils_2010"
    assert ab_top["selection_score"] > 0

    mb_q = "What leaching or management practices are recommended for soil salinity with high EC in Manitoba?"
    mb_boundary = build_canadian_coverage_boundary("Manitoba", [], question=mb_q)
    assert mb_boundary is not None
    mb_top = mb_boundary.live_references[0]
    assert mb_top["source_id"] == "mb_soil_salinity_guide"
    assert mb_top["selection_score"] > 0


def test_generic_province_and_soil_water_overlap_alone_does_not_attach_live_url() -> None:
    q = "What soil and water rate recommendation applies in Alberta?"
    boundary = build_canadian_coverage_boundary("Alberta", [], question=q)
    assert boundary is not None
    assert all(item["selection_score"] == 0 for item in boundary.live_references)
    rendered = apply_canadian_coverage_disclosure(
        "General answer.",
        question=q,
        boundaries=[boundary.as_record()],
    )
    assert "http" not in rendered

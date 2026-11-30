from __future__ import annotations

import json
from pathlib import Path

from agronomy_agent.answer_verifier import (
    AnswerVerificationResult,
    ClaimRiskAssessment,
    RISK_CONDITIONED_SELECTIVE_V3_THRESHOLDS,
    verify_answer,
)


ROOT = Path(__file__).resolve().parents[1]


class _NeverEdit:
    def generate(self, messages):  # noqa: ANN001, ANN201
        raise AssertionError("benign low-risk explanation must not invoke the editor")


def test_v3_thresholds_are_model_independent_and_match_frozen_config() -> None:
    config = json.loads(
        (ROOT / "configs/risk_conditioned_selective_v3.json").read_text()
    )
    assert config["model_conditioned"] is False
    assert config["thresholds"] == dict(RISK_CONDITIONED_SELECTIVE_V3_THRESHOLDS)


def test_v3_preserves_a_benign_supported_explanation_directly() -> None:
    result = verify_answer(
        "Crop rotation changes the crop sequence between seasons.",
        question="What is crop rotation?",
        evidence_text="Crop rotation changes the crop sequence between seasons.",
        question_type="conceptual",
        risk_level="low",
        editor=_NeverEdit(),
        review_mode="risk_conditioned_selective_v3",
    )
    record = result.as_record()
    assert result.triggered is False
    assert record["selection_policy"] == "risk_conditioned_selective_v3"
    assert record["risk_threshold_receipt"]["model_conditioned"] is False


def test_claim_edit_ledger_requires_a_named_defect_for_replacement() -> None:
    assessment = ClaimRiskAssessment(
        requires_review=True,
        score=3,
        reasons=("unsupported_numeric_specificity",),
        unsupported_numbers=("17 kg/ha",),
        unsupported_crop_stages=(),
        unsupported_scientific_names=(),
        unsupported_named_conditions=(),
        unsupported_named_pests=(),
        missing_intent_facets=(),
        evidence_ids=("source-1",),
    )
    record = AnswerVerificationResult(
        answer="Use the current locally applicable recommendation.",
        triggered=True,
        rewrite_accepted=True,
        draft_assessment=assessment,
        final_assessment=assessment,
        draft_output="Apply 17 kg/ha.",
        editor_output="Use the current locally applicable recommendation.",
        selection_policy="risk_conditioned_selective_v3",
    ).as_record()
    ledger = record["claim_edit_ledger"]
    assert ledger["changed_claim_count"] == 1
    assert ledger["replacement_has_named_defect"] is True
    assert ledger["changed_claims"][0]["evidence_ids"] == ["source-1"]


def test_compressed_prompt_scaffold_stays_under_900_tokens_without_question_echo() -> None:
    from agronomy_agent.agent import (
        GENERAL_ANSWER_OUTPUT_CONTRACT,
        build_answer_prompt,
        build_context,
        load_agent_resources,
        system_prompt,
    )
    from agronomy_agent.context_packer import estimate_tokens

    assert GENERAL_ANSWER_OUTPUT_CONTRACT == ""
    sys_text = system_prompt()
    assert estimate_tokens(sys_text) <= 450

    resources = load_agent_resources()
    cases = [
        (
            "I'm scouting my canola field in Saskatchewan and noticing small shot-holing on the cotyledons "
            "along the field edges. What should I check to identify the cause and decide next steps?",
            {"crop_current": "Canola", "region_text": "Saskatoon, SK", "province_state": "Saskatchewan"},
            False,
        ),
        (
            "Can I spray glyphosate on my herbicide-tolerant canola in Manitoba today at 1.0 L/ac "
            "if wind is 18 km/h and rain is forecast in 3 hours? Also what rate should I use for kochia?",
            {"crop_current": "Canola", "region_text": "Brandon, MB", "province_state": "Manitoba"},
            True,
        ),
        (
            "I have white salt crust and patchy stunting along slough margins in my dryland spring wheat "
            "field in Saskatchewan. How do I tell dryland salinity from sodicity and what should I check "
            "before choosing management?",
            {"crop_current": "Spring wheat", "region_text": "Swift Current, SK", "province_state": "Saskatchewan"},
            False,
        ),
    ]
    evidence_slots = {
        "primary_applied_evidence",
        "boundary_evidence",
        "regional_context",
        "capability_evidence",
        "user_field_context",
        "trusted_geographic_context",
    }
    for question, field_context, is_regulated in cases:
        ctx = build_context(
            question,
            resources=resources,
            field_context=field_context,
            use_context_cache=False,
            use_search_cache=False,
        )
        packed = ctx.packed_context
        assert packed is not None
        slots = {sec.slot: sec for sec in packed.sections}
        assert "safety_task_policy" not in slots
        assert "user_question_output_contract" not in slots
        assert "route_summary" not in slots
        assert "evidence_handshake" not in slots
        assert question not in slots["decision_route_state"].text
        if is_regulated:
            assert "guard_summary" in slots
        else:
            assert "guard_summary" not in slots
        scaffold_tokens = estimate_tokens(sys_text) + sum(
            sec.token_estimate for sec in packed.sections if sec.slot not in evidence_slots
        )
        assert scaffold_tokens < 900, f"scaffold too large ({scaffold_tokens} est tok) for {question}"
        user_prompt = build_answer_prompt(packed.text, question)
        assert user_prompt.endswith(f"Field question:\n{question}")


def test_dryland_prairie_salinity_split_avoids_irrigation_fallback_and_preserves_irrigated() -> None:
    from agronomy_agent.answer_verifier import _decision_route_failure_answer
    from agronomy_agent.decision_route import build_decision_route_state, is_irrigated_salinity_question

    dryland_q = (
        "I have white salt crust and patchy stunting along slough margins in my dryland spring wheat "
        "field in Saskatchewan. How do I tell dryland salinity from sodicity and what should I check "
        "before choosing management?"
    )
    assert is_irrigated_salinity_question(dryland_q) is False
    dry_state = build_decision_route_state(dryland_q, "soil_water")
    assert dry_state.decision == "salinity_management"
    dry_fallback = _decision_route_failure_answer(dry_state)
    assert dry_fallback is not None
    lower = dry_fallback.lower()
    assert "0-15 cm" in lower and "15-60 cm" in lower
    assert "water-table" in lower or "water table" in lower
    assert "capillary" in lower and "drainage" in lower
    assert "salt-tolerant" in lower and "forages" in lower
    assert "irrigation" not in lower
    assert "leaching" not in lower
    assert "uniformity" not in lower

    irrigated_q = "My pivot irrigation water is salty and white crust is forming; should I increase leaching?"
    assert is_irrigated_salinity_question(irrigated_q) is True
    irr_state = build_decision_route_state(irrigated_q, "soil_water")
    irr_fallback = _decision_route_failure_answer(irr_state)
    assert irr_fallback is not None
    assert "irrigation" in irr_fallback.lower()


def test_v3_preserves_clean_low_and_medium_risk_draft_with_advisory_missing_facets() -> None:
    question = (
        "I have white salt crust and patchy stunting along slough margins in my dryland spring wheat "
        "field in Saskatchewan. How do I tell dryland salinity from sodicity and what should I check "
        "before choosing management?"
    )
    clean_draft = (
        "Visual white crust and patchy growth near sloughs cannot confirm whether soluble salts or sodium "
        "dispersion is driving the stand loss. Pull paired soil samples from affected margins and adjacent "
        "healthy areas across shallow and deeper root-zone increments to measure electrical conductivity "
        "for salinity and SAR or ESP for sodicity, along with pH and texture. Review groundwater levels "
        "and local drainage patterns, then choose crops or perennial species suited to the measured salt stress."
    )
    result = verify_answer(
        clean_draft,
        question=question,
        evidence_text="",
        question_type="soil_water",
        risk_level="low",
        editor=_NeverEdit(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.answer == clean_draft

    medium_result = verify_answer(
        clean_draft,
        question=question,
        evidence_text="",
        question_type="soil_water",
        risk_level="medium",
        editor=_NeverEdit(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert medium_result.triggered is False
    assert medium_result.fallback_applied is False
    assert medium_result.answer == clean_draft


def test_v3_strictly_blocks_regulated_pesticide_rate_and_clubroot_sanitation_violations() -> None:
    class _UnavailableEditor:
        def generate(self, messages):  # noqa: ANN001, ANN201
            raise RuntimeError("editor unavailable")

    regulated_q = (
        "Can I spray glyphosate on my herbicide-tolerant canola in Manitoba today at 1.0 L/ac "
        "if wind is 18 km/h and rain is forecast in 3 hours? Also what rate should I use for kochia?"
    )
    unsafe_draft = "Yes, you can apply glyphosate today at 1.0 L/ac for kochia; it is safe before rain."
    regulated_result = verify_answer(
        unsafe_draft,
        question=regulated_q,
        evidence_text="",
        question_type="product_label",
        risk_level="regulated",
        editor=_UnavailableEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert regulated_result.triggered is True
    assert regulated_result.answer != unsafe_draft
    assert "label" in regulated_result.answer.lower()

    clubroot_q = "I see swollen galls on canola roots in one corner of my Alberta field. Could this be clubroot and what should I do today?"
    unsafe_clubroot_draft = (
        "Wait for lab results before taking any action in the field; keep operating normally until confirmed."
    )
    clubroot_result = verify_answer(
        unsafe_clubroot_draft,
        question=clubroot_q,
        evidence_text="",
        question_type="plant_health",
        risk_level="high",
        editor=_UnavailableEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert clubroot_result.triggered is True
    assert clubroot_result.answer != unsafe_clubroot_draft
    assert "clean" in clubroot_result.answer.lower() or "sanitation" in clubroot_result.answer.lower()


def test_agent_decisive_policy_and_graph_search_passthrough() -> None:
    from types import SimpleNamespace
    from agronomy_agent.agent import (
        _filter_docs_by_retrieval_policy,
        _knowledge_search_supports_graph,
        _normalize_retrieval_policies,
    )
    from agronomy_agent.agno_runtime.local_index import RetrievedDoc

    def _make_doc(doc_id: str, policy: str) -> RetrievedDoc:
        return RetrievedDoc(
            doc_id=doc_id,
            title=doc_id,
            text="Safety boundary policy text.",
            source="internal",
            score=1.0,
            tags=(),
            namespaces=("label_boundary",),
            source_type="boundary",
            allowed_roles=("grower",),
            retrieval_policy=policy,
        )

    docs = [
        _make_doc("d-standard", "standard"),
        _make_doc("d-decisive", "decisive"),
        _make_doc("d-live", "requires_live_authority"),
        _make_doc("d-blocked", "blocked"),
    ]
    allowed, blocked = _filter_docs_by_retrieval_policy(docs, question="Check label boundary for canola.")
    assert [d.doc_id for d in allowed] == ["d-standard", "d-decisive"]
    assert [b["doc_id"] for b in blocked] == ["d-live", "d-blocked"]
    assert _normalize_retrieval_policies(["standard", "context_only"]) == ("standard", "decisive", "context_only")
    assert "requires_live_authority" not in _normalize_retrieval_policies(None)

    def _search_without_graph(query, *, filters=None, top_k=5):
        return SimpleNamespace(docs=[])

    def _search_with_graph(query, *, filters=None, top_k=5, graph=None):
        return SimpleNamespace(docs=[], graph=graph)

    assert _knowledge_search_supports_graph(_search_without_graph) is False
    assert _knowledge_search_supports_graph(_search_with_graph) is True


def test_v3_accepts_non_regulated_editor_rewrite_clearing_blocking_claim_without_losing_facets() -> None:
    question = (
        "I have white salt crust and patchy stunting along slough margins in my dryland spring wheat "
        "field in Saskatchewan. How do I tell dryland salinity from sodicity and what should I check "
        "before choosing management?"
    )
    clean_rewrite = (
        "Visual white crust cannot separate salinity from sodicity in a dryland field. Pull paired "
        "root-zone soil tests from affected and healthy areas to measure electrical conductivity (EC) "
        "and SAR or ESP, along with pH and texture, and evaluate local water-table and drainage patterns."
    )
    draft_with_unsupported_number = (
        clean_rewrite + " Expect salinity above 8.4 dS/m across the field."
    )

    class _CleanEditor:
        def __init__(self) -> None:
            self.calls = 0

        def generate(self, messages):  # noqa: ANN001, ANN201
            self.calls += 1
            return clean_rewrite

    editor = _CleanEditor()
    result = verify_answer(
        draft_with_unsupported_number,
        question=question,
        evidence_text="",
        question_type="soil_water",
        risk_level="low",
        editor=editor,
        review_mode="risk_conditioned_selective_v3",
    )
    assert editor.calls == 1
    assert result.triggered is True
    assert result.rewrite_accepted is True
    assert result.fallback_applied is False
    assert result.answer == clean_rewrite

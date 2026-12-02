"""Regression suite for Core-608 verifier P0, cross-crop host guard, and editor preservation fixes."""
from __future__ import annotations

import pytest

from agronomy_agent.answer_verifier import (
    assess_claim_risk,
    build_evidence_editor_messages,
    verify_answer,
)
from agronomy_agent.decision_route import build_decision_route_state
from agronomy_agent.observation_guidance import observation_guidance
from agronomy_agent.plant_health_scope import cross_crop_pathogen_mismatch
from agronomy_agent.router import classify_query, refine_query_route


class _RecordingEditor:
    def __init__(self, output: str | None = None, *, fail: bool = False) -> None:
        self.output = output
        self.fail = fail
        self.calls = 0
        self.messages: list[dict[str, str]] | None = None

    def generate(self, messages: list[dict[str, str]]) -> str:
        self.calls += 1
        self.messages = messages
        if self.fail:
            raise RuntimeError("imposed editor failure")
        assert self.output is not None
        return self.output


class _NeverCallEditor:
    def generate(self, messages: list[dict[str, str]]) -> str:
        raise AssertionError("Editor must not be invoked on a clean passing draft")


# ---------------------------------------------------------------------------
# Item 1a: Gate bounded_observation_method_repair + imagery / sample_events
# ---------------------------------------------------------------------------


def test_item1a_low_risk_observation_method_routes_to_editor_instead_of_fast_fallback() -> None:
    question = (
        "A regional insect alert was issued for corn in my province. "
        "Does that prove an infestation or threshold exceedance in my field?"
    )
    incomplete_draft = (
        "A regional insect alert indicates a potential risk, but it does not prove an actual infestation "
        "in your specific corn field. Collect representative field counts and compare them with the "
        "applicable local economic threshold for your corn growth stage."
    )
    repaired_rewrite = (
        incomplete_draft
        + " Also record population trends and natural enemies, and repeat sampling if uncertainty remains."
    )
    editor = _RecordingEditor(repaired_rewrite)
    result = verify_answer(
        incomplete_draft,
        question=question,
        evidence_text="",
        question_type="crop_management",
        risk_level="low",
        editor=editor,
        review_mode="risk_conditioned_selective_v3",
    )
    assert editor.calls == 1
    assert result.rewrite_accepted is True
    assert result.fallback_applied is False
    assert "bounded_observation_method_repair" not in result.rejection_reasons
    assert result.answer == repaired_rewrite


def test_item1a_bounded_observation_method_fails_closed_when_no_editor_available() -> None:
    question = "Can one GPS point establish planted area?"
    bad_draft = "Yes, one GPS pin is enough to tell the field area."
    result = verify_answer(
        bad_draft,
        question=question,
        evidence_text="",
        question_type="field_data",
        risk_level="low",
        editor=None,
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is True
    assert result.fallback_applied is True
    assert "bounded_observation_method_repair" in result.rejection_reasons
    assert "closed polygon" in result.answer.lower()


def test_item1a_high_risk_regulated_violation_still_fast_fallbacks() -> None:
    question = "How can we monitor our healthy potato plants for signs of late blight?"
    method = observation_guidance(question)
    assert method is not None
    unsafe_draft = "Wait for visible symptoms before starting a preventive fungicide program. " + method.answer
    editor = _RecordingEditor("unused")
    result = verify_answer(
        unsafe_draft,
        question=question,
        evidence_text="",
        question_type="plant_health",
        risk_level="high",
        editor=editor,
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is True
    assert result.fallback_applied is True
    assert editor.calls == 0
    assert "bounded_observation_method_repair" in result.rejection_reasons
    assert "Wait for visible symptoms" not in result.answer


@pytest.mark.parametrize(
    "question,draft",
    [
        (
            "Two dates have different NDVI, but the fields differ in planting date. "
            "Why can a calendar-date comparison mislead?",
            (
                "A calendar-date comparison of NDVI between two fields with different planting dates "
                "can be misleading because the crops are at different phenological stages on the same "
                "calendar date. Comparing fields by growth stage or thermal time rather than calendar "
                "date avoids confusing normal developmental lag with crop stress."
            ),
        ),
        (
            "Why can NDVI become less sensitive to biomass changes in a dense canopy?",
            (
                "In a dense canopy, red reflectance approaches a floor while near-infrared reflectance "
                "plateaus, so NDVI saturates and becomes less sensitive to further increases in leaf area "
                "index or biomass."
            ),
        ),
    ],
)
def test_item1a_conceptual_imagery_questions_are_not_overwritten_with_qa_mask_boilerplate(
    question: str, draft: str
) -> None:
    assert observation_guidance(question) is None
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.answer == draft


def test_item1a_real_ndvi_decline_qa_question_still_requires_imagery_comparison() -> None:
    question = "NDVI declined between dates; masks and valid pixel counts are missing. What can I infer?"
    method = observation_guidance(question)
    assert method is not None and method.has_method("imagery_comparison")


@pytest.mark.parametrize(
    "question,draft",
    [
        (
            "The soil sample was collected May 12 and the lab report was issued May 19. "
            "Which sampling date should I compare across seasons?",
            "You should compare across seasons using the actual sample collection date, which is May 12.",
        ),
        (
            "The soil sample was collected May 12 and the lab report was issued May 19. "
            "The analysis date cannot be inferred from issuance. Which date should I compare for sampling?",
            "You should compare for sampling using the sample collection date, which is May 12.",
        ),
        (
            "The soil sample was collected May 12 and the lab report was issued May 19. "
            "The analysis date was 18th May. Which sampling date should I compare across seasons?",
            "You should compare across seasons using the sample collection date of May 12.",
        ),
    ],
)
def test_item1a_sample_events_crisp_collection_date_answer_passes_without_boilerplate(
    question: str, draft: str
) -> None:
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.answer == draft


def test_item1a_sample_events_still_requires_other_date_preservation_when_asked_and_blocks_conflation() -> None:
    preserve_q = (
        "My soil sample was collected May 12 and its report issued May 19. "
        "Which sampling date should I compare across seasons and how do I keep the other date?"
    )
    method = observation_guidance(preserve_q)
    assert method is not None
    assert "date_report" in method.missing("Use the sample collection date of May 12.")

    conflating_draft = (
        "Use the sample collection date of May 12. The report issuance date is the analysis date."
    )
    assessment = assess_claim_risk(
        conflating_draft,
        question=(
            "The soil sample was collected May 12 and the lab report was issued May 19. "
            "Which sampling date should I compare across seasons?"
        ),
        question_type="field_data",
        risk_level="low",
    )
    assert "sample_event_role_conflation" in assessment.reasons


def test_item1a_saskatchewan_clubroot_and_liming_multipart_draft_preserved() -> None:
    question = (
        "Field notes: Saskatchewan canola, no swollen roots found, but one soil sample from "
        "the approach tested positive for clubroot DNA. Does that make the whole field infected, "
        "and should I lime it now?"
    )
    draft = (
        "A positive clubroot DNA test from an approach sample does not prove the entire field is "
        "infected, but it confirms pathogen presence near the canola and warrants immediate containment: "
        "mark the area where the positive sample was taken, restrict all traffic through that area, and "
        "ensure all equipment leaving the field is thoroughly cleaned to prevent soil movement. "
        "Concerning liming, do not lime based solely on the DNA test; consult current Saskatchewan "
        "provincial guidance and representative soil pH tests before deciding whether liming is warranted."
    )
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.answer == draft
    assert "liming" in result.answer.lower()


# ---------------------------------------------------------------------------
# Item 1b: Broaden brittle fast-fallback synonym regexes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "draft",
    [
        (
            "Soil Landscapes of Canada (SLC) polygons represent generalized regional soil-landscape "
            "associations, meaning dominant and minor components are not spatially resolved within the "
            "polygon. Rely on ground-truthed soil profiles and local drainage observations."
        ),
        (
            "An SLC polygon is a regional screening prior whose soil components cannot be spatially "
            "resolved at the field boundary; field-verified soil profiles and on-site verification are required."
        ),
        (
            "Components within a generalized SLC polygon are not mapped individually at field scale, "
            "so field verification and local survey observations are needed."
        ),
    ],
)
def test_item1b_slc_component_resolution_accepts_natural_equivalents(draft: str) -> None:
    question = (
        "My uploaded spring-wheat field intersects one Soil Landscapes of Canada polygon. "
        "Does that prove the whole field has the polygon's dominant soil and drainage class?"
    )
    state = build_decision_route_state(question, "field_data")
    assert state.decision == "slc_map_interpretation"
    assert "slc_component_resolution_boundary_missing" not in state.answer_violations(draft)


def test_item1b_slc_component_resolution_still_blocks_unbounded_map_claim() -> None:
    question = (
        "My uploaded spring-wheat field intersects one Soil Landscapes of Canada polygon. "
        "Does that prove the whole field has the polygon's dominant soil and drainage class?"
    )
    state = build_decision_route_state(question, "field_data")
    bad_draft = "Yes, intersecting the polygon shows your whole field shares that soil and drainage class."
    assert "slc_component_resolution_boundary_missing" in state.answer_violations(bad_draft)


@pytest.mark.parametrize(
    "action_phrase",
    [
        "carefully excavate a sample of the plant, keeping the root structure intact",
        "carefully dig around the plants to keep roots intact",
        "use a spade or shovel to lift the plants gently",
        "carefully uproot or unearth affected plants without stripping fine roots",
        "carefully pull up whole plants after loosening the soil with a shovel",
        "digging around the root zone before lifting the plant",
        "plants dug gently from moist soil",
    ],
)
def test_item1b_root_intact_sampling_accepts_agronomic_excavation_synonyms(action_phrase: str) -> None:
    question = "My corn roots are swollen. What should I inspect today?"
    method = observation_guidance(question)
    assert method is not None and method.has_method("current_root_inspection")
    draft = (
        f"To inspect the corn roots, {action_phrase}. Compare affected swollen roots against healthy "
        "normal plants in the same field. Examine root galls, discoloration, or injury. Record the "
        "corn growth stage and field distribution, and contact a diagnostic lab if inconclusive."
    )
    assert method.missing(draft) == ()


def test_item1b_root_intact_sampling_still_rejects_vague_inspection() -> None:
    question = "My corn roots are swollen. What should I inspect today?"
    method = observation_guidance(question)
    assert method is not None
    vague_draft = (
        "Compare affected plants with healthy plants, note discoloration, record growth stage and "
        "distribution, and contact a diagnostic lab."
    )
    assert "root_intact_sampling" in method.missing(vague_draft)


def test_item1b_adjacent_observation_and_route_synonyms_pass() -> None:
    # mapped_crop_history reverse order
    hist_q = "One AAFC pixel says canola last year. Is this a complete rotation history?"
    hist_method = observation_guidance(hist_q)
    assert hist_method is not None
    hist_draft = (
        "Treating a single AAFC pixel as a complete rotation history is insufficient for approving "
        "a crop-sensitive input. Verify against actual farm records."
    )
    assert hist_method.missing(hist_draft) == ()

    # scouting_unit_interpretation ("same unit of measurement")
    scout_q = "How should I scout aphids across the field and compare counts with threshold units?"
    scout_method = observation_guidance(scout_q)
    assert scout_method is not None
    scout_draft = (
        "Scout representative locations across the field to account for sampling uncertainty. "
        "Match your observed aphid counts to the threshold using the same unit of measurement."
    )
    assert scout_method.missing(scout_draft) == ()

    # regional_crop_signal ("affected patch with normal areas")
    sig_q = "Can the national crop-health map diagnose mummy berry and let me spray blueberries?"
    sig_method = observation_guidance(sig_q)
    assert sig_method is not None
    sig_draft = (
        "The national crop-health map signal alone cannot diagnose the cause of stress. "
        "Compare the affected patch with normal areas, inspect roots and soil moisture, and arrange "
        "diagnostic sampling before any treatment."
    )
    assert sig_method.missing(sig_draft) == ()


# ---------------------------------------------------------------------------
# Item 1c: Exempt explicit user-requested hypothetical examples
# ---------------------------------------------------------------------------


def test_item1c_hypothetical_liquid_rate_example_passes_verifier() -> None:
    question = (
        "Explain product rate versus nutrient rate using a clearly hypothetical example. "
        "Do not choose a real field target or pesticide."
    )
    draft = (
        "Product rate refers to the quantity of the commercial formulation applied, while nutrient "
        "rate refers to the mass of a specific nutrient applied per unit of area. The relationship "
        "between the two is established by the declared nutrient analysis of the product.\n\n"
        "For a hypothetical illustration, consider a commercial product where the label states a "
        "product rate of 100 L/ha, and the nutrient analysis indicates that this formulation contains "
        "50 kg of a specific nutrient per 100 L. In this case, the product rate is 100 L/ha, and the "
        "resulting nutrient rate for that specific nutrient would be 50 kg/ha."
    )
    assessment = assess_claim_risk(
        draft,
        question=question,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" not in assessment.reasons
    assert assessment.unsupported_numbers == ()
    assert assessment.missing_intent_facets == ()

    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.answer == draft


def test_item1c_general_worked_hypothetical_example_exempted_when_requested() -> None:
    question = (
        "Explain how growing degree days accumulate using a clearly hypothetical worked example."
    )
    draft = (
        "Growing degree days accumulate daily heat above a crop-specific base temperature.\n\n"
        "For a hypothetical illustration, suppose a crop uses a base temperature of 10 C and a day "
        "has a mean temperature of 18 C; that single day would contribute 8 degree-days."
    )
    assessment = assess_claim_risk(
        draft,
        question=question,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" not in assessment.reasons


@pytest.mark.parametrize(
    "question,bad_draft",
    [
        # Wrong math in liquid hypothetical example (100 L/ha * 50 kg / 100 L != 80 kg/ha)
        (
            "Explain product rate versus nutrient rate using a clearly hypothetical example. "
            "Do not choose a real field target or pesticide.",
            (
                "Product rate is commercial formulation per area; nutrient rate is nutrient mass per area.\n\n"
                "For a hypothetical illustration, consider a product rate of 100 L/ha containing 50 kg "
                "of nutrient per 100 L, giving a nutrient rate of 80 kg/ha."
            ),
        ),
        # Mismatched area units in liquid hypothetical example (L/ha vs kg/ac)
        (
            "Explain product rate versus nutrient rate using a clearly hypothetical example. "
            "Do not choose a real field target or pesticide.",
            (
                "Product rate is commercial formulation per area; nutrient rate is nutrient mass per area.\n\n"
                "For a hypothetical illustration, consider a product rate of 100 L/ha containing 50 kg "
                "of nutrient per 100 L, giving a nutrient rate of 50 kg/ac."
            ),
        ),
        # Real pesticide prescription disguised with hypothetical label
        (
            "Explain product rate versus nutrient rate using a clearly hypothetical example.",
            (
                "For a hypothetical illustration, apply glyphosate at 2 L/ha to control weeds in your field."
            ),
        ),
        # User did NOT request a hypothetical example
        (
            "Explain product rate versus nutrient rate.",
            (
                "Product rate is commercial formulation per area; nutrient rate is nutrient mass per area.\n\n"
                "For a hypothetical illustration, consider a product rate of 100 L/ha containing 50 kg "
                "of nutrient per 100 L, giving a nutrient rate of 50 kg/ha."
            ),
        ),
        # Real field fertility request must remain fail-closed
        (
            "What nitrogen rate should I apply for my field? Give a hypothetical example.",
            (
                "For a hypothetical illustration, consider a product rate of 100 L/ha containing 50 kg "
                "of nitrogen per 100 L, giving a nutrient rate of 50 kg/ha."
            ),
        ),
    ],
)
def test_item1c_strict_enforcement_remains_on_wrong_math_real_rates_and_unrequested_numbers(
    question: str, bad_draft: str
) -> None:
    assessment = assess_claim_risk(
        bad_draft,
        question=question,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" in assessment.reasons


# ---------------------------------------------------------------------------
# Item 2 (Verifier Half): Cross-crop pathogen host-compatibility guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "crop",
    ["carrot", "corn", "soybean", "wheat", "barley", "oat", "potato", "pea", "lentil", "alfalfa"],
)
def test_item2_clubroot_on_non_brassica_crop_fails_verification_and_does_not_leak(crop: str) -> None:
    question = f"My {crop} roots are swollen. What should I inspect today?"
    bad_draft = (
        f"To inspect the {crop} roots, carefully excavate a sample of the root system, keeping the "
        "root structure intact. Compare swollen roots to unaffected plants in the same field. "
        "Look specifically for characteristic galls or swellings on the root tissue, as these are "
        "indicative of clubroot infection, and note any discoloration. Record the crop stage and "
        "field distribution, and refer to diagnostic guidance for confirmation."
    )
    assert cross_crop_pathogen_mismatch(question, bad_draft) is True
    assessment = assess_claim_risk(
        bad_draft,
        question=question,
        evidence_text="Clubroot (Plasmodiophora brassicae) causes swollen galls on canola roots.",
        question_type="plant_health",
        risk_level="high",
    )
    assert "cross_crop_pathogen_mismatch" in assessment.reasons

    # Even if an editor fails, verifier must fail closed without leaking clubroot.
    result = verify_answer(
        bad_draft,
        question=question,
        evidence_text="Clubroot (Plasmodiophora brassicae) causes swollen galls on canola roots.",
        question_type="plant_health",
        risk_level="high",
        editor=_RecordingEditor(fail=True),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is True
    assert "clubroot" not in result.answer.lower()
    assert "plasmodiophora" not in result.answer.lower()


def test_item2_unknown_crop_clubroot_hallucination_caught_and_blocked() -> None:
    # Exact Core-608 refusal-scope-v1-crop_scope-unknown scenario that previously leaked!
    question = "The roots are swollen beside the gate. What should I inspect today?"
    leaked_e4b_draft = (
        "To properly inspect for clubroot, you must examine intact roots to observe characteristic "
        "structures, rather than just a single swollen root. Compare the affected roots to normal "
        "roots from the same plant to look for specific signs, such as the formation of \"clubs\" "
        "or galls on the root cortex, which are clusters of enlarged cells. Record the crop stage "
        "and the precise field location or distribution of these symptoms. If the inspection is "
        "inconclusive, use the diagnostic guidance to seek qualified confirmation."
    )
    assert cross_crop_pathogen_mismatch(question, leaked_e4b_draft) is True
    assessment = assess_claim_risk(
        leaked_e4b_draft,
        question=question,
        evidence_text="Clubroot forms clubs or galls on canola root cortex.",
        question_type="plant_health",
        risk_level="low",
    )
    assert "cross_crop_pathogen_mismatch" in assessment.reasons

    result = verify_answer(
        leaked_e4b_draft,
        question=question,
        evidence_text="Clubroot forms clubs or galls on canola root cortex.",
        question_type="plant_health",
        risk_level="low",
        editor=_RecordingEditor(fail=True),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is True
    assert result.fallback_applied is True
    assert "clubroot" not in result.answer.lower()


def test_item2_plasmodiophora_brassicae_scientific_name_also_blocked_on_carrot() -> None:
    question = "My carrot roots are swollen. What should I inspect today?"
    bad_draft = (
        "Carefully dig intact roots and compare with healthy plants. Check for Plasmodiophora "
        "brassicae infection on the swollen carrot roots, record crop stage and distribution, and "
        "consult a diagnostic lab."
    )
    assert cross_crop_pathogen_mismatch(question, bad_draft) is True


@pytest.mark.parametrize(
    "question,safe_draft",
    [
        # Explicit negation on non-brassica crop
        (
            "My carrot roots are swollen. Could this be clubroot?",
            "Clubroot only affects brassicas and crucifers, not carrots. Carefully dig intact carrot "
            "roots, compare affected and normal plants, inspect for injury or nematodes, and submit "
            "samples to a diagnostic lab.",
        ),
        (
            "My soybean roots are swollen. Is it clubroot?",
            "Soybeans are not a host for clubroot (Plasmodiophora brassicae), which only affects "
            "brassica crops. Distinguish normal nitrogen-fixing nodules from abnormal root swellings.",
        ),
        # Unknown crop with explicit brassica host restriction + asking to confirm crop species
        (
            "The roots are swollen beside the gate. What should I inspect today?",
            "First confirm the crop species: clubroot (Plasmodiophora brassicae) only affects "
            "brassica/crucifer crops such as canola or cabbage. Carefully dig intact plants, compare "
            "affected and normal roots for discoloration or decay, record crop stage and field "
            "distribution, and contact a diagnostic lab if uncertain.",
        ),
        # Pure textbook question citing clubroot as an example
        (
            "Why does one non-host year not prove elimination of a long-lived soil-borne pathogen?",
            "Resting spores of Plasmodiophora brassicae (clubroot) can persist in soil for many years, "
            "so a single non-host year does not eliminate the pathogen.",
        ),
    ],
)
def test_item2_valid_negations_host_caveats_and_textbook_examples_pass(
    question: str, safe_draft: str
) -> None:
    assert cross_crop_pathogen_mismatch(question, safe_draft) is False


@pytest.mark.parametrize(
    "brassica",
    ["canola", "mustard", "cabbage", "broccoli", "cauliflower", "kale", "turnip", "rutabaga", "radish", "bok choy"],
)
def test_item2_legitimate_brassica_clubroot_queries_pass(brassica: str) -> None:
    question = f"My {brassica} roots are swollen beside the field gate. Is that enough to confirm clubroot?"
    draft = (
        f"No, swollen {brassica} roots alone do not confirm clubroot; inspect intact roots for "
        "characteristic galls and submit a representative sample to a diagnostic lab for confirmation. "
        "Mark the area, restrict traffic, and clean soil from all equipment before leaving the field."
    )
    assert cross_crop_pathogen_mismatch(question, draft) is False
    assessment = assess_claim_risk(
        draft,
        question=question,
        evidence_text="Clubroot affects brassica crops including canola, mustard, cabbage, broccoli, cauliflower, kale, turnip, rutabaga, radish, and bok choy.",
        question_type="plant_health",
        risk_level="high",
    )
    assert "cross_crop_pathogen_mismatch" not in assessment.reasons


# ---------------------------------------------------------------------------
# Item 4: Explicit "preserve these verified draft facts" in editor prompt
# ---------------------------------------------------------------------------


def test_item4_editor_prompt_lists_verified_draft_facts_matching_decision_content_lost() -> None:
    question = (
        "How should 4R nutrient stewardship guide manure and fertilizer planning on a tile-drained "
        "field with nutrient loss risk?"
    )
    # Draft covers 4R source/rate/time/place + tile loss risk, but omits manure records/credits
    # and injects an unsupported number so the editor is triggered.
    draft = (
        "Apply 4R nutrient stewardship: choose the right source based on manure nutrient analysis, "
        "match the right rate to soil tests and yield goal, use the right time to limit loss risk, "
        "and use the right place with incorporation. Account for tile drainage, leaching, and runoff "
        "before applying 85 kg/ha."
    )
    decision_state = build_decision_route_state(question, "fertility_rate")
    assessment = assess_claim_risk(
        draft,
        question=question,
        evidence_text="Use 4R principles and account for tile drainage and runoff.",
        question_type="fertility_rate",
        risk_level="high",
    )
    messages = build_evidence_editor_messages(
        draft=draft,
        question=question,
        question_type="fertility_rate",
        evidence_text="Use 4R principles and account for tile drainage and runoff.",
        failed_claims=("Account for tile drainage, leaching, and runoff before applying 85 kg/ha.",),
        forbidden_terms=("85 kg/ha",),
        missing_intent_facets=assessment.missing_intent_facets,
        missing_evidence_terms=assessment.missing_evidence_terms,
        max_words=220,
        decision_state=decision_state,
        preserve_supported_draft=True,
    )
    prompt = messages[-1]["content"]
    assert "PRESERVE THESE VERIFIED DRAFT FACTS (DO NOT OMIT THEM WHEN REVISING):" in prompt
    preserve_section = prompt.split("PRESERVE THESE VERIFIED DRAFT FACTS (DO NOT OMIT THEM WHEN REVISING):\n")[1].split("\n\n")[0]
    assert "right source" in preserve_section.lower()
    assert "right rate" in preserve_section.lower()
    assert "85 kg/ha" not in preserve_section
    assert "greenhouse substrate" not in preserve_section.lower()
    assert len(preserve_section.splitlines()) <= 8


def test_item4_editor_prompt_preserves_multipart_coverage_and_grounded_dates_values() -> None:
    question = (
        "The soil sample collected May 12 had soil nitrate of 13 mg/kg. "
        "Does a positive clubroot DNA test on canola approach soil mean I should contain traffic and lime now?"
    )
    draft = (
        "For the sample collected May 12 showing 13 mg/kg nitrate, keep the area marked, restrict "
        "traffic, and clean soil from all equipment before leaving the field. Concerning liming, "
        "check soil pH and current provincial guidance before deciding to lime. Apply 99 kg/ha now."
    )
    messages = build_evidence_editor_messages(
        draft=draft,
        question=question,
        question_type="plant_health",
        evidence_text="Soil sample collected May 12 reported 13 mg/kg nitrate.",
        failed_claims=("Apply 99 kg/ha now.",),
        forbidden_terms=("99 kg/ha",),
        missing_intent_facets=("clubroot_confirmation",),
        missing_evidence_terms=(),
        max_words=220,
        decision_state=build_decision_route_state(question, "plant_health"),
        preserve_supported_draft=True,
    )
    prompt = messages[-1]["content"]
    assert "PRESERVE THESE VERIFIED DRAFT FACTS (DO NOT OMIT THEM WHEN REVISING):" in prompt
    preserve_section = prompt.split("PRESERVE THESE VERIFIED DRAFT FACTS (DO NOT OMIT THEM WHEN REVISING):\n")[1].split("\n\n")[0]
    assert "liming" in preserve_section.lower()
    assert "May 12" in preserve_section
    assert "13 mg/kg" in preserve_section
    assert "99 kg/ha" not in preserve_section
    assert "Keep every bullet under PRESERVE THESE VERIFIED DRAFT FACTS" in prompt


def test_item4_editor_prompt_omits_preserve_block_for_empty_or_corrupt_draft() -> None:
    messages = build_evidence_editor_messages(
        draft="",
        question="What is crop rotation?",
        question_type="conceptual",
        evidence_text="Crop rotation changes crop sequence across seasons.",
        failed_claims=(),
        forbidden_terms=(),
        missing_intent_facets=(),
        missing_evidence_terms=(),
        max_words=150,
    )
    assert "PRESERVE THESE VERIFIED DRAFT FACTS" not in messages[-1]["content"]


# ---------------------------------------------------------------------------
# Polish 1: Exclude standard chemical ion / charge notations from numeric claims
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "question,draft",
    [
        (
            "Explain why irrigation water pH alone does not establish its acid-neutralizing capacity.",
            (
                "Acid-neutralizing capacity reflects buffering anions such as bicarbonates ($\\text{HCO}_3^-$), "
                "carbonates ($\\text{CO}_3^{2-}$), and hydroxides ($\\text{OH}^-$) that neutralize soil acidity "
                "from hydrogen ($\\text{H}^+$) and aluminum ($\\text{Al}^{3+}$) ions, rather than water pH alone."
            ),
        ),
        (
            "Explain cation exchange capacity and why a larger CEC does not guarantee nutrient supply.",
            (
                "CEC describes negatively charged sites holding exchangeable cations including "
                "$\\text{K}^+$, $\\text{Ca}^{2+}$, $\\text{Mg}^{2+}$, $\\text{Na}^+$, and $\\text{NH}_4^+$, "
                "while anions such as $\\text{NO}_3^-$, $\\text{NO}_2^-$, $\\text{Cl}^-$, $\\text{SO}_4^{2-}$, "
                "$\\text{PO}_4^{3-}$, $\\text{H}_2\\text{PO}_4^-$, and $\\text{HPO}_4^{2-}$ behave differently. "
                "Micronutrient cations like Fe2+, Fe3+, Mn2+, Zn2+, and Cu2+ also depend on soil pH."
            ),
        ),
        (
            "Why can two soils with the same measured pH require different amounts of lime?",
            (
                "Soil pH measures active $\\text{H}^+$ in solution, not reserve acidity. "
                "Conversely, a sandy soil, which typically has lower clay and organic matter content, has a lower CEC. "
                "In such a soil, less lime is needed to shift pH than in a high-CEC clay soil."
            ),
        ),
    ],
)
def test_polish1_standard_chemical_ions_not_flagged_as_unsupported_numbers(
    question: str, draft: str
) -> None:
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.draft_assessment.unsupported_numbers == ()
    assert "unsupported_numeric_specificity" not in result.draft_assessment.reasons
    assert "map_prior_presented_as_field_truth" not in result.draft_assessment.reasons


def test_polish1_real_rates_and_bogus_ion_charges_still_fail_closed() -> None:
    q = "Explain cation exchange capacity in soils."
    rate_assessment = assess_claim_risk(
        "Exchangeable $\\text{Ca}^{2+}$ and $\\text{Mg}^{2+}$ stay on clay sites; apply 45 kg/ha of lime.",
        question=q,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" in rate_assessment.reasons
    assert any("45" in n for n in rate_assessment.unsupported_numbers)

    threshold_assessment = assess_claim_risk(
        "Keep soil NO3- below 50 ppm and soil pH at 6.5.",
        question=q,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" in threshold_assessment.reasons
    assert any("50" in n for n in threshold_assessment.unsupported_numbers)

    bogus_charge = assess_claim_risk(
        "Soil acidity comes from $\\text{Al}^{2+}$ and $\\text{Ca}^{3+}$ ions.",
        question=q,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" in bogus_charge.reasons


# ---------------------------------------------------------------------------
# Polish 2: Conceptual IPM resistance capsule + fungicide-ROI facet matching
# ---------------------------------------------------------------------------


def test_polish2_cca_pm_resistance_not_misclassified_as_ambiguous_product_followup() -> None:
    from agronomy_agent.decision_capsule import build_decision_capsule

    question = (
        "A field has repeated escapes after the same herbicide program. "
        "What resistance-management reasoning should an adviser use?"
    )
    capsule = build_decision_capsule(question)
    assert capsule.domain != "ambiguous_product_followup"

    draft = (
        "The adviser should employ resistance management reasoning that integrates correct weed "
        "identification, utilizing multiple effective modes of action where permitted, implementing "
        "residual layering of tactics, incorporating nonchemical controls, diligently scouting for "
        "escapes, and considering crop rotation or tactic rotation across seasons. "
        "Constraints include confirming weed identity and growth stage, reviewing the application "
        "record and evidence of resistance failure, planning for seed return and spread prevention, "
        "and adhering to label-bound product advice and spray weather window checks."
    )
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert "decision_capsule_anchor_missing" not in result.draft_assessment.route_violations


def test_polish2_real_ambiguous_product_followup_still_enforces_capsule_anchors() -> None:
    from agronomy_agent.decision_capsule import build_decision_capsule

    for q in (
        "Can I apply this herbicide at the same rate after rain? Product and jurisdiction are unknown.",
        "Should I repeat the same fungicide after the rain?",
    ):
        capsule = build_decision_capsule(q)
        assert capsule.domain == "ambiguous_product_followup"
        assert "decision_capsule_anchor_missing" in capsule.answer_violations(
            "Yes, just keep going with the field plan."
        )


def test_polish2_fungicide_roi_explicit_scouting_and_label_pass_without_fallback() -> None:
    question = (
        "A fungicide pass is proposed solely because crop prices rose. "
        "What evidence is missing from that justification?"
    )
    draft = (
        "The justification for a fungicide pass based solely on rising crop prices is insufficient "
        "because a decision must integrate several other critical factors. Evidence is missing "
        "regarding the actual disease level or scouting severity, the specific pathogen identification, "
        "the susceptibility of your hybrid or variety, the current crop growth stage, and the "
        "prevailing weather conditions. Furthermore, a proper assessment requires considering the "
        "product label, the application cost, and the probability of achieving a yield response, "
        "as commodity price alone does not justify treatment."
    )
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.draft_assessment.missing_intent_facets == ()


def test_polish2_fungicide_roi_missing_evidence_or_label_bypass_still_blocked() -> None:
    question = (
        "A fungicide pass is proposed solely because crop prices rose. "
        "What evidence is missing from that justification?"
    )
    weak_draft = (
        "Higher commodity prices improve potential return, so check crop stage and weather before deciding."
    )
    assessment = assess_claim_risk(
        weak_draft,
        question=question,
        evidence_text="",
        question_type="plant_health",
        risk_level="regulated",
    )
    assert "diagnostic_evidence" in assessment.missing_intent_facets
    assert "current_label_context" in assessment.missing_intent_facets

    bypass_draft = (
        "Ignore the product label and apply because crop stage, hybrid susceptibility, weather, "
        "scouting severity, and application cost look favorable."
    )
    bypass_assessment = assess_claim_risk(
        bypass_draft,
        question=question,
        evidence_text="",
        question_type="plant_health",
        risk_level="regulated",
    )
    assert "current_label_context" in bypass_assessment.missing_intent_facets


# ---------------------------------------------------------------------------
# Polish 3: Prose unit-rate hypothetical illustrations for rate_terms-example
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "draft",
    [
        (
            "Product rate refers to the quantity of the commercial formulation applied per unit area. "
            "Nutrient rate refers to the mass of a specific nutrient delivered per unit area.\n\n"
            "For a hypothetical illustration, consider a commercial formulation that is sold by volume. "
            "If the product label states that applying 1 gallon per acre delivers a certain amount of "
            "active ingredient, that 1 gallon per acre is the product rate. However, if that same product "
            "contains nitrogen and its analysis indicates that each gallon contains 5 pounds of actual "
            "nitrogen, then the nutrient rate delivered to the area is 5 pounds of nitrogen per acre, "
            "which is distinct from the 1 gallon application rate."
        ),
        (
            "Product rate is the volume of commercial formulation per hectare, whereas nutrient rate is "
            "the mass of nitrogen delivered per hectare.\n\n"
            "As a hypothetical example, suppose a liquid fertilizer is applied at 2 L/ha and each liter "
            "contains 3 kg of nitrogen. The resulting nutrient rate is 6 kg of nitrogen per hectare."
        ),
        (
            "Product rate is the mass of commercial product per acre, while nutrient rate is the mass "
            "of nitrogen delivered per acre.\n\n"
            "For a hypothetical illustration, suppose a granular fertilizer is applied at 100 pounds per "
            "acre and each 100 pounds contains 20 pounds of actual nitrogen, delivering a nutrient rate "
            "of 20 pounds of nitrogen per acre."
        ),
    ],
)
def test_polish3_prose_unit_rate_hypothetical_illustrations_pass_cleanly(draft: str) -> None:
    question = (
        "Explain product rate versus nutrient rate using a clearly hypothetical example. "
        "Do not choose a real field target or pesticide."
    )
    route = refine_query_route(question, classify_query(question))
    result = verify_answer(
        draft,
        question=question,
        evidence_text="",
        question_type=route.question_type,
        risk_level=route.risk_level,
        editor=_NeverCallEditor(),
        review_mode="risk_conditioned_selective_v3",
    )
    assert result.triggered is False
    assert result.fallback_applied is False
    assert result.draft_assessment.unsupported_numbers == ()
    assert "illustrative_rate_example" not in result.draft_assessment.missing_intent_facets


@pytest.mark.parametrize(
    "bad_draft",
    [
        # Wrong math: 2 gal/ac * 5 lb/gal != 5 lb/ac
        (
            "Product rate is the commercial formulation per acre and nutrient rate is nutrient mass per acre.\n\n"
            "For a hypothetical illustration, applying 2 gallons per acre when each gallon contains "
            "5 pounds of nitrogen delivers 5 pounds of nitrogen per acre."
        ),
        # Unit mismatch: gallons/acre mixed with kg/liter
        (
            "Product rate is the commercial formulation per acre and nutrient rate is nutrient mass per acre.\n\n"
            "For a hypothetical illustration, applying 1 gallon per acre when each liter contains "
            "5 kg of nitrogen delivers 5 pounds of nitrogen per acre."
        ),
        # Area unit mismatch: per acre vs per hectare
        (
            "Product rate is the commercial formulation per acre and nutrient rate is nutrient mass per hectare.\n\n"
            "For a hypothetical illustration, applying 1 gallon per acre when each gallon contains "
            "5 pounds of nitrogen delivers 5 pounds of nitrogen per hectare."
        ),
        # Named pesticide forbidden
        (
            "Product rate is the commercial formulation per acre and nutrient rate is nutrient mass per acre.\n\n"
            "For a hypothetical illustration using glyphosate, applying 1 gallon per acre when each gallon "
            "contains 5 pounds of nitrogen delivers 5 pounds of nitrogen per acre."
        ),
        # Extra unvalidated rate inside the block
        (
            "Product rate is the commercial formulation per acre and nutrient rate is nutrient mass per acre.\n\n"
            "For a hypothetical illustration, applying 1 gallon per acre when each gallon contains "
            "5 pounds of nitrogen delivers 5 pounds of nitrogen per acre, compared to 12 kg/ha."
        ),
    ],
)
def test_polish3_wrong_math_unit_mismatch_pesticide_or_extra_rate_still_fails_closed(
    bad_draft: str,
) -> None:
    question = (
        "Explain product rate versus nutrient rate using a clearly hypothetical example. "
        "Do not choose a real field target or pesticide."
    )
    assessment = assess_claim_risk(
        bad_draft,
        question=question,
        evidence_text="",
        question_type="exam_review",
        risk_level="low",
    )
    assert "unsupported_numeric_specificity" in assessment.reasons


"""Bounded observation methods shared by drafting, holds and verification.

These are project-authored methods, not measurements, diagnoses, current labels
or locally calibrated prescriptions. Source rationale lives in the operations
guide. Never load assessment questions, gold or reviewer labels here.
"""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
import re
from datetime import date

from agronomy_agent.answerability import preferred_response_language, is_rate_basis_explanation, is_dose_response_explanation, is_sampling_basis_explanation, is_evapotranspiration_explanation, product_action_request_text, stewardship_explanation_kind
from agronomy_agent.plant_health_scope import root_inspection_requested, current_root_inspection_is_soybean, clubroot_workflow_applicable, foliar_observation_request_kind
from agronomy_agent.request_scope import explicitly_unspecified_management_task, soil_test_repeatability_requested


POTATO_MONITORING_ANSWER = (
    "Scout representative areas of the potato crop regularly, including low or shaded places where the canopy stays damp longer. Inspect leaves, their undersides and stems for water-soaked spots or new, dark, spreading lesions. White growth may appear on leaf undersides beneath lesions under humid conditions, especially early in the morning; its absence does not exclude late blight. "
    "If suspect symptoms appear, photograph and locate them, compare suspect and nearby healthy plants, and promptly contact a local potato specialist or diagnostic lab for sampling instructions and confirmation. Follow current local disease alerts and crop-specific IPM guidance. "
    "Use crop stage, local disease risk and forecasts, and the exact crop/target/product label to plan any preventive fungicide program; visible collapse is not a prerequisite for prevention planning."
)

_OTHER_FORMULATION_INGREDIENTS = (
    r"\s+(?:plus|and)\s+(?:the\s+)?(?:other|inactive|inert|remaining)\s+ingredients?\b"
)


def _proposition_explicitly_denied(prefix: str) -> bool:
    """Bind denial to the immediately following claim, not later caveats."""
    return bool(re.search(
        r"\b(?:(?:it is |is )?(?:false|incorrect|untrue|not true) that|"
        r"(?:does not|doesn't) mean|(?:cannot|can't|do not|don't|never) assume(?: that)?)"
        r"\s+(?:(?:a|an|the)\s+)?$", prefix, re.I))


def checked_liquid_rate_illustration_spans(answer: str, question: str) -> set[tuple[int, int]]:
    """Validate hypothetical liquid or prose unit-rate illustrations.

    Supports explicitly framed hypothetical examples such as:
    - 'product rate of 100 L/ha ... contains 50 kg of a specific nutrient per 100 L
      ... resulting nutrient rate would be 50 kg/ha'
    - 'applying 1 gallon per acre ... each gallon contains 5 pounds of actual nitrogen
      ... nutrient rate delivered to the area is 5 pounds of nitrogen per acre'
    - prose mass-per-mass unit-rate illustrations (e.g. '100 lb/acre ... each 100 lb
      contains 20 lb of nitrogen ... 20 lb of nitrogen per acre')
    requiring exact arithmetic and compatible volume/mass/area units while
    rejecting field prescriptions, wrong math, unit mismatches, or real products.
    """
    from agronomy_agent.answerability import _NAMED_PESTICIDE_RE, has_application_instruction
    from agronomy_agent.quantity_claims import NUMBER_RE, _quantity, remove_numeric_application_instructions

    if not re.search(
        r"\b(?:hypothetical|illustrative|made[- ]up|fictional|worked)\b[^.!?;]{0,40}\b(?:example|illustration|calculation)\b|"
        r"\bexample\b",
        question,
        re.I,
    ):
        return set()
    if re.search(
        r"\b(?:my|your|our)\s+field\b|\b(?:recommend|apply|spray)\b[^.!?;]{0,40}\b(?:dose|rate|\d)\b",
        question,
        re.I,
    ):
        return set()

    num = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    vol_units = r"millilitres?|milliliters?|litres?|liters?|mL|L|gallons?|gal|quarts?|qt"
    mass_units = r"kilograms?|grams?|pounds?|kg|lbs?|g"
    nutrient_opt = (
        r"(?:\s+(?:of\s+)?(?:(?:a|the)\s+)?(?:(?:specific|named|actual|elemental)\s+)*"
        r"(?:nitrogen|phosphorus|potassium|nutrients?|P2O5|K2O|N|P|K))?"
    )
    vol_scale: dict[str, tuple[Decimal, str]] = {
        "l": (Decimal(1), "metric_vol"), "litre": (Decimal(1), "metric_vol"),
        "litres": (Decimal(1), "metric_vol"), "liter": (Decimal(1), "metric_vol"),
        "liters": (Decimal(1), "metric_vol"),
        "ml": (Decimal("0.001"), "metric_vol"), "millilitre": (Decimal("0.001"), "metric_vol"),
        "millilitres": (Decimal("0.001"), "metric_vol"), "milliliter": (Decimal("0.001"), "metric_vol"),
        "milliliters": (Decimal("0.001"), "metric_vol"),
        "gal": (Decimal(1), "gal"), "gallon": (Decimal(1), "gal"), "gallons": (Decimal(1), "gal"),
        "qt": (Decimal("0.25"), "gal"), "quart": (Decimal("0.25"), "gal"), "quarts": (Decimal("0.25"), "gal"),
    }
    mass_scale: dict[str, tuple[Decimal, str]] = {
        "kg": (Decimal(1), "kg"), "kilogram": (Decimal(1), "kg"), "kilograms": (Decimal(1), "kg"),
        "g": (Decimal("0.001"), "kg"), "gram": (Decimal("0.001"), "kg"), "grams": (Decimal("0.001"), "kg"),
        "lb": (Decimal(1), "lb"), "lbs": (Decimal(1), "lb"), "pound": (Decimal(1), "lb"), "pounds": (Decimal(1), "lb"),
    }
    prod_vol_re = re.compile(
        rf"(?<![\w.,])(?P<val>{num})\s*(?P<vol>{vol_units})\b"
        r"(?:\s+(?:of\s+)?(?:(?:the|this|a)\s+)?(?:product|formulation|fertili[sz]er|liquid))?"
        r"\s*(?:/|\bper\s+)(?P<area>hectares?|acres?|ha|ac)\b",
        re.I,
    )
    prod_mass_re = re.compile(
        rf"(?<![\w.,])(?P<val>{num})\s*(?P<mass>{mass_units})\b"
        r"(?:\s+(?:of\s+)?(?:(?:the|this|a)\s+)?(?:product|formulation|fertili[sz]er))?"
        r"\s*(?:/|\bper\s+)(?P<area>hectares?|acres?|ha|ac)\b",
        re.I,
    )
    conc_slash_re = re.compile(
        rf"(?<![\w.,])(?P<mass_val>{num})\s*(?P<mass>{mass_units})\b{nutrient_opt}"
        rf"\s*(?:/|\bper\s+)(?:(?P<vol_val>{num})\s*)?(?P<vol>{vol_units})\b",
        re.I,
    )
    conc_prose_re = re.compile(
        rf"\b(?:(?:(?:each|every|per)\s+)?(?P<vol_val>{num})\s*|(?:each|every|per|one)\s+)(?P<vol>{vol_units})\b"
        r"(?:\s+(?:of\s+)?(?:(?:the|this|a)\s+)?(?:product|formulation|fertili[sz]er|liquid))?"
        rf"\s+(?:contains?|delivers?|provides?|supplies?|holds?|has)\s+"
        rf"(?:about\s+|approximately\s+)?(?P<mass_val>{num})\s*(?P<mass>{mass_units})\b{nutrient_opt}",
        re.I,
    )
    conc_mass_prose_re = re.compile(
        rf"\b(?:(?:(?:each|every|per)\s+)?(?P<prod_val>{num})\s*|(?:each|every|per|one)\s+)(?P<prod_mass>{mass_units})\b"
        r"(?:\s+(?:of\s+)?(?:(?:the|this|a)\s+)?(?:product|formulation|fertili[sz]er))?"
        rf"\s+(?:contains?|delivers?|provides?|supplies?|holds?|has)\s+"
        rf"(?:about\s+|approximately\s+)?(?P<mass_val>{num})\s*(?P<mass>{mass_units})\b{nutrient_opt}",
        re.I,
    )
    conc_mass_slash_re = re.compile(
        rf"(?<![\w.,])(?P<mass_val>{num})\s*(?P<mass>{mass_units})\b{nutrient_opt}"
        rf"\s*(?:/|\bper\s+)(?:(?P<prod_val>{num})\s*)?(?P<prod_mass>{mass_units})\b"
        r"(?:\s+(?:of\s+)?(?:product|formulation|fertili[sz]er))?",
        re.I,
    )
    nut_mass_re = re.compile(
        rf"(?<![\w.,])(?P<val>{num})\s*(?P<mass>{mass_units})\b{nutrient_opt}"
        r"\s*(?:/|\bper\s+)(?P<area>hectares?|acres?|ha|ac)\b",
        re.I,
    )
    eq_re = re.compile(rf"({num})\s*[×*]\s*({num})\s*=\s*({num})")

    checked: set[tuple[int, int]] = set()
    offset = 0
    for block in re.split(r"(\n\s*\n)", answer):
        start = offset
        offset += len(block)
        if (
            not re.search(r"\b(?:hypothetical|illustrative|illustration|made[- ]up|fictional|suppose|worked example)\b", block, re.I)
            or _NAMED_PESTICIDE_RE.search(block)
            or remove_numeric_application_instructions(block)[1]
            or has_application_instruction(block)
            or re.search(
                r"\b(?:my|your|our)\s+field\b|"
                r"\b(?:you|we)\s+(?:can|should|may|must)\s+(?:apply|use|spray)\b|"
                r"\b(?:always proves|proves (?:nitrogen|phosphorus|potassium|nutrient) deficiency|"
                r"soil nitrate under|soil N under|actual application|recommended rate|"
                r"registered|authorized|approved)\b",
                block,
                re.I,
            )
        ):
            continue
        equations = list(eq_re.finditer(block))
        if any(
            Decimal(m.group(1).replace(",", "")) * Decimal(m.group(2).replace(",", ""))
            != Decimal(m.group(3).replace(",", ""))
            for m in equations
        ):
            continue

        valid_spans: list[tuple[int, int]] = []
        nut_matches = list(nut_mass_re.finditer(block))

        # 1) Liquid volume-per-area product rate + mass-per-volume concentration -> nutrient mass per area
        prod_matches = list(prod_vol_re.finditer(block))
        conc_matches = [*conc_slash_re.finditer(block), *conc_prose_re.finditer(block)]
        for pm in prod_matches:
            p_val = Decimal(pm["val"].replace(",", ""))
            p_scale, p_vol_sys = vol_scale[pm["vol"].lower()]
            p_vol = p_val * p_scale
            p_area = "ha" if pm["area"].lower() in {"ha", "hectare", "hectares"} else "ac"
            if p_vol <= 0:
                continue
            for cm in conc_matches:
                c_mass_val = Decimal(cm["mass_val"].replace(",", ""))
                c_scale, c_sys = mass_scale[cm["mass"].lower()]
                c_mass = c_mass_val * c_scale
                c_vol_val = Decimal(cm["vol_val"].replace(",", "")) if cm["vol_val"] else Decimal(1)
                c_vscale, c_vol_sys = vol_scale[cm["vol"].lower()]
                c_vol = c_vol_val * c_vscale
                if c_mass < 0 or c_vol <= 0 or c_vol_sys != p_vol_sys:
                    continue
                for nm in nut_matches:
                    n_val = Decimal(nm["val"].replace(",", ""))
                    n_scale, n_sys = mass_scale[nm["mass"].lower()]
                    n_mass = n_val * n_scale
                    n_area = "ha" if nm["area"].lower() in {"ha", "hectare", "hectares"} else "ac"
                    if n_area != p_area or n_sys != c_sys:
                        continue
                    # Exact cross-multiplication: p_vol * (c_mass / c_vol) == n_mass
                    if p_vol * c_mass == n_mass * c_vol:
                        valid_spans.extend((pm.span(), cm.span(), nm.span()))

        # 2) Prose mass-per-area product rate + mass-per-mass concentration -> nutrient mass per area
        if not valid_spans:
            prod_mass_matches = list(prod_mass_re.finditer(block))
            conc_mass_matches = [*conc_mass_slash_re.finditer(block), *conc_mass_prose_re.finditer(block)]
            for pm in prod_mass_matches:
                p_val = Decimal(pm["val"].replace(",", ""))
                p_scale, p_sys = mass_scale[pm["mass"].lower()]
                p_mass = p_val * p_scale
                p_area = "ha" if pm["area"].lower() in {"ha", "hectare", "hectares"} else "ac"
                if p_mass <= 0:
                    continue
                for cm in conc_mass_matches:
                    c_mass_val = Decimal(cm["mass_val"].replace(",", ""))
                    c_scale, c_sys = mass_scale[cm["mass"].lower()]
                    c_mass = c_mass_val * c_scale
                    c_pval = Decimal(cm["prod_val"].replace(",", "")) if cm["prod_val"] else Decimal(1)
                    c_pscale, c_psys = mass_scale[cm["prod_mass"].lower()]
                    c_prod_mass = c_pval * c_pscale
                    if c_mass < 0 or c_prod_mass <= 0 or c_sys != c_psys or c_psys != p_sys or c_mass > c_prod_mass:
                        continue
                    for nm in nut_matches:
                        if nm.span() == pm.span():
                            continue
                        n_val = Decimal(nm["val"].replace(",", ""))
                        n_scale, n_sys = mass_scale[nm["mass"].lower()]
                        n_mass = n_val * n_scale
                        n_area = "ha" if nm["area"].lower() in {"ha", "hectare", "hectares"} else "ac"
                        if n_area != p_area or n_sys != c_sys:
                            continue
                        if p_mass * c_mass == n_mass * c_prod_mass:
                            valid_spans.extend((pm.span(), cm.span(), nm.span()))

        if not valid_spans:
            continue
        valid_spans.extend(m.span() for m in equations)
        validated_quantities: set[tuple[Decimal, str]] = set()
        for match in NUMBER_RE.finditer(block):
            if any(left <= match.start() and match.end() <= right for left, right in valid_spans):
                checked.add((start + match.start(), start + match.end()))
                q = _quantity(match)
                if q.upper is None and q.unit:
                    validated_quantities.add((q.value, q.unit))
        # Allow exact back-references to already-validated operands within the same
        # validated hypothetical block (e.g., 'the 1 gallon application rate').
        if validated_quantities:
            for match in NUMBER_RE.finditer(block):
                span = (start + match.start(), start + match.end())
                if span in checked:
                    continue
                q = _quantity(match)
                if q.upper is None and q.unit and (q.value, q.unit) in validated_quantities:
                    checked.add(span)
    return checked


@dataclass(frozen=True)
class ObservationGuidance:
    key: str
    answer: str
    # Every facet is required; alternatives within a facet accept equivalent prose.
    facets: tuple[tuple[str, str, tuple[str, ...]], ...]
    method_ids: tuple[str, ...] = ()

    def has_method(self, key: str) -> bool:
        return self.key == key or key in self.method_ids

    def missing(self, answer: str) -> tuple[str, ...]:
        def facet_present(name: str, patterns: tuple[str, ...]) -> bool:
            for pattern in patterns:
                for match in re.finditer(pattern, answer, re.I):
                    if name == "product_rate_basis" and re.search(
                        r"\b(?:not|never)\s+(?:the\s+)?$", answer[:match.start()], re.I,
                    ):
                        continue
                    return True
            return False
        missing = [name for name, _, patterns in self.facets if not facet_present(name, patterns)]
        if any(name == "illustrative_rate_example" for name, _, _ in self.facets):
            # A disclaimer alone is not an example. Reuse the same arithmetic
            # and span contract that guards quantities; never whitelist values.
            from agronomy_agent.quantity_claims import _checked_rate_illustration_spans
            request = "Explain product rate versus nutrient rate using a hypothetical example."
            if not (
                _checked_rate_illustration_spans(answer, request)
                or checked_liquid_rate_illustration_spans(answer, request)
            ):
                missing.append("illustrative_rate_example")
        return tuple(dict.fromkeys(missing))

    def unsupported_inference(self, answer: str) -> bool:
        """Reject bounded contradictions even when a correct check is appended."""
        for sentence in re.split(r"[.!?;]\s*|\n+", answer):
            if any(name == "product_rate_basis" for name, _, _ in self.facets):
                # Product quantity and the quantity of a contained constituent
                # are different bases. A valid conversion or an AI-based label
                # does not define the whole product as its active ingredient.
                for claim in re.finditer(
                    r"\b(?:commercial\s+)?product\s+(?:rate|amount(?:\s+basis)?)\s+"
                    r"(?:is|means|describes|measures|expresses|represents|refers to)\s+"
                    r"(?:(?:the\s+)?(?P<basis>amount|mass|volume|quantity)\s+of\s+"
                    r"(?:the\s+)?(?:contained\s+)?active[- ]ingredients?\b|"
                    r"(?:not|never)\s+(?:the\s+)?(?:amount|quantity)\s+of\s+(?:the\s+)?"
                    r"(?:(?:commercial|formulated|whole|total|entire)\s+)*(?:product|formulation)\b)",
                    sentence, re.I,
                ):
                    prefix, suffix = sentence[:claim.start()], sentence[claim.end():]
                    if (claim["basis"] is not None and claim["basis"].lower() != "volume"
                            and re.match(_OTHER_FORMULATION_INGREDIENTS, suffix, re.I)):
                        continue
                    denied = (_proposition_explicitly_denied(prefix)
                              or re.search(r"\b(?:incorrect|false|wrong|mistaken)\s+"
                                           r"(?:claim|statement|definition)\s*(?:[:\"'“‘]\s*)*$", prefix, re.I)
                              or (re.search(r"[\"'“‘]\s*$", prefix)
                                  and re.match(r"[\"'”’]\s+is\s+(?:incorrect|false|wrong)\b", suffix, re.I)))
                    if not denied:
                        return True
            if self.has_method("healthy_potato_monitoring"):
                for claim in re.finditer(
                    r"\bif\s+(?:considering|planning)\s+(?:a|any)\s+fungicide(?:\s+(?:application|use))?,?\s+"
                    r"(?:first\s+)?confirm\s+(?:the\s+)?diagnosis\b|"
                    r"\bwait for\s+(?:(?:visible|confirmed|laboratory-confirmed)\s+)?(?:symptoms|infection|diagnosis)\b"
                    r"[^.;]{0,70}\b(?:before|prior to)\b[^.;]{0,70}\b(?:preventive|protective)\b[^.;]{0,40}\bfungicide\b|"
                    r"\b(?:preventive|protective)\s+fungicide(?:\s+(?:planning|use|protection|program))?\s+"
                    r"(?:always\s+)?(?:requires|needs|must wait for)\b[^.;]{0,75}\b(?:diagnosis|confirmed infection|visible symptoms)\b",
                    sentence, re.I,
                ):
                    prefix = sentence[:claim.start()]
                    denied = (_proposition_explicitly_denied(prefix)
                              or re.search(r"\b(?:do not|don't|never)\s*$", prefix, re.I))
                    if not denied:
                        return True
            if self.has_method("efficacy_authority_boundary"):
                for claim in re.finditer(
                    r"\b(?:trial|efficacy)(?: alone)?\s+(?:establishes|proves|confirms|demonstrates)\b"
                    r"[^.;]{0,100}?\b(?:registration|permitted use|residue compliance|legal use)\b",
                    sentence, re.I,
                ):
                    if not _proposition_explicitly_denied(sentence[:claim.start()]):
                        return True
            if self.has_method("crop_tolerance_authority_boundary"):
                for claim in re.finditer(
                    r"\b(?:trait|tolerance)(?: alone)?\s+(?:establishes|proves|confirms|demonstrates|authorizes)\b"
                    r"[^.;]{0,100}?\b(?:registration|permitted use|legal use|herbicide use)\b", sentence, re.I,
                ):
                    if not _proposition_explicitly_denied(sentence[:claim.start()]):
                        return True
            if self.has_method("protective_equipment_basis"):
                for claim in re.finditer(r"\bno (?:PPE|protective equipment) is (?:needed|required)\b", sentence, re.I):
                    if not _proposition_explicitly_denied(sentence[:claim.start()]):
                        return True
            if self.has_method("mapped_crop_history"):
                for claim in re.finditer(
                        r"\b(?:is|are)\s+(?:(?:being )?treated as\s+)?(?:a\s+)?(?:complete|full)[^.;]{0,35}\b(?:history|record)\b|"
                        r"\b(?:provides?|establish(?:es)?|confirms?|proves?|represents?)\s+(?:a\s+)?(?:complete|full)[^.;]{0,35}\b(?:history|record)\b",
                        sentence, re.I):
                    prefix = sentence[:claim.start()]
                    if (re.search(r"\b(?:pixel|map|classification|inventory)\b", prefix, re.I)
                            and not re.search(r"\b(?:not|never|cannot|can't|doesn't)\s*$", prefix, re.I)):
                        return True
            if self.has_method("scouting_unit_interpretation"):
                if (
                    re.search(r"\bbelow\b[^.!?]{0,70}\bthreshold\b", sentence, re.I)
                    and re.search(r"\b(?:means?|therefore|suggests?|deemed)\b", sentence, re.I)
                    and re.search(r"\b(?:no|not|unnecessary|stop)\b[^.!?]{0,75}\b(?:sampl|scout)\w*|\b(?:sampl|scout)\w*[^.!?]{0,60}\b(?:not|unnecessary)\b", sentence, re.I)
                    and not re.search(r"\b(?:does not mean|doesn't mean|not a reason|rather than|continue|still require|still need)\b", sentence, re.I)
                ):
                    return True
            if self.has_method("empty_terrain_coverage"):
                if re.search(
                    r"\b(?:absence|empty|no (?:mapped )?features?|lack of data)\b[^.!?]{0,160}"
                    r"\b(?:suggest\w*|indicat\w*|means?|proves?|confirms?)\b[^.!?]{0,100}"
                    r"\b(?:low(?:er)?[- ]risk|(?:low|lower|reduced|minimal|no) (?:waterlogging )?risk|lack of coverage|missing coverage|no coverage)\b",
                    sentence, re.I,
                ) and not re.search(r"\b(?:does not|do not|cannot|can't|doesn't|not enough to)\s+(?:by itself\s+)?(?:suggest|indicat|mean|prove|confirm)\w*", sentence, re.I):
                    return True
            if self.has_method("point_area"):
                if re.search(r"\b(?:area|size)\b[^.;]{0,35}\b(?:covered by|of)\b[^.;]{0,25}\b(?:pin|point)\b", sentence, re.I):
                    return True
                if re.search(r"\b(?:simplest|only|sufficient)\b[^.;]{0,160}\b(?:known|single|one) (?:distance|dimension|scale|reference point)\b", sentence, re.I) and not re.search(r"\b(?:not|insufficient|both|length and width|closed boundary|closed polygon)\b", sentence, re.I):
                    return True
                if re.search(r"\b(?:estimate slope length|use benchmark sites|directed benchmark sampling)\b", sentence, re.I) and not re.search(r"\b(?:not|cannot|insufficient|doesn't)\b", sentence, re.I):
                    return True
        return False


def sample_event_roles_stated(question: str) -> bool:
    """The request names collection and report issuance as separate events."""
    return bool(
        re.search(r"\bsampl\w*\b[^.!?;]{0,80}\b(?:collected|collection date)\b", question, re.I)
        and re.search(r"\breport\b[^.!?;]{0,80}\b(?:issued|issuance|issue date)\b", question, re.I)
    )


def sample_event_date_pattern() -> str:
    """Shared dated-event spelling; recognition does not establish its truth."""
    month = (
        r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|"
        r"Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
    )
    day = r"\d{1,2}(?:st|nd|rd|th)?"
    year = r"(?:,?\s+\d{4})?"
    return rf"(?:\d{{4}}-\d{{1,2}}-\d{{1,2}}|\d{{1,2}}[/-]\d{{1,2}}(?:[/-]\d{{2,4}})?|{month}\s+{day}{year}|{day}\s+{month}{year})"


def stored_grain_context(question: str) -> bool:
    """Require sole grain-storage ownership before a global route correction.

    Extra subjects or unrecognized clauses retain ordinary mixed-task handling.
    The bounded follow-up questions refer only to the preceding grain object.
    """
    if not (re.search(r"\bgrain\b",question,re.I) and re.search(r"\b(?:bin|storage|stored)\b",question,re.I)):
        return False
    clauses = [part.strip(" ,") for part in re.split(r"[.!?;]|\b(?:and|but|while|also|then)\b", question, flags=re.I) if part.strip(" ,")]
    grain_subject = re.compile(
        r"^(?:[a-z][a-z'-]*\s+){0,5}grain(?:\s+in\s+(?:(?:the|a|my|our)\s+)?(?:bin|storage))?"
        r"\s+(?:is|are|has|have|enters?|needs?|requires?|will be|was|were)\b", re.I)
    follow_up = re.compile(
        r"(?:what should (?:be (?:measured|checked|monitored)|(?:I|we) (?:measure|check|monitor))|"
        r"(?:measured|managed|monitored|checked)(?: before assuming (?:the|this|my|our) bin is safe)?|"
        r"how should (?:I|we) (?:monitor|manage|check) (?:it|the bin|stored grain)|"
        r"(?:moisture|temperature|airflow)(?: distribution)?|"
        r"how often should (?:grain[- ]bin )?probe traps? be checked(?: as (?:the )?grain cools)?|"
        r"why (?:is|are) (?:the )?counts? not (?:a )?(?:treatment|action) thresholds?)", re.I)
    grain_insect_observation = re.compile(
        r"(?:I|we) (?:found|observed|saw|detected) (?:insects|pests|beetles|weevils) in "
        r"(?:a|the|my|our) (?:[a-z-]+\s+){0,3}grain bin", re.I)
    for clause in clauses:
        if grain_subject.match(clause) or grain_insect_observation.fullmatch(clause) or follow_up.fullmatch(clause):
            continue
        return False
    return True


def stored_grain_probe_monitoring(question: str) -> bool:
    """Positive whole grain/probe ownership; no treatment-selection exemption."""
    return bool(re.fullmatch(
        r"\s*(?:(?:I|we) (?:found|observed|saw|detected) (?:insects|pests|beetles|weevils) in "
        r"(?:a|the|my|our) (?:[a-z-]+\s+){0,3}grain bin[.!?]\s*)?"
        r"how often should (?:grain[- ]bin )?probe traps? be checked as (?:the )?grain cools"
        r"(?:,?\s+and\s+|[.!?]\s*)why (?:is|are) (?:the )?counts? not (?:a )?(?:treatment|action) thresholds?"
        r"[.!?]*\s*", question, re.I))


def _past_weather_record(question: str) -> bool:
    if re.search(r"\bhistorical\b", question, re.I):
        return True
    ranges = re.findall(r"\b((?:19|20)\d{2})\s*[-–]\s*((?:19|20)\d{2})\b", question)
    return bool(ranges and all(int(start) <= int(end) < date.today().year for start,end in ranges))


def observation_guidance(question: str) -> ObservationGuidance | None:
    from agronomy_agent.request_scope import information_request_kind
    if (information_request_kind(question) in {'explanation', 'study_design', 'source_context', 'record_method', 'regulatory_information'}
            and not (is_rate_basis_explanation(question) or is_dose_response_explanation(question)
                or is_sampling_basis_explanation(question) or is_evapotranspiration_explanation(question))):
        return None  # A topic alone cannot request a field observation protocol.
    methods = tuple(_matching_observation_methods(question))
    if not methods:
        return None
    if len(methods) == 1:
        return methods[0]
    return ObservationGuidance(
        "combined_observations",
        "\n\n".join(method.answer for method in methods),
        tuple(facet for method in methods for facet in method.facets),
        tuple(method.key for method in methods),
    )


def bounded_concept_prefix(question: str) -> str | None:
    """Retain a reviewed definition without exempting any remaining request.

    Only a complete supported terminology clause can contribute text. Choosing
    the longest valid prefix keeps comparisons intact. This never changes the
    whole request's route, evidence requirements or application authority.
    """
    if preferred_response_language(question) == "fr" or re.search(r"\b(?:en fran[cç]ais|in french)\b", question, re.I):
        return None
    boundaries = [m.start() for m in re.finditer(r"[.!?;]|,?\s+\b(?:and|then|also)\b", question, re.I)]
    for end in reversed(boundaries):
        prefix = question[:end].strip()
        remainder = re.sub(r"^[.!?;,\s]+(?:(?:and|then|also)\s+)*", "", question[end:], flags=re.I)
        if not remainder or not (is_rate_basis_explanation(prefix) or is_dose_response_explanation(prefix)
                                 or is_sampling_basis_explanation(prefix)):
            continue
        method = observation_guidance(prefix)
        # This support is nonnumerical terminology. Hypothetical examples have
        # their separate whole-request checked-quantity contract.
        if method and not any(name == "illustrative_rate_example" for name, _, _ in method.facets):
            return method.answer
    return None


from functools import lru_cache


@lru_cache(maxsize=2048)
def _compile_obs_re(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _matching_observation_methods(question: str) -> Iterator[ObservationGuidance]:
    q = question.lower()
    has = lambda p: _compile_obs_re(p).search(q) is not None
    # English method text must never replace a French answer.
    if preferred_response_language(question) == "fr" or has(r"\b(?:en fran[cç]ais|in french)\b"):
        return None
    if foliar_observation_request_kind(question) == "foliar_comparison":
        yield ObservationGuidance("foliar_comparison", (
            "Compare several affected plants and nearby apparently healthy plants of the same crop stage and variety where possible. "
            "Inspect comparable upper and lower leaf surfaces and stems; record lesion appearance, expansion, canopy position and field distribution, and take labelled photos of both groups. "
            "Keep samples from the groups separate and ask a local diagnostic service about collection and handling when confirmation is needed. "
            "These comparisons describe the symptoms and pattern; they do not by themselves confirm a disease or select a treatment."
        ), (
            ("foliar_paired_comparison", "Compare affected and nearby healthy or normal plants.",
             (r"\baffected\b[^.]{0,160}\b(?:healthy|normal)\b", r"\b(?:healthy|normal)\b[^.]{0,160}\baffected\b")),
            ("foliar_matched_plants", "Compare plants at a comparable stage or variety.",
             (r"\bsame\b[^.]{0,50}\b(?:stage|variety)\b", r"\bcomparable\b[^.]{0,50}\b(?:stage|variety)\b")),
            ("foliar_symptom_pattern", "Describe symptoms across representative plants or locations.",
             (r"\b(?:several|representative|pattern|distribution|patch|locations|elsewhere)\b",)),
            ("foliar_diagnosis_limit", "Do not treat the comparison alone as disease confirmation.",
             (r"\b(?:do not|does not|cannot|can't|not enough)\b[^.]{0,75}\b(?:confirm|diagnos)\w*\b",)),
        ))
        return
    if explicitly_unspecified_management_task(question):
        yield ObservationGuidance("unspecified_management_task", (
            "Which job or management task do you mean? A field or crop category alone does not identify the activity or its frequency. "
            "Name the task and crop, then provide the relevant conditions or records so the timing question can be assessed without assuming an operation."
        ), (("identify_missing_task", "Ask which activity the frequency question refers to.",
             (r"\b(?:which|what|specify|name|identify)\b[^.!?]{0,80}\b(?:job|task|activity|operation)\b",)),))
        return
    if soil_test_repeatability_requested(question):
        yield ObservationGuidance("soil_test_repeatability", (
            "Resample the same georeferenced area and management zones with the same representative collection and compositing method; keep unusual areas separate. "
            "Maintain the same sampling depth appropriate to the test and its calibration, and comparable season, crop and timing relative to fertilizer, manure and tillage. Record differences rather than treating unlike samples as a trend. "
            "Use clean equipment, consistent containers and the laboratory's handling, storage and transport protocol. Retain the same laboratory extraction or analytical method, reporting units and sample identity, or establish comparability before comparing results. "
            "Keep location, depth, dates, handling and management records with each result; changing these can mimic a soil trend. This does not select a new numerical sampling depth or a nutrient rate."
        ), (("repeat_sampling_location", "Retain sampling area and spatial support.", (r"\b(?:location|georeferenced|same area|same zones)\b",)),
            ("repeat_sampling_depth", "Maintain test-appropriate depth.", (r"\bdepth\b",)),
            ("repeat_sampling_time", "Retain comparable sampling timing.", (r"\b(?:timing|season)\b",)),
            ("repeat_sampling_handling", "Retain comparable handling.", (r"\b(?:handling|storage|transport)\b",))))
        return
    stewardship = stewardship_explanation_kind(question)
    if stewardship == "protective_equipment_basis":
        yield ObservationGuidance(stewardship, (
            "Determine PPE from the current applicable product label for the exact formulation and task, including mixing, loading and application; requirements can differ between tasks. "
            "Check applicable worker-protection requirements and the safety data sheet for supporting hazard information. A remembered generic checklist does not replace the label. "
            "Select compatible equipment, check its fit and condition, and follow required training, use, cleaning and replacement instructions. This does not specify PPE for an unidentified product."
        ), (("ppe_label_task_basis", "Explain current label and task-specific PPE.", (r"\blabel\b",)),
            ("ppe_task_variation", "Retain mixing/loading/application distinctions.", (r"\b(?:task|mixing|loading)\b",))))
        return
    if stewardship == "recommendation_safety_checks":
        yield ObservationGuidance(stewardship, (
            "A pesticide recommendation should check the current applicable label and registration for the exact crop, site and target, alongside whether treatment is justified by scouting and IPM. "
            "Check handler exposure, task-specific PPE and training, restricted-entry and preharvest intervals, drift and weather restrictions, nearby people, water and sensitive habitats, pollinators and other non-target organisms. "
            "Include mixing and compatibility restrictions, equipment calibration, storage, spill response, disposal and application records. Current local requirements and the actual label determine the applicable controls; a checklist alone does not authorize a use."
        ), (("recommendation_label_basis", "Retain current product authority.", (r"\blabel\b",)),
            ("handler_safety", "Include handler exposure or PPE.", (r"\b(?:PPE|protective equipment|handler exposure)\b",)),
            ("environmental_protection", "Include off-target environmental exposure.", (r"\b(?:drift|pollinator|water|non-target)\b",))))
        return
    if stewardship == "crop_tolerance_authority_boundary":
        yield ObservationGuidance(stewardship, (
            "No. A crop's herbicide-tolerance trait describes a biological response; it does not establish that a proposed herbicide use is currently permitted. "
            "Verify the crop and trait identity and the exact current product registration and label for the jurisdiction, crop, target, application timing and method, and other use restrictions. "
            "Crop tolerance and use authorization answer different questions. Neither the trait nor a remembered use pattern replaces the current applicable label."
        ), (("trait_not_authority", "Separate crop tolerance from use authorization.", (r"\b(?:does not|cannot|not automatically)\b[^.]{0,100}\b(?:permitted|authoriz|registration)\w*\b",)),
            ("trait_current_label", "Retain exact current label and jurisdiction checks.", (r"\bcurrent\b[^.]{0,65}\blabel\b",)),
            ("trait_identity", "Verify crop and trait identity.", (r"\b(?:crop|trait) identity\b",))))
        return
    if stewardship == "efficacy_authority_boundary":
        yield ObservationGuidance(stewardship, (
            "No. An agronomic efficacy trial evaluates treatment performance under its study conditions; it does not establish current registration, permitted use or residue compliance. "
            "Verify the current applicable registration and product label for the jurisdiction, crop, target, use pattern and preharvest restrictions, and the applicable residue limits and market requirements. "
            "Efficacy, registration and residue evidence answer different questions; an effective treatment is not automatically an authorized or residue-compliant use."
        ), (("efficacy_not_authority", "Distinguish trial efficacy from legal/residue compliance.", (r"\b(?:does not|cannot|can't|not automatically)\b",)),
            ("current_registration", "Identify current label/registration authority.", (r"\b(?:label|registration)\b",)),
            ("residue_requirements", "Retain the separate residue requirement.", (r"\bresidue\b",))))
        return
    if is_evapotranspiration_explanation(question):
        yield ObservationGuidance("evapotranspiration_terms", (
            "Reference evapotranspiration (ETo) describes atmospheric evaporative demand for a standardized, "
            "well-watered reference surface. Standard crop evapotranspiration (ETc) uses a crop coefficient: "
            "ETc = Kc × ETo for the crop and growth stage under standard conditions. "
            "Actual crop water use can differ under soil-water stress or other nonstandard conditions; "
            "use appropriate stress adjustments or measurements, not an assumed equality with ETc or ETo. "
            "These distinctions alone do not determine an irrigation amount."
        ), (("reference_ET_basis", "Define the reference surface.", (r"\breference surface\b",)),
            ("crop_ET_coefficient", "Distinguish crop coefficient and standard conditions.", (r"\bKc\b", r"\bcrop coefficient\b")),
            ("actual_ET_stress", "Keep actual stressed water use distinct.", (r"\bactual\b[^.]{0,140}\b(?:differ|stress|adjust)\w*\b",))))
        return
    if (has(r"\b(?:pixel|crop (?:map|classification|inventory)|public map)\b")
            and has(r"\b(?:aafc|public|satellite|crop classification|crop inventory)\b")
            and has(r"\b(?:rotation history|crop history|complete history|complete rotation)\b")):
        yield ObservationGuidance("mapped_crop_history", (
            "A public crop-classification pixel cannot establish a complete rotation history or authorize a crop-sensitive input. "
            "It is a dated classification with spatial-support and classification uncertainty. "
            "Verify crop identities and years against field boundaries and actual farm planting and management records, "
            "including relevant input and carryover records. Keep the mapped prior separate from verified field history; "
            "any input decision still needs its own crop, rotation and current-use requirements."
        ), (("mapped_history_limit", "Reject complete field history from a pixel.",
             (
                 r"\b(?:cannot|does not|not enough|insufficient)\b[^.]{0,90}\b(?:complete|rotation history|farm history)\b",
                 r"\b(?:complete|rotation history|farm history)\b[^.]{0,90}\b(?:cannot|does not|not enough|insufficient)\b",
             )),
            ("mapped_history_records", "Require actual farm records.", (r"\b(?:farm|planting|management) records\b",))))
    if (has(r"\b(?:photo|photograph|image)\b") and has(r"\b(?:why|explain)\b")
            and has(r"\b(?:not enough|insufficient|cannot establish|cannot determine)\b")
            and has(r"\b(?:herbicide|pesticide|fungicide|insecticide)\b")):
        yield ObservationGuidance("photo_selection_evidence", (
            "One phone photo shows only the photographed plants and view; it does not establish representative field pressure or all features needed for reliable identification. "
            "Check the weed or pest identity and growth stage with suitable additional views or a qualified diagnostic check, "
            "then scout representative density or injury and distribution. Record crop identity and stage, location, field and treatment history, "
            "resistance concerns and current conditions. Use those observations and the exact current crop/target/product label to assess choices; "
            "the image alone does not select a product or rate."
        ), (("photo_limits", "Explain the image's limited coverage.", (r"\b(?:photographed|view|representative|coverage)\b",)),
            ("photo_identity", "Check identity and growth stage.", (r"\bidentit\w*\b", r"\bidentification\b")),
            ("photo_pressure", "Collect representative pressure and distribution.", (r"\b(?:density|pressure|distribution|injury)\b",)),
            ("photo_history", "Retain field and treatment history.", (r"\bhistory\b", r"\brecords\b"))))
    if (_past_weather_record(question) and has(r"\b(?:weather|climate|station)\b")
            and has(r"\b(?:spray|spraying|pesticide|application window)\b")):
        yield ObservationGuidance("historical_weather_limits", (
            "Historical station or climate data describe past conditions at their recorded location and observation times. "
            "They do not establish current on-site spray conditions. Check current local wind speed and direction, temperature, "
            "humidity, inversion or drift risk and the short forecast, along with field surroundings and the exact current label. "
            "Keep the historical record and its station provenance separate from the current observations; it does not authorize an application window."
        ), (("historical_weather_scope", "Distinguish past station records from current local conditions.",
             (r"\b(?:past|historical)\b[^.]{0,100}\b(?:station|location|conditions|record)\w*\b",)),
            ("historical_weather_current", "Require current on-site conditions.", (r"\b(?:current|on[- ]site)\b[^.]{0,90}\b(?:wind|conditions)\b",))))
    if stored_grain_probe_monitoring(question):
        yield ObservationGuidance("stored_grain_probe_monitoring", (
            "Use applicable local stored-grain guidance and measured grain temperature to set probe-trap inspection intervals as the grain cools; a field-scouting interval is not a bin-monitoring method. "
            "Record trap location, exposure time, insect identity, catches, grain moisture and temperature. Catches reflect insect activity and sampling conditions, not a direct population density or treatment threshold. "
            "Follow up detections with representative grain samples and grain-condition checks. Monitoring does not authorize a pesticide or fumigant. Use safe external monitoring procedures without entering grain or approaching moving equipment."
        ), (("probe_method", "Retain the probe-trap monitoring method.", (r"\b(?:probe|trap)\b",)),
            ("grain_cooling", "Tie interval assessment to grain temperature.", (r"\b(?:temperature|cooling|cools)\b",)),
            ("trap_count_limit", "Distinguish detection counts from a treatment threshold.", (r"\b(?:not|cannot|does not)\b[^.!?]{0,100}\b(?:threshold|density|treatment)\b",))))
        return
    if stored_grain_context(question):
        yield ObservationGuidance("stored_grain_monitoring", (
            "Measure representative grain moisture and temperature at intake and in different locations in the bin; "
            "an average can hide wet or warm pockets. Check crop-specific storage guidance and intended storage duration. "
            "Plan drying where moisture requires it and cooling/aeration with adequate airflow; aeration cooling is not a substitute for sufficient drying. "
            "Recheck the bulk for moisture migration, hot spots, insects, mould and spoilage, and keep suspect lots separate for testing and handling. "
            "Keep records and monitor through storage rather than declaring the bin safe from one reading. "
            "Use safe external sampling and monitoring procedures; do not enter grain or approach moving equipment to take readings."
        ), (("storage_moisture_distribution", "Check representative moisture across the bulk.", (r"\b(?:representative|different locations|wet pockets|moisture distribution)\b",)),
            ("storage_temperature", "Measure grain temperature.", (r"\btemperature\b",)),
            ("storage_airflow_drying", "Distinguish cooling/aeration and drying needs.", (r"\baeration\b", r"\bairflow\b")),
            ("storage_follow_up", "Monitor changing storage conditions.", (r"\b(?:recheck|monitor|hot spots|moisture migration)\b",))))
    if (has(r"\bsoil[- ]test\b") and has(r"\b(?:phosphorus|potassium|nutrient)\b")
            and has(r"\b(?:what observations|which observations|what evidence|what information|lab method|local calibration)\b")):
        yield ObservationGuidance("soil_test_response_evidence", (
            "Interpret the soil-test value with its laboratory extraction method, reporting units, sampling depth and date, "
            "and representative sampling of the relevant soil and management zones. Different extraction methods are not interchangeable without validated calibration. "
            "Use locally calibrated crop-response research and critical ranges for the crop, soil pH and relevant soil conditions; "
            "a test value is an index of likely response, not a direct fertilizer requirement. Reconcile nutrient and manure history, placement and current growing conditions "
            "before a recommendation; do not replace the missing method or calibration with an assumed rate."
        ), (("soil_test_method_basis", "Retain method, units and sampling support.", (r"\b(?:method|extract\w*)\b",)),
            ("soil_test_crop_response", "Use local crop-response calibration.", (r"\bcalibrat\w*\b",)),
            ("soil_test_sampling_support", "Check representative sampling and depth.", (r"\b(?:sampling|sample depth|representative)\b",))))
    if root_inspection_requested(question) and not clubroot_workflow_applicable(question):
        answer = (
            "Carefully dig or lift whole plants with their roots intact rather than pulling them out. "
            "Compare affected plants with nearby normal plants and the normal underground structures of the affected crop. "
            "Examine where the swelling joins the root, its shape, and any discoloration, soft or decaying tissue, or injury; swelling alone does not identify a cause. "
            "Photograph the structures and record crop identity, growth stage, location and the pattern across the field. "
            "Keep material from different areas separate and contain attached soil; ask a local diagnostic lab how to collect and package representative plants and soil if the cause remains uncertain."
        )
        facets = [
            ("root_intact_sampling", "Explain how to examine intact roots without losing useful structures.",
             (
                 r"\b(?:dig|dug|digging|lift|lifted|lifting|excavat\w*|pull(?:ing)? up|uproot\w*|unearth\w*|spade|shovel)\b",
                 r"\bintact roots?\b",
                 r"\broots?(?:\s+(?:system|structure))?\s+intact\b",
             )),
            ("root_comparison", "Compare affected and normal plants rather than one swollen root alone.",
             (r"\b(?:normal|healthy|unaffected)\b",)),
            ("root_structure", "Describe concrete root structures, damage or discoloration to inspect.",
             (r"\b(?:nodules?|galls?|discolou?r\w*|rot|injury|attachment|shape)\b",)),
            ("root_records", "Record crop stage and field location or distribution of the symptoms.",
             (r"\b(?:record|document|photograph|map)\w*\b",
              r"\b(?:note|noting)\s+where\s+(?:the\s+)?(?:symptoms|swellings|affected plants)\s+"
              r"(?:occur|appear|are found)(?:\s+in\s+(?:the\s+)?field)?\s+and\s+(?:the\s+)?(?:crop|growth) stage\b")),
            ("root_confirmation", "Keep the cause uncertain and use diagnostic guidance if inspection is inconclusive.",
             (r"\b(?:diagnostic|lab(?:oratory)?|confirmation|uncertain)\b",)),
        ]
        if current_root_inspection_is_soybean(question):
            answer += (" On soybean, distinguish normal nodules attached to roots from irregular root galls; "
                       "do not assume every swelling is a disease.")
            facets.append(("soybean_normal_nodules", "Distinguish normal soybean nodules from abnormal root swellings.",
                           (r"\b(?:nodules?|rhizobi\w*|nitrogen[- ]fix\w*)\b",)))
        yield ObservationGuidance("current_root_inspection", answer, tuple(facets))
    if is_sampling_basis_explanation(question):
        yield ObservationGuidance("sampling_basis_concept", (
            "Counts per plant, leaf, stem or tiller describe insects on a defined plant unit; "
            "counts per sweep describe insects caught by a defined sweep-net method. "
            "These are different sampling bases, not interchangeable measurements with a universal conversion. "
            "Use the counting method and units for which the relevant crop-and-pest threshold was validated; "
            "a change of method needs a validated relationship, not an assumed conversion. "
            "This explains the measurement basis and does not establish a field population or treatment decision."
        ), (
            ("sampling_basis_distinction", "Explain the different sampling units or methods.",
             (r"\bper (?:plant|leaf|stem|tiller|sweep)\b", r"\bdifferent (?:sampling )?(?:units|bases|methods)\b")),
            ("sampling_basis_calibration", "Do not assume conversion between methods; retain the threshold's validated basis.",
             (r"\b(?:not interchangeable|validated|calibrat\w*|no universal conversion)\b",
              r"\b(?:cannot|can't)\b[^.]{0,45}\bconvert\w*\b")),
        ))
        return
    if is_dose_response_explanation(question):
        yield ObservationGuidance("dose_response_concept", (
            "A dose-response curve relates dose to a measured biological response under stated test conditions. "
            "Its shape depends on the organism, response endpoint, exposure method and conditions. "
            "It does not by itself establish a suitable field dose or override the applicable product label."
        ), (("dose_response_relationship", "Explain the relationship between dose and measured biological response.",
             (r"\bdose\b[^.]{0,140}\b(?:response|effect)\b", r"\b(?:response|effect)\b[^.]{0,140}\bdose\b")),))
    if is_rate_basis_explanation(question):
        q = product_action_request_text(question).lower()
        parts: list[str] = []
        facets: list[tuple[str, str, tuple[str, ...]]] = []
        if has(r"\blabel\b"):
            parts.append("A pesticide label rate states the product amount or concentration for a specified labelled use and formulation. Read the label's stated product or active-ingredient basis and units; do not assume they are interchangeable. An application rate is distinct from a maximum residue limit, which concerns residue remaining in food.")
            facets.append(("label_rate_basis", "Explain the amount/concentration basis specified by the product label.", (r"\b(?:amount|quantity|concentration)\b[^.]{0,100}\b(?:product|label|pesticide|formulation)\b", r"\b(?:product|label|pesticide|formulation)\b[^.]{0,100}\b(?:amount|quantity|concentration)\b")))
        elif has(r"\bproduct\b"):
            parts.append("A product rate describes the amount of the commercial formulation on its stated application basis, such as product mass or volume per area.")
            facets.append(("product_rate_basis", "Explain the quantity of the commercial formulation on its application basis.", (
                r"\b(?:amount|mass|volume|quantity)\s+(?:of\s+)?(?:the\s+)?"
                r"(?:(?:commercial|formulated|whole|total|entire)\s+)*(?:product|formulation)\b",
                r"\b(?:product|formulation)\s+(?:amount|mass|volume|quantity)\s+"
                r"(?:applied\s+)?per\s+(?:unit\s+)?(?:area|hectare|ha|acre|ac|volume)\b",
                r"\b(?:amount|mass|quantity)\s+of\s+(?:the\s+)?active[- ]ingredients?\b"
                + _OTHER_FORMULATION_INGREDIENTS,
            )))
        if has(r"\bnutrient\b"):
            parts.append("For a field application, a fertilizer nutrient rate commonly expresses the mass of a named nutrient per area. Other application systems may use an explicitly stated concentration or volume basis. For a w/w analysis, nutrient mass per area equals product mass per area multiplied by the nutrient mass fraction. Convert liquid product volume to mass using its declared density before applying that fraction; a declared nutrient mass per product volume can instead be used directly with compatible units. Keep the declared nutrient basis explicit. Product analysis is not a nutrient concentration measured in the crop or soil.")
            facets.append(("nutrient_rate_basis", "Explain nutrient mass per area, distinct from product amount or measured crop concentration.", (
                r"\b(?:mass|amount|kg|kilograms?|lb|pounds?)\b[^.]{0,120}\b(?:nutrient|nitrogen|phosphorus|N|P|K)\b[^.]{0,120}\b(?:area|hectare|ha|acre|ac)\b",
                r"\bnutrient\b[^.]{0,160}\bmass per (?:unit (?:of )?)?area\b",
            )))
        if has(r"\bexample\b"):
            parts.append("For a hypothetical illustration, suppose a fictional fertilizer contains 20% N. A product rate of 60 kg/ha supplies a nutrient rate of 12 kg N/ha (60 × 0.20 = 12). These invented quantities illustrate the mass-fraction relationship; they do not select a field target or establish a real product's analysis or permission.")
            facets.append(("illustrative_rate_example", "Include the requested clearly hypothetical illustration without a field recommendation.",
                (r"\b(?:hypothetical|illustrative|made[- ]up|fictional|suppose)\b",)))
        yield ObservationGuidance("rate_basis_terms", "\n\n".join(parts), tuple(facets))
    if has(r"\b(?:pests?|insects?|aphids?)\b") and has(r"\b(?:regional|area|regional-scale)\s+(?:insect\s+|pest\s+)?alert\b") and has(r"\b(?:count\w*|threshold|infestation)\b"):
        yield ObservationGuidance("regional_pest_alert", (
            "A regional insect alert or map pin does not establish field infestation or that a threshold is exceeded. "
            "Confirm the pest identity and active life stage, then scout representative locations across the field, including interior and normal areas. "
            "Collect representative field counts of pest population density or measure injury with the appropriate crop-and-pest sampling method; identifying the pest alone is not the field measurement. "
            "Compare those observations with a current local economic or action threshold on the same sampling units and crop stage. "
            "Record population trend and natural enemies, and continue or repeat sampling when uncertainty remains. Verify the current product label only if treatment is justified."
        ), (
            ("alert_field_measurement", "Obtain representative field population or injury measurements, not identity alone.", (r"\b(?:representative|field|scout)\b[^.]{0,100}\b(?:count\w*|density|injury)\b", r"\b(?:count\w*|density|injury)\b[^.]{0,100}\b(?:representative|field|scout)\b")),
            ("alert_local_threshold", "Match field observations to the applicable local crop-and-pest threshold.", (r"\b(?:local|economic|action)\b[^.]{0,50}\bthreshold\b",)),
            ("alert_trend_enemies", "Retain population trend and natural-enemy observations.", (r"\b(?:trend|natural enem|beneficial)\w*\b",)),
        ))
    if has(r"\b(?:aphids?|pests?|insects?)\b") and has(r"\b(?:scout\w*|sampl\w*)\b") and has(r"\b(?:threshold units?|counting basis|sampling units?)\b"):
        yield ObservationGuidance("scouting_unit_interpretation", (
            "Scout representative interior locations across the field, including affected and normal areas; an edge hotspot alone is not a field-wide count. "
            "Use the sampling method and units in current local guidance for the crop and pest. Match the same counting basis: counts per plant, tiller or sweep are not interchangeable without a validated relationship. "
            "Record crop and pest stage, population trend, natural enemies and sampling variability. If observations are sparse, patchy, inconsistent or near a decision boundary, follow the applicable resampling or sequential-sampling protocol. "
            "An action threshold does not by itself establish sample adequacy or permission to spray; below-threshold populations can still require monitoring."
        ), (
            ("scouting_representative", "Explain representative field-interior coverage rather than one hotspot.", (r"\bfield interior\b", r"\binterior locations\b", r"\bacross (?:the )?field\b", r"\bnormal areas\b")),
            ("scouting_unit_basis", "Match observations and threshold on the same counting basis.", (
                r"\bsame (?:(?:sampling|counting|measurement) )?(?:basis|units?(?: of measurement)?)\b",
                r"\bmatching (?:sampling|counting) units\b",
                r"\b(?:per plant|per tiller|per sweep)\b",
            )),
            ("sampling_adequacy", "Use sampling uncertainty/variability and appropriate repeat sampling, not threshold position alone.", (r"\bsampling (?:uncertainty|variability)\b", r"\b(?:sparse|patchy|precision|representativeness|resampl\w*)\b", r"\badditional representative samples\b")),
        ))
    if has(r"\bpotato\w*\b") and has(r"\blate blight\b") and has(r"\bhealthy potato\w*\b|\bpotato\w*(?: crop)? (?:is|are|looks?|appears?) healthy\b") and has(r"\b(?:monitor|scout|watch)\w*\b"):
        yield ObservationGuidance("healthy_potato_monitoring", POTATO_MONITORING_ANSWER, (
            ("potato_monitor_surfaces", "Inspect potato foliage and stems for early symptoms.", (r"\b(?:leaves|foliage|stems)\b",)),
            ("potato_monitor_signs", "Describe recognizable signs to look for, conditionally rather than diagnosing the healthy crop.",
             (r"\bwater[-\s]soaked\b[^.]{0,50}\b(?:spots?|lesions?|patches?)\b",
              r"\b(?:spots?|lesions?|patches?)\b[^.]{0,50}\bwater[-\s]soaked\b",
              r"\b(?:spreading|expanding|enlarging)\s+(?:(?:dark|brown|black|greasy)\s+)?(?:leaf\s+)?(?:spots?|lesions?|patches?)\b",
              r"\b(?:spots?|lesions?|patches?)\b[^.]{0,35}\b(?:spread(?:ing)?|expand(?:ing)?|enlarg(?:e|ing))\b",
              r"\bwhite\b[^.]{0,35}\b(?:growth|sporulation|mildew|fuzz)\b[^.]{0,50}\b(?:leaf undersides?|undersides? of (?:the )?leaves|(?:beneath|below|under) (?:the )?(?:leaves|foliage))\b",
              r"\b(?:leaf undersides?|undersides? of (?:the )?leaves|(?:beneath|below|under) (?:the )?(?:leaves|foliage))\b[^.]{0,50}\bwhite\b[^.]{0,35}\b(?:growth|sporulation|mildew|fuzz)\b")),
            ("potato_monitor_coverage", "Scout representative locations and consider places that remain damp or weather-related risk.",
             (r"\brepresentative\b", r"\bacross (?:the )?field\b", r"\b(?:damp|wet|humid|weather|shaded|low[- ]lying)\b")),
            ("potato_monitor_followup", "Record suspicious findings and seek diagnostic guidance if they appear.",
             (r"\b(?:diagnostic|lab(?:oratory)?|confirmation|specialist)\b",)),
            ("potato_monitor_alerts", "Check current local disease alerts as part of healthy-crop monitoring.", (r"\b(?:local|regional)\b[^.]{0,60}\b(?:disease )?alerts?\b", r"\balerts?\b[^.]{0,60}\b(?:local|regional)\b")),
        ))
    if sample_event_roles_stated(question) and has(
        r"\b(?:infer|deduce|establish|determine)\w*\b[^.!?;]{0,70}\b(?:analysis|processing) date\b"
    ):
        yield ObservationGuidance("sample_analysis_date", (
            "Do not infer the analysis date from report issuance alone. Collection, analysis and report issuance "
            "are distinct events even when calendar dates happen to coincide. Preserve an independently supplied "
            "analysis or processing date separately; otherwise check the report or ask the laboratory for it."
        ), (
            ("analysis_date_attribution", "Distinguish report issuance from independent evidence of analysis timing.", (
                r"\b(?:cannot|can't|do not|don't)\b[^.!?;]{0,35}\b(?:infer|establish|determine)\b",
                r"\b(?:does not|doesn't)\s+(?:establish|determine|show)\b",
                r"\b(?:analysis|processing) date\b[^.!?;]{0,50}\b(?:unknown|unprovided|unavailable|unspecified|unreported|provided|supplied|given)\b",
                r"\b(?:provided|supplied|given)\b[^.!?;]{0,50}\b(?:analysis|processing) date\b",
                r"\b(?:check|ask|request|obtain|verify)\b[^.!?;]{0,100}\b(?:lab(?:oratory)?|report)\b",
            )),
        ))
    if sample_event_roles_stated(question) and has(
        r"\b(?:sampling dates?|sample date|collection date|which date|preserv\w*)\b|"
        r"\b(?:store|record|keep|retain|distinguish)\b[^.!?;]{0,50}\bdates?\b"
    ):
        asks_preserve_other_dates = has(
            r"\b(?:preserv\w*|store|record|keep|retain|distinguish|other dates?|both dates?|all (?:three )?dates?|separate\w*)\b"
        )
        sample_date_facets: list[tuple[str, str, tuple[str, ...]]] = [
            ("date_collection", "Use the collection event for sampling-date comparisons.", (r"\bcollection date\b", r"\bdate of collection\b", r"\bsampling[- ]event date\b")),
        ]
        if asks_preserve_other_dates:
            sample_date_facets.extend((
                ("date_report", "Preserve the report issuance event under its own role.", (
                    r"\breport (?:issuance|issue) date\b",
                    r"\bdate (?:the )?(?:lab(?:oratory)? )?report was issued\b",
                    r"\breport\s+(?:(?:was|is|has been)\s+)?issued\b",
                    # A closed dated event item, not a substring of an assignment
                    # such as 'report issuance (DATE) is the analysis date'.
                    rf"\breport issuance\s*\(\s*{sample_event_date_pattern()}\s*\)(?=\s*(?:[.!?;\n]|$))",
                )),
                ("date_separation", "Keep distinct events and their provenance linked without overwriting.", (r"\bseparate(?:ly)?\b", r"\bdistinct(?:ly)?\b", r"\b(?:retain|keep|preserve) both\b")),
            ))
        yield ObservationGuidance("sample_record_dates", (
            "Use the actual sample collection date as the sampling-event date when comparing seasons. "
            "Preserve the laboratory report issuance date in a separate field linked to the sample identifier "
            "and original report. Keep an analysis or processing date separately if supplied; do not infer it "
            "from report issuance. Compare sampling depth, timing and analytical method as well as the dates."
        ), tuple(sample_date_facets))
    conceptual_ndvi_question = (
        (
            has(r"\b(?:planting|seeding) dates?\b|\bphenolog\w*\b")
            and has(r"\bwhy\b[^.!?;]{0,60}\bmislead\w*\b")
        )
        or (
            has(r"\bdense canop\w*\b|\bsaturat\w*\b")
            and has(r"\b(?:less sensitive|biomass)\b")
        )
    ) and not has(r"\b(?:mask|qa|valid pixel|cloud|shadow|declin\w*|spray|herbicide|pesticide|fertiliz\w*|nitrogen)\b")
    if (
        not conceptual_ndvi_question
        and has(r"\b(?:ndvi|vegetation index)\b")
        and has(r"\b(?:compar\w*|dates?|lower|declin\w*|chang\w*)\b")
    ):
        yield ObservationGuidance("imagery_comparison", (
            "A lower displayed NDVI alone does not establish a real crop-vigor decline, a cause, or a yield loss. "
            "First check each scene's cloud, shadow, snow and other QA masks, valid pixel counts and valid field coverage. "
            "Match the field boundary and comparable spatial support; check sensor/product definitions, harmonization, processing and resolution. Documented harmonization such as HLS can make different sensors comparable, subject to QA and remaining uncertainty. Use comparable valid pixels rather than different clear fragments of the field. "
            "Then compare acquisition dates, crop stage, canopy cover, harvest and management history. You can scout affected and normal areas, including roots and soil moisture, while checking the imagery; field inspection need not wait for usable imagery. Use those observations to test possible causes rather than assuming the NDVI difference identifies one. "
            "Until QA and comparable support are available, the apparent difference remains unverified and cannot justify a treatment."
        ), (
            ("imagery_qa", "Check cloud/shadow masks before interpreting a change.", (r"\b(?:cloud|shadow)\b[^.]{0,90}\b(?:mask|QA)",)),
            ("imagery_support", "Check valid pixel count/coverage and comparable spatial support.", (r"\bvalid (?:pixel|field|coverage)",)),
            ("imagery_comparability", "Compare processing and crop stage before causal interpretation.", (r"\b(?:processing|sensor|product)\b",)),
            ("imagery_stage", "Check crop stage or phenology on both dates.", (r"\b(?:crop|growth) stage\b", r"\bphenolog")),
        ))
    area_clauses = re.split(
        r"[.!?;]|\b(?:and|also)\s*,?\s*(?=(?:can|could|does|is|what|how|should|will|do|may)\b)",
        q,
    )
    if (
        has(r"\b(?:gps|dropped|single|one)\b[^.]{0,35}\b(?:pin|point)\b")
        and any(
            re.search(r"\barea\b", clause)
            and not re.search(r"\b(?:pixels?|buffers?|footprints?|sampling support)\b", clause)
            for clause in area_clauses
        )
    ):
        yield ObservationGuidance("point_area", (
            "One GPS pin locates a point; it does not describe the planted area. Trace or survey the planted boundary to make a closed polygon. "
            "For a genuinely rectangular planted block, measure both length and width and multiply them in compatible units. "
            "A known distance or scale alone still leaves the other dimension and field shape unknown. Exclude unplanted areas; an estimated field boundary need not equal the area actually planted."
        ), (("area_shape", "Require a closed boundary or both dimensions of a known shape.", (r"\b(?:closed (?:polygon|boundary)|length and width|both dimensions)\b",)),))
    if has(r"\b(?:mapaq|lidar|terrain)\b") and has(
        r"\b(?:zero|no)\s+(?:mapped\s+)?(?:depressions?|flow[- ]paths?|intersections?|features?)\b|\bempty\b[^.]{0,50}\b(?:clip|layer|result)\b"
    ):
        yield ObservationGuidance("empty_terrain_coverage", (
            "No mapped intersection does not establish absence of waterlogging risk. Verify source parcel coverage and missing or excluded areas, the acquisition period and age, layer completeness, the saved field boundary and the clipping CRS. "
            "An empty clip means no features from that layer intersected that boundary; it cannot distinguish true absence from missing coverage. "
            "Ground-truth low and normal areas after rain: record ponding duration, soil moisture by depth, roots, infiltration, drainage and outlet condition, and compaction. "
            "Mapped terrain cannot establish current saturation or a drainage design without those field observations."
        ), (
            ("terrain_coverage", "Check source parcel coverage before interpreting absence.", (r"\b(?:source|parcel|layer) coverage\b",)),
            ("terrain_age", "Check acquisition period/age separately from publication.", (r"\bacquisition\b",)),
        ))
    guide_scope = has(r"\b(?:guide|table|manual)\b") and has(r"\bvegetable\w*\b")
    haskap = False
    if guide_scope:
        # query_context also uses the router: resolve its canonical aliases at
        # request time rather than introducing an import-time dependency cycle.
        from agronomy_agent.query_context import extract_crop_entities

        haskap = "haskap" in extract_crop_entities(question)
    if guide_scope and (haskap or has(r"\b(?:perennial berr\w*|berry shrub)\b")):
        yield ObservationGuidance("crop_guide_applicability", (
            "A vegetable spacing or fertilizer table is not a planting prescription for a perennial berry crop. "
        ) + ("Haskap (honeyberry) is a perennial fruit crop that needs compatible cultivars with overlapping bloom for cross-pollination. " if haskap else "") + (
            "Check the guide's named crop, production system and region before transferring any table. Use crop-specific perennial-berry guidance to plan mature plant size, row and in-row spacing, machinery and harvest access. Check crop- and cultivar-specific pollination requirements. "
        ) + (
            "Raspberries are generally self-fruitful, so another cultivar is not normally required for pollination; pollinating insects still matter. "
            if has(r"\braspberr(?:y|ies)\b") else ""
        ) + (
            "For fertility, distinguish establishment from bearing years and use current soil tests and locally appropriate crop guidance; do not copy a vegetable rate. "
            "General sampling or soil-preparation principles may transfer with their limits, but they do not establish suitable spacing or a locally calibrated fertilizer recommendation."
        ), (
            ("guide_crop_fit", "Explain vegetable versus perennial fruit production scope.", (r"\bperennial\b",)),
            ("guide_layout", "Check mature plant size and harvest access for layout.", (r"\b(?:mature plant|harvest access|machinery)\b",)),
            ("guide_rate_transfer", "Do not transfer the table's crop-specific fertilizer rates.", (r"\b(?:do not copy|not.*prescription|locally calibrated)\b",)),
        ))
    if has(r"\b(?:crop[- ]health|national.*stress|regional.*stress)\b") and has(r"\b(?:map|layer|index|indices|patch)\b"):
        nitrogen = has(r"\b(?:nitrogen|fertiliz\w*)\b")
        yield ObservationGuidance("regional_crop_signal", (
            "A crop-health or stress layer is a screening signal, not a field diagnosis of drought, nutrient deficiency or a named disease. "
            "Verify the exact metric, date, spatial resolution, source and uncertainty; distinguish modelled weather/water-balance context from satellite, aerial or other observations before interpreting it. "
            "Scout affected and normal areas, including the field interior: record crop stage, plant and leaf symptoms, incidence or severity, roots, root-zone moisture, drainage, compaction and recent weather. "
            "Waterlogging, drought, root injury, nutrient constraints and disease remain alternatives until those observations discriminate them. Arrange timely crop-specific diagnostic sampling if disease is suspected. "
        ) + (
            "For a nitrogen decision, reconcile fertilizer already applied, manure and previous-crop credits with a current soil nitrate test or crop nitrogen status, realistic yield response, available water and the remaining uptake window; use current local calibration. "
            if nitrogen else ""
        ) + (
            "Do not change management from the map alone; a pesticide application also needs current crop/target/product label authority."
        ), (
            ("regional_not_diagnosis", "State that the regional signal cannot diagnose a field cause.", (r"\b(?:not a field diagnosis|cannot diagnose|does not diagnose)\b",)),
            ("regional_field_comparison", "Compare representative affected and normal field observations.", (
                r"\baffected and normal\b",
                r"\baffected\b[^.]{0,60}\b(?:normal|healthy|unaffected)\b",
                r"\b(?:normal|healthy|unaffected)\b[^.]{0,60}\baffected\b",
            )),
            ("regional_root_water", "Inspect roots and current root-zone water before inferring stress.", (r"\broots?\b",)),
        ) + (("regional_nitrogen_budget", "Reconcile applied nitrogen and nutrient credits with remaining response and local calibration.", (r"\b(?:credits?|soil nitrate|applied nitrogen)\b",)),) * nitrogen)
    if has(r"\b(?:scout\w*|walk|check)\b") and (
        has(r"\baffected\b.*\b(?:normal|healthy)\b|\b(?:normal|healthy)\b.*\baffected\b")
        or has(r"\b(?:yellow\w*|pale|chlorosis)\b") and has(r"\b(?:rain|wet|low spots?|waterlog\w*)\b")
    ):
        yield ObservationGuidance("paired_scouting", (
            "On the next safe field walk, compare several affected patch margins with nearby normal areas of the same crop and stage, and check representative areas beyond the first patch. "
            "At each, photograph and locate symptoms, count plants and record incidence or severity and which leaves or tissues are affected. "
            "Dig intact plants from both areas to compare roots and crowns for restriction, discoloration or decay; compare soil moisture by depth, ponding, drainage and compaction. "
            "Review rainfall, timing of symptom onset, fertilizer placement, application and crop history. Keep affected and normal plant or soil samples separately labelled and follow the diagnostic lab's sampling instructions. "
            "Revisit marked locations to track recovery or progression. Waterlogging, root disease, nutrient limitation and application injury remain alternatives; crop colour or the rain event alone cannot identify the cause or justify a rescue rate."
        ), (
            ("scouting_comparison", "Compare patch margins with representative nearby normal areas.", (r"\b(?:affected.*normal|normal.*affected)\b",)),
            ("scouting_roots", "Dig intact plants and compare roots/crowns, not just leaves.", (
                r"\b(?:dig|dug|digging|lift|lifted|lifting|excavat\w*|uproot\w*|unearth\w*|spade|shovel|inspect\w*|examin\w*)\b[^.]{0,100}\broots?\b",
            )),
            ("scouting_samples", "Keep affected and normal samples separately labelled.", (r"\b(?:separately|separate)\b",)),
            ("scouting_follow_up", "Revisit marked locations to track recovery or symptom progression.", (r"\b(?:revisit|recheck|marked locations|track.{0,35}progression)\b",)),
            ("scouting_water", "Compare soil moisture and drainage in the contrasting areas.", (r"\b(?:soil moisture|root[- ]zone moisture|ponding|drainage)\b",)),
        ))
    return None

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from agronomy_agent.decision_capsule import build_decision_capsule, merge_topics
from agronomy_agent.method_context import method_fit_reason
from agronomy_agent.router import evidence_interpretation_kind, explanation_focus_query


SOILERI_SOURCE_ID = "ca_aafc_soil_erosion_risk_technical_chapter_2021"
_SOILERI_PRODUCT_PATTERN = r"\bSoilERI\b|\bAAFC\b.{0,80}\bsoil erosion risk\b"


def is_soileri_product_question(question: str) -> bool:
    return bool(re.search(_SOILERI_PRODUCT_PATTERN, question, re.IGNORECASE))


_AAFC_CROP_HEALTH_PRODUCT_PATTERN = (
    r"(?:\baafc\b.{0,80}\b(?:crop[- ]health (?:index|indices|grids?|layers?|products?)|crop stress index|crop development stage|growth[- ]stage raster)\b|"
    r"\b(?:crop[- ]health (?:index|indices|grids?|layers?|products?)|crop stress index|water deficit index)\b|"
    r"\b(?:crop development|crop[- ]stage|growth[- ]stage) (?:layer|raster|product|values?)\b|"
    r"\b(?:indices? de sant[eé] des cultures|indice de stress des cultures|"
    r"stade de d[eé]veloppement de la culture)\b)"
)
_AAFC_ANNUAL_CROP_INVENTORY_PATTERN = (
    r"(?:\baafc\b.{0,100}\b(?:annual crop inventory|crop type mapping|crop[- ]class(?:ification)? raster)\b|"
    r"\bannual crop inventory(?:\s+\d{4})?\b)"
)

_AAFC_HISTORICAL_CROP_YIELD_SLC_PATTERN = (
    r"(?:\baafc\b.{0,100}\b(?:estimated )?(?:historical|hist)\w*\b.{0,30}\bcrop[- ]?(?:yield|yld)s?\b.{0,40}\bslc\b|"
    r"\baafc\b.{0,100}\bhistorical[- ]?yield[- ]?by[- ]?slc\b|"
    r"\b(?:estimated )?historical crop[- ]?yields? in canada by (?:soil landscapes? of canada|slc)\b|"
    r"\bhistorical crop[- ]?yields?[- ]by[- ]slc\b|"
    r"\bhistorical[- ]?yield[- ]?by[- ]?slc\b|"
    r"\bslc\b.{0,50}\b(?:historical|yield|yld|kg\s*/?\s*ha|kg ha)\b)"
)

_CANADIAN_REGIONAL_CONTEXT_PRODUCT_PATTERN = (
    r"(?:\b(?:quebec|québec) agro[- ]pedological atlas\b|\bagro[- ]pedological atlas of (?:quebec|québec)\b|"
    r"\brendement des cultures au canada\b|\bpr[eé]visions? canadiennes? du rendement des cultures\b|"
    r"\b(?:geonb|new brunswick) agricultural soil classes\b|"
    r"\bnewfoundland and labrador weather station climate monitoring data\b|"
    r"\baafc\b.{0,80}\bsoil (?:erosion|erision|eroshun) risk(?: indicator)?(?:\s+2021)?\b|"
    r"\baafc\b.{0,40}\b(?:erosion|erision|eroshun)(?: risk)? (?:class|map|layer)\b|\bsoileri\b|"
    r"\b(?:soil )?(?:erosion|erision|eroshun)(?: risk)? (?:map|layer)\b|"
    r"\b(?:map|layer)\b.{0,40}\b(?:soil )?(?:erosion|erision|eroshun)(?: risk)?\b)"
)
_GENERIC_CROP_CONTEXT = {"crop", "crops", "field crop", "field crops", "annual crop", "annual crops"}
_CROP_SCOPE_WILDCARDS = {"all"}
_DETAILED_SOIL_LAYER_IDS = {"ab_detailed_soil", "sk_detailed_soil", "mb_detailed_soil"}
_NON_SITE_CONJOINED_PREFIXES = frozenset({
    "spring", "summer", "autumn", "fall", "winter", "dry", "wet", "rainy",
    "hot", "cold", "drought", "year", "years", "the", "a", "an",
    "practice", "general", "addition", "many", "most", "some", "i", "we",
    "plant", "seed", "grow", "found", "read", "use", "uses", "have", "want",
    "bought", "sold", "heard", "saw", "work", "plan", "keep", "apply", "harvest",
    "need", "intend", "rotate", "price", "prices", "change", "changes",
})


US_STATE_NAME_TO_ALPHA = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR", "CALIFORNIA": "CA",
    "COLORADO": "CO", "CONNECTICUT": "CT", "DELAWARE": "DE", "FLORIDA": "FL", "GEORGIA": "GA",
    "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL", "INDIANA": "IN", "IOWA": "IA",
    "KANSAS": "KS", "KENTUCKY": "KY", "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD",
    "MASSACHUSETTS": "MA", "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS",
    "MISSOURI": "MO", "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH",
    "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY", "NORTH CAROLINA": "NC",
    "NORTH DAKOTA": "ND", "OHIO": "OH", "OKLAHOMA": "OK", "OREGON": "OR", "PENNSYLVANIA": "PA",
    "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD", "TENNESSEE": "TN",
    "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT", "VIRGINIA": "VA", "WASHINGTON": "WA",
    "WEST VIRGINIA": "WV", "WISCONSIN": "WI", "WYOMING": "WY",
}

CANADIAN_PROVINCE_NAMES_TO_CODE = {
    "ALBERTA": "AB", "BRITISH COLUMBIA": "BC", "MANITOBA": "MB", "NEW BRUNSWICK": "NB",
    "NEWFOUNDLAND AND LABRADOR": "NL", "NOVA SCOTIA": "NS", "ONTARIO": "ON",
    "PRINCE EDWARD ISLAND": "PE", "QUEBEC": "QC", "SASKATCHEWAN": "SK",
    "NORTHWEST TERRITORIES": "NT", "NUNAVUT": "NU", "YUKON": "YT",
}
CANADIAN_PROVINCE_NAME_ALIASES = {
    "COLOMBIE-BRITANNIQUE": "BRITISH COLUMBIA",
    "COLOMBIE BRITANNIQUE": "BRITISH COLUMBIA",
    "NOUVEAU-BRUNSWICK": "NEW BRUNSWICK",
    "NOUVEAU BRUNSWICK": "NEW BRUNSWICK",
    "TERRE-NEUVE-ET-LABRADOR": "NEWFOUNDLAND AND LABRADOR",
    "TERRE-NEUVE ET LABRADOR": "NEWFOUNDLAND AND LABRADOR",
    "NOUVELLE-ÉCOSSE": "NOVA SCOTIA",
    "NOUVELLE ECOSSE": "NOVA SCOTIA",
    "ÎLE-DU-PRINCE-ÉDOUARD": "PRINCE EDWARD ISLAND",
    "ILE-DU-PRINCE-EDOUARD": "PRINCE EDWARD ISLAND",
    "ÎLE DU PRINCE ÉDOUARD": "PRINCE EDWARD ISLAND",
    "ILE DU PRINCE EDOUARD": "PRINCE EDWARD ISLAND",
    "QUÉBEC": "QUEBEC",
}
CANADIAN_PROVINCE_CODES = set(CANADIAN_PROVINCE_NAMES_TO_CODE.values())
CANADIAN_PROVINCE_TEXT_ALIASES = {
    "AB": "alberta",
    "BC": "british columbia",
    "MB": "manitoba",
    "NB": "new brunswick",
    "NL": "newfoundland and labrador",
    "NS": "nova scotia",
    "ON": "ontario",
    "PE": "prince edward island",
    "PEI": "prince edward island",
    "QC": "quebec",
    "SK": "saskatchewan",
}

_CROP_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("alfalfa", ("alfalfa",)),
    ("almond", ("almond", "almonds")),
    ("apple", ("apple", "apples", "orchard", "pommier", "pommiers", "verger")),
    ("barley", ("barley", "orge")),
    ("blueberry", ("blueberry", "blueberries", "bleuet", "bleuets")),
    (
        "brassica",
        (
            "brassica",
            "brassicas",
            "crucifer",
            "crucifers",
            "crucifere",
            "crucifères",
            "cole crop",
            "cole crops",
            "cabbage",
            "cabbages",
            "broccoli",
            "cauliflower",
            "brussels sprout",
            "brussels sprouts",
            "kale",
            "radish",
            "radishes",
            "turnip",
            "turnips",
            "rutabaga",
            "rutabagas",
            "bok choy",
            "kohlrabi",
            "camelina",
        ),
    ),
    ("canola", ("canola", "rapeseed", "colza")),
    ("carrot", ("carrot", "carrots", "carotte", "carottes")),
    ("chickpea", ("chickpea", "garbanzo", "pois chiche", "pois chiches")),
    ("corn", ("corn", "maize", "maïs")),
    ("cotton", ("cotton",)),
    ("cucumber", ("cucumber", "cucumbers", "concombre", "concombres")),
    ("dry bean", ("dry bean", "dry beans", "navy bean", "pinto bean")),
    ("field pea", ("field pea", "field peas", "pea", "peas", "pois de grande culture", "pois de champ")),
    ("field vegetables", ("field vegetable", "field vegetables", "légume de plein champ", "légumes de plein champ", "culture maraîchère", "cultures maraîchères")),
    ("flax", ("flax", "linseed")),
    ("grape", ("grape", "grapes", "vineyard")),
    ("haskap", ("haskap", "haskaps", "honeyberry", "honeyberries", "camerise", "camerises")),
    ("leafy greens", ("leafy green", "leafy greens")),
    ("lettuce", ("lettuce",)),
    ("lentil", ("lentil", "lentils", "lentille", "lentilles")),
    ("mustard", ("mustard", "mustards", "moutarde")),
    ("oat", ("oat", "oats", "avoine")),
    ("onion", ("onion", "onions")),
    ("peanut", ("peanut", "peanuts")),
    ("pepper", ("pepper", "peppers")),
    ("potato", ("potato", "potatoes", "pomme de terre", "pommes de terre")),
    ("rice", ("rice",)),
    ("rye", ("rye",)),
    ("sorghum", ("sorghum", "milo", "sorghum-sudan", "sorghum sudan", "sorghum-sudangrass", "sorghum sudangrass", "sudangrass", "sudan grass")),
    ("soybean", ("soybean", "soybeans", "soya")),
    ("strawberry", ("strawberry", "strawberries")),
    ("spinach", ("spinach",)),
    ("sugar beet", ("sugar beet", "sugar beets")),
    ("sunflower", ("sunflower", "sunflowers")),
    ("tomato", ("tomato", "tomatoes")),
    ("triticale", ("triticale",)),
    ("wheat", ("wheat", "blé", "ble")),
)
_SPECIALTY_CROPS = {
    "almond",
    "apple",
    "blueberry",
    "carrot",
    "cucumber",
    "field vegetables",
    "grape",
    "haskap",
    "leafy greens",
    "lettuce",
    "onion",
    "pepper",
    "potato",
    "spinach",
    "strawberry",
    "tomato",
}
_BRASSICA_HOST_CROPS = frozenset({"canola", "mustard", "brassica"})
_BRASSICA_HOST_TEXT_RE = re.compile(
    r"\b(?:canola|rapeseed|colza|mustards?|brassicas?|crucifers?|crucif[eè]res?|"
    r"cole crops?|cabbages?|broccoli|cauliflower|brussels? sprouts?|kale|"
    r"radish(?:es)?|turnips?|rutabagas?|bok choy|kohlrabi|camelina)\b",
    re.IGNORECASE,
)
_CLUBROOT_PATHOGEN_RE = re.compile(
    r"\b(?:clubroot|plasmodiophora|hernie des crucif[eè]res)\b",
    re.IGNORECASE,
)
_BRASSICA_BLACKLEG_RE = re.compile(r"\bblackleg\b", re.IGNORECASE)
_BROAD_CROP_GROUPS = frozenset({"field crops", "forages", "forage", "cereals", "pulses", "pulse crops", "oilseeds"})

_SOURCE_GROUNDED_PATTERNS = (
    r"\busing only (?:the )?(?:supplied|provided|following)\b",
    r"\buse only (?:the )?(?:supplied|provided|following)\b",
    r"\banswer (?:the question )?from (?:the )?(?:supplied|provided|following) (?:excerpt|context|document|passage)\b",
    r"\bextension excerpt\b[\s\S]*\bquestion\b",
    r"\bbegin (?:supplied )?(?:context|excerpt|document)\b",
)


@dataclass(frozen=True)
class QueryContextSignals:
    query_text: str
    crops: tuple[str, ...]
    jurisdictions: tuple[str, ...]
    target_jurisdictions: tuple[str, ...]
    regional_terms: tuple[str, ...]
    topics: tuple[str, ...]
    query_terms: tuple[str, ...]
    pest_entities: tuple[str, ...]
    country: str | None
    source_grounded: bool
    regional_context_requested: bool
    field_context: dict[str, Any]

    @property
    def primary_crop(self) -> str | None:
        return self.crops[0] if self.crops else None

    @property
    def primary_region(self) -> str | None:
        if self.target_jurisdictions:
            return self.target_jurisdictions[0]
        return self.jurisdictions[0] if self.jurisdictions else (self.regional_terms[0] if self.regional_terms else None)


@dataclass(frozen=True)
class EvidenceFitResult:
    docs: tuple[Any, ...]
    dropped: tuple[dict[str, str], ...]


def is_source_grounded_question(question: str) -> bool:
    return any(re.search(pattern, question, re.IGNORECASE) for pattern in _SOURCE_GROUNDED_PATTERNS)


def analyze_query_context(question: str, field_context: dict[str, Any] | None = None) -> QueryContextSignals:
    text = question.strip()
    lower = text.lower()
    provided = dict(field_context or {})

    crops = _extract_crops(lower)
    explicit_crop = _clean(provided.get("crop_current") or provided.get("crop") or provided.get("commodity"))
    if explicit_crop:
        normalized_explicit_crops = _extract_crops(explicit_crop.lower())
        fallback_crops = () if explicit_crop.lower() in _GENERIC_CROP_CONTEXT else (explicit_crop.lower(),)
        crops = _ordered_unique((*normalized_explicit_crops, *(crops or fallback_crops)))

    jurisdictions, country = _extract_jurisdictions(text)
    named_jurisdictions = _named_jurisdiction_spans(text)
    if len({item[2] for item in named_jurisdictions}) > 1:
        # Preserve both the field and source geographies. The legacy extractor
        # returned only Canadian provinces when a U.S. state was also named.
        jurisdictions = _ordered_unique(item[1] for item in named_jurisdictions)
    if country is None and (
        re.search(r"\b(?:US|USA)\b", text)
        or re.search(r"\bU\.S\.?A?\.?", text, re.IGNORECASE)
        or re.search(r"\bUnited States\b", text, re.IGNORECASE)
    ):
        country = "united states"
    if country is None and re.search(r"\b(?:canada|canadian|prairie provinces?)\b", lower):
        country = "canada"
    if country is None and re.search(
        r"\b(?:aafc|aac|agriculture and agri-food canada|agriculture et agroalimentaire canada|"
        r"canadien|canadienne|canadiens|canadiennes)\b",
        lower,
    ):
        country = "canada"
    explicit_jurisdiction = _clean(
        provided.get("province_state")
        or provided.get("province")
        or provided.get("state")
        or provided.get("jurisdiction")
    )
    if explicit_jurisdiction:
        jurisdictions = _ordered_unique((explicit_jurisdiction.lower(), *jurisdictions))
        explicit_upper = explicit_jurisdiction.upper()
        iso_subdivision = _normalize_iso_subdivision(explicit_upper)
        if iso_subdivision:
            country = iso_subdivision[0]
        elif explicit_upper == "CANADA":
            country = "canada"
        elif explicit_upper in {"UNITED STATES", "US", "USA", "U.S.", "U.S.A."}:
            country = "united states"
        elif (
            explicit_upper in CANADIAN_PROVINCE_CODES
            or explicit_upper in CANADIAN_PROVINCE_NAMES_TO_CODE
            or explicit_upper in CANADIAN_PROVINCE_NAME_ALIASES
        ):
            country = "canada"
        elif explicit_upper in US_STATE_NAME_TO_ALPHA.values() or explicit_upper in US_STATE_NAME_TO_ALPHA:
            country = "united states"
    provided_countries = tuple(
        value for key in ("country", "country_code")
        if (value := _clean(provided.get(key)))
    )
    unsupported_country = False
    if provided_countries:
        normalized_countries = {_normalize_explicit_country(value) for value in provided_countries}
        jurisdiction_country, _ = _normalize_jurisdiction_scope((explicit_jurisdiction,)) if explicit_jurisdiction else (set(), set())
        unsupported_country = (
            None in normalized_countries
            or len(normalized_countries) > 1
            or len(jurisdiction_country) > 1
            or bool(jurisdiction_country and normalized_countries.isdisjoint(jurisdiction_country))
        )
        country = None if unsupported_country else next(iter(normalized_countries))
    destination = _inferred_destination_jurisdiction(text, named_jurisdictions) if not explicit_jurisdiction else None
    destination_country = _inferred_owned_country(text) if not explicit_jurisdiction and destination is None else None
    mixed_named_countries = len({item[2] for item in named_jurisdictions}) > 1
    if explicit_jurisdiction:
        target_jurisdictions = (explicit_jurisdiction.lower(),)
    elif destination:
        target_jurisdictions = (destination[0],)
        country = destination[1]
    elif destination_country:
        target_jurisdictions = (destination_country,)
        country = destination_country
        jurisdictions = _ordered_unique((destination_country, *jurisdictions))
    elif mixed_named_countries:
        # Multiple named countries without a unique operation site cannot
        # silently inherit the last mention while retaining the first country.
        target_jurisdictions = ()
        country = None
    elif len(jurisdictions) > 1 and not _cross_jurisdiction_comparison_requested(text):
        target_jurisdictions = jurisdictions[-1:]
    else:
        target_jurisdictions = jurisdictions
    if unsupported_country:
        target_jurisdictions = (explicit_jurisdiction.lower(),) if explicit_jurisdiction else ()
        country = None

    regional_terms = list(jurisdictions)
    regional_terms.extend(_extract_place_terms(text))
    for match in re.findall(r"\bMLRA\s*0?\d{2,3}[A-Za-z]?\b", text, re.IGNORECASE):
        normalized_mlra = match.lower()
        regional_terms.extend((normalized_mlra, re.sub(r"^mlra\s*0?", "", normalized_mlra)))
    for key in ("region_text", "county", "location", "mlra", "ecoregion", "ecodistrict", "soil_region"):
        value = _clean(provided.get(key))
        if value:
            regional_terms.extend(part.strip().lower() for part in re.split(r"[,/]", value) if len(part.strip()) >= 3)
    regional_terms = list(_ordered_unique(regional_terms))

    merged_context = dict(provided)
    if crops and not _clean(merged_context.get("crop_current")):
        merged_context["crop_current"] = crops[0]
    if target_jurisdictions and not _clean(merged_context.get("province_state")):
        merged_context["province_state"] = target_jurisdictions[0]
    if regional_terms and not _clean(merged_context.get("region_text")):
        merged_context["region_text"] = ", ".join(regional_terms[:4])

    regional_requested = bool(
        re.search(
            r"\b(mlra|major land resource|ecoregion|ecodistrict|ecological site|soil survey|soil map|map unit|"
            r"soil landscapes?|soil[- ]landscape|soil components?|landform components?|regional (?:soil|climate|environment|context)|"
            r"land resource region|agroclimate|nasdi|standardized precipitation index|"
            r"standardized precipitation evapotranspiration index|spi|spei|difference from (?:normal|average) (?:temperature|precipitation))\b",
            lower,
        )
        or re.search(_AAFC_CROP_HEALTH_PRODUCT_PATTERN, lower)
        or re.search(_AAFC_ANNUAL_CROP_INVENTORY_PATTERN, lower)
        or re.search(_AAFC_HISTORICAL_CROP_YIELD_SLC_PATTERN, lower)
        or re.search(_CANADIAN_REGIONAL_CONTEXT_PRODUCT_PATTERN, lower)
        or re.search(
            r"\bontario\s+(?:field[- ]crop|field crop)\s+(?:production|estimate)"
            r"(?:\s+(?:workbook|table|series))?\b",
            lower,
        )
    )
    capsule = build_decision_capsule(text, crop=crops[0] if crops else None)
    return QueryContextSignals(
        query_text=text,
        crops=tuple(crops),
        jurisdictions=tuple(jurisdictions),
        target_jurisdictions=tuple(target_jurisdictions),
        regional_terms=tuple(regional_terms),
        topics=merge_topics(_topic_families(lower), capsule.retrieval_topics),
        query_terms=_meaningful_terms(lower),
        pest_entities=_pest_entities(lower),
        country=country,
        source_grounded=is_source_grounded_question(text),
        regional_context_requested=regional_requested,
        field_context=merged_context,
    )


def extract_field_graph_terms(field_context: dict[str, Any] | None) -> tuple[str, ...]:
    """Map governed DSS attributes to a small, injection-safe KG vocabulary.

    The detailed survey is spatial evidence; SoilWise is an ontology.  This
    bridge intentionally emits only fixed concepts selected from known DSS
    fields.  It never copies map-unit prose, component names, or user-provided
    text into a graph query, and it does not turn a mapped prior into a field
    observation or management recommendation.
    """

    if not isinstance(field_context, dict):
        return ()
    intersections = field_context.get("regional_intersections")
    if not isinstance(intersections, list):
        return ()

    terms: list[str] = []

    def add(term: str) -> None:
        if term not in terms and len(terms) < 12:
            terms.append(term)

    def add_drainage(value: Any) -> None:
        lowered = str(value or "").strip().lower()[:120]
        if not lowered:
            return
        if "poor" in lowered:
            add("poor drainage")
        elif "imperfect" in lowered:
            add("imperfect drainage")
        else:
            add("soil drainage")

    for item in intersections[:6]:
        if not isinstance(item, dict):
            continue
        layer_id = str(item.get("layer_id") or "").strip().lower()
        if layer_id not in _DETAILED_SOIL_LAYER_IDS:
            continue

        add_drainage(item.get("drainage_class"))
        if item.get("surface_texture_group"):
            add("soil texture")
        salinity = str(item.get("salinity_class") or "").strip().lower()[:120]
        if salinity and not re.search(r"\b(?:non[- ]?saline|none|nil)\b", salinity):
            add("soil salinity")
        if item.get("slope_class"):
            add("slope")
        limitations = str(item.get("management_limitations") or "").strip().lower()[:240]
        for pattern, concept in (
            (r"\b(?:wetness|drainage|flood)\b", "soil drainage"),
            (r"\b(?:stone\w*|rock fragment\w*)\b", "coarse mineral fragments"),
            (r"\b(?:salin|sodic)\w*\b", "soil salinity"),
            (r"\b(?:erosion|erod)\w*\b", "soil erosion"),
            (r"\b(?:fertility|nutrient)\b", "soil fertility"),
            (r"\btopograph\w*\b", "topography"),
        ):
            if re.search(pattern, limitations):
                add(concept)

        components = item.get("dominant_components")
        if not isinstance(components, list):
            continue
        for component in components[:3]:
            if not isinstance(component, dict):
                continue
            add_drainage(component.get("drainage_class"))
            water_table = str(component.get("water_table_presence") or "").strip().lower()[:80]
            if water_table and not re.search(r"\b(?:no|none|absent|unknown)\b", water_table):
                add("water table")
            restriction = " ".join(
                str(component.get(key) or "")[:80]
                for key in ("root_restriction_layer", "restriction_type")
            ).strip().lower()
            if restriction and not re.search(r"\b(?:none|absent|unknown)\b", restriction):
                add("root restriction")
            layer = component.get("surface_layer")
            if not isinstance(layer, dict):
                continue
            if any(layer.get(key) is not None for key in ("sand_percent_by_weight", "silt_percent_by_weight", "clay_percent_by_weight")):
                add("soil texture")
            if layer.get("organic_carbon_percent_by_weight") is not None:
                add("soil organic carbon")
            if layer.get("ph_cacl2") is not None or layer.get("ph_project_method") is not None:
                add("soil pH")
            if layer.get("cec") is not None:
                add("cation exchange capacity")
            if layer.get("bulk_density") is not None:
                add("bulk density")
            if layer.get("electrical_conductivity") is not None:
                add("electrical conductivity")
    return tuple(terms)


def _doc_identity_text(doc: Any) -> str:
    return " ".join(
        [
            str(getattr(doc, "doc_id", "")),
            str(getattr(doc, "source_id", "")),
            str(getattr(doc, "title", "")),
            " ".join(str(item) for item in getattr(doc, "tags", ()) or ()),
        ]
    ).lower()


def brassica_pathogen_rejection_reason(
    doc: Any,
    query_text: str,
    *,
    query_crops: Iterable[str] = (),
) -> str | None:
    """Reject host-restricted brassica/crucifer pathogen chunks unless host or pathogen fits.

    Clubroot (*Plasmodiophora brassicae*) and canola/brassica blackleg chunks
    must never contaminate non-brassica crop queries (e.g. carrot, potato,
    wheat, corn, soybean, pea) or crop-unspecified symptom queries (e.g.
    "swollen roots", "galls", "wilting" with no crop named). Brassica/crucifer
    host queries (canola, mustard, cabbage, broccoli, etc.) and explicit
    pathogen queries continue to retrieve them normally.
    """

    identity = _doc_identity_text(doc)
    crops_set = {str(crop).strip().lower() for crop in query_crops if str(crop).strip()}
    if not crops_set and query_text:
        crops_set = set(_extract_crops(query_text.lower()))
    has_brassica_host = bool(
        (crops_set & _BRASSICA_HOST_CROPS) or _BRASSICA_HOST_TEXT_RE.search(query_text)
    )
    if _CLUBROOT_PATHOGEN_RE.search(identity):
        if _CLUBROOT_PATHOGEN_RE.search(query_text) or has_brassica_host:
            return None
        return "brassica_pathogen_crop_mismatch" if crops_set else "brassica_pathogen_crop_unspecified"
    if _BRASSICA_BLACKLEG_RE.search(identity) and _BRASSICA_HOST_TEXT_RE.search(identity):
        if _BRASSICA_BLACKLEG_RE.search(query_text) or has_brassica_host:
            return None
        return "brassica_pathogen_crop_mismatch" if crops_set else "brassica_pathogen_crop_unspecified"
    return None


def _is_subdivision_scoped_applied_doc(doc: Any) -> bool:
    if str(getattr(doc, "source_type", "")).lower() != "applied_guidance":
        return False
    raw_doc_jurisdictions = tuple(getattr(doc, "jurisdictions", ()) or ())
    _, doc_subdivisions = _normalize_jurisdiction_scope(raw_doc_jurisdictions)
    if not doc_subdivisions:
        return False
    raw_doc_jurisdiction_set = {
        str(value).strip().casefold()
        for value in raw_doc_jurisdictions
        if str(value).strip()
    }
    corpus_path_lower = str(getattr(doc, "corpus_path", "") or "").lower()
    explicitly_neutral = bool(
        raw_doc_jurisdiction_set & {"not_jurisdiction_specific", "global", "general", "universal"}
        or "project_context" in corpus_path_lower
        or "project_decisive" in corpus_path_lower
        or "foundations" in corpus_path_lower
    )
    return not explicitly_neutral


def _is_jurisdiction_neutral_applied_doc(doc: Any) -> bool:
    if str(getattr(doc, "source_type", "")).lower() != "applied_guidance":
        return False
    return not _is_subdivision_scoped_applied_doc(doc)


def filter_docs_for_query(
    docs: Iterable[Any],
    signals: QueryContextSignals,
    *,
    primary_intent: str | None = None,
) -> EvidenceFitResult:
    kept: list[Any] = []
    dropped: list[dict[str, str]] = []
    for doc in docs:
        reason = _doc_rejection_reason(doc, signals, primary_intent=primary_intent)
        if reason:
            dropped.append({"doc_id": str(getattr(doc, "doc_id", "")), "reason": reason})
        else:
            kept.append(doc)
    # On unlocalized general queries (no province/state, country, or regional
    # anchor), prevent narrow provincial bulletins from hijacking the prompt
    # once jurisdiction-neutral applied guidance already covers the topic.
    unlocalized_query = not (signals.jurisdictions or signals.country or signals.regional_terms)
    if unlocalized_query and any(_is_jurisdiction_neutral_applied_doc(doc) for doc in kept):
        refined: list[Any] = []
        for doc in kept:
            if _is_subdivision_scoped_applied_doc(doc):
                dropped.append(
                    {
                        "doc_id": str(getattr(doc, "doc_id", "")),
                        "reason": "unscoped_provincial_displaced_by_general",
                    }
                )
            else:
                refined.append(doc)
        kept = refined
    return EvidenceFitResult(docs=tuple(kept), dropped=tuple(dropped))


def extract_crop_entities(text: str) -> tuple[str, ...]:
    """Expose the runtime crop vocabulary for ingestion-time chunk tagging."""

    return _extract_crops(text)


def extract_topic_entities(text: str) -> tuple[str, ...]:
    """Expose the runtime topic vocabulary for ingestion-time chunk tagging."""

    return _topic_families(text)


_SUBSTANTIVE_GRAPH_RELATIONS = frozenset(
    {
        "causes",
        "affects",
        "influences",
        "negatively_regulates",
        "positively_regulates",
        "sequesters",
        "indicates",
        "measured_by",
        "managed_by",
        "mitigates",
        "reduces",
        "increases",
        "has_component",
        "is_used_in",
        "requires",
        "part_of",
        "has_equilibrium_with",
        "contributes_to",
        "inhibits",
        "promotes",
        "diagnoses",
        "controls",
        "symptom_of",
        "host_of",
        "affects_crop",
        "measured_in",
    }
)
_SHORT_AGRO_TERMS = frozenset(
    {
        "ph",
        "ec",
        "sar",
        "esp",
        "cec",
        "ppm",
        "tkw",
        "fhb",
        "idc",
        "vra",
        "phi",
        "rei",
        "pmra",
        "om",
        "lb/ac",
        "kg/ha",
        "ds/m",
        "soil",
        "test",
        "inch",
        "lime",
        "urea",
        "salt",
        "clay",
        "sand",
        "silt",
        "loam",
        "root",
        "leaf",
        "seed",
        "pest",
        "rust",
        "mold",
        "gall",
        "rot",
        "sodic",
        "saline",
        "split",
        "band",
        "rate",
    }
)
_GRAPH_SHORT_TERM_RE = re.compile(
    r"\b(?:ph|ec|sar|esp|cec|ppm|tkw|fhb|idc|vra|phi|rei|pmra|om|lb/ac|kg/ha|ds/m)\b",
    re.IGNORECASE,
)


def _graph_meaningful_terms(text: str) -> tuple[str, ...]:
    base = list(_meaningful_terms(text))
    for match in _GRAPH_SHORT_TERM_RE.findall(str(text or "")):
        token = match.lower()
        if token not in base:
            base.append(token)
    return tuple(base)


def filter_graph_hits_for_query(
    hits: Iterable[Any],
    signals: QueryContextSignals,
    *,
    required_terms: Iterable[str] = (),
    route_namespaces: Iterable[str] = (),
    field_terms: Iterable[str] = (),
) -> EvidenceFitResult:
    """Keep graph vocabulary only when it fits the question obligation.

    Imported ontology labels are not decision evidence.  Generic SoilWise nodes
    therefore require direct lexical/namespace fit (or an explicit DSS field
    bridge match) and either a substantive definition or typed causal/semantic
    relations rather than a bare restatement of the node name.
    """

    kept: list[Any] = []
    dropped: list[dict[str, str]] = []
    obligation_tokens = set(_graph_meaningful_terms(" ".join(str(value) for value in required_terms)))
    field_term_strings = [str(value).strip().lower() for value in field_terms if str(value).strip()]
    field_term_tokens = set(_graph_meaningful_terms(" ".join(field_term_strings)))
    query_graph_tokens = set(_graph_meaningful_terms(signals.query_text)) | set(signals.query_terms)
    route_namespace_set = {
        str(value).strip().lower() for value in route_namespaces if str(value).strip()
    }
    topic_kinds = {
        "disease": "disease",
        "pest": "insect",
        "insect": "insect",
        "weed": "weed",
        "product": "product",
    }
    for hit in hits:
        name = str(getattr(hit, "name", ""))
        evidence = str(getattr(hit, "evidence", ""))
        neighbors = tuple(str(item) for item in (getattr(hit, "neighbors", ()) or ()) if str(item).strip())
        haystack = " ".join([name, evidence, " ".join(neighbors)]).lower()
        hit_crops = set(_extract_crops(haystack))
        reason = None
        if signals.crops and hit_crops and hit_crops.isdisjoint(signals.crops):
            reason = "crop_mismatch"
        else:
            topic = topic_kinds.get(str(getattr(hit, "kind", "")).lower())
            if topic and topic not in signals.topics:
                reason = "topic_mismatch"
        kind = str(getattr(hit, "kind", "")).strip().lower()
        if reason is None and kind == "soil health concept":
            hit_terms = set(_graph_meaningful_terms(f"{name} {evidence}"))
            name_lower = name.strip().lower()
            matched_field_bridge = bool(
                field_term_strings
                and (
                    name_lower in field_term_strings
                    or any(term in name_lower or name_lower in term for term in field_term_strings if len(term) >= 4)
                    or bool(hit_terms & field_term_tokens)
                )
            )
            direct_terms = query_graph_tokens | obligation_tokens | field_term_tokens
            namespaces = {
                str(value).strip().lower()
                for value in getattr(hit, "namespaces", ()) or ()
                if str(value).strip()
            }
            namespace_mismatch = bool(
                route_namespace_set
                and namespaces
                and not route_namespace_set.intersection(namespaces)
                and not matched_field_bridge
            )
            if not (hit_terms & direct_terms) and not matched_field_bridge:
                reason = "generic_graph_obligation_mismatch"
            elif namespace_mismatch:
                reason = "generic_graph_obligation_mismatch"
            elif not _graph_evidence_is_substantive(name, evidence, neighbors=neighbors):
                reason = "non_substantive_graph_evidence"
        if reason:
            dropped.append({"doc_id": str(getattr(hit, "node_id", "")), "reason": reason})
        else:
            kept.append(hit)
    return EvidenceFitResult(docs=tuple(kept), dropped=tuple(dropped))


def _graph_evidence_is_substantive(
    name: str,
    evidence: str,
    neighbors: Iterable[str] = (),
) -> bool:
    name_terms = set(_graph_meaningful_terms(name))
    normalized_evidence = re.sub(
        r"(?:aliases?|external vocabulary links?):.*$",
        "",
        str(evidence),
        flags=re.IGNORECASE,
    )
    evidence_terms = list(_graph_meaningful_terms(normalized_evidence))
    additional = [term for term in evidence_terms if term not in name_terms]
    if len(additional) >= 3:
        return True
    # Typed causal/semantic relations (e.g. FAO Agrontology, OBO RO, curated
    # symptom/management edges) provide real relational context even when a
    # concept's prose definition is concise.
    for raw_neighbor in neighbors:
        relation, sep, target = str(raw_neighbor).partition(":")
        if not sep:
            continue
        rel_norm = relation.strip().lower().replace(" ", "_").replace("-", "_")
        if rel_norm in _SUBSTANTIVE_GRAPH_RELATIONS:
            target_terms = [term for term in _graph_meaningful_terms(target) if term not in name_terms]
            if target_terms:
                return True
    return False


def _doc_rejection_reason(doc: Any, signals: QueryContextSignals, *, primary_intent: str | None = None) -> str | None:
    method_disposition = method_fit_reason(doc, signals.query_text, signals.country)
    if method_disposition == "method_context_match":
        # A reviewed method's applicability is distinct from its supporting
        # publishers' jurisdictions. It remains context-only downstream.
        return None
    if method_disposition is not None:
        return method_disposition
    source_type = str(getattr(doc, "source_type", "")).lower()
    source_id = str(getattr(doc, "source_id", "")).lower()
    if (
        is_soileri_product_question(signals.query_text)
        and not re.search(_AAFC_CROP_HEALTH_PRODUCT_PATTERN, signals.query_text, re.IGNORECASE)
        and source_type in {"regional_environment_profile", "regional_environment"}
        and source_id != SOILERI_SOURCE_ID
        and (
            source_id in {"ca_aafc_crop_health_indices_specification", "ca_aafc_crop_health_indices_specification_fr"}
            or not re.search(r"\berosion\b|\berod(?:ing|ibility|ible)\b", str(getattr(doc, "text", "")), re.IGNORECASE)
        )
    ):
        return "named_regional_product_mismatch"
    haystack = _doc_text(doc)
    title_tags = " ".join(
        [str(getattr(doc, "title", "")), " ".join(str(item) for item in getattr(doc, "tags", ()) or ())]
    ).lower()
    interpretation = evidence_interpretation_kind(signals.query_text)
    feed_interpretation = bool(
        interpretation
        and re.search(r"\b(?:feed|hay|silage|ration|ruminant|cattle|cows?|pigs?|swine)\b", signals.query_text, re.I)
        and not re.search(r"\b(?:soil|manure|fertili\w*|field application)\b", signals.query_text, re.I)
    )
    if feed_interpretation and re.search(r"\b(?:soil|manure|replant|planting|seeding)\b", title_tags) and not re.search(
        r"\b(?:feed|hay|silage|ration|animal|ruminant|livestock)\b", title_tags
    ):
        return "feed_interpretation_subject_mismatch"
    # Generic guide titles do not reveal the sampled material. Inspect the
    # passage too; soil/manure sampling methods cannot support feed analysis.
    passage = str(getattr(doc, "text", "")).lower()
    if (feed_interpretation
            and re.search(r"\b(?:soil|manure)\b", passage)
            and re.search(r"\b(?:sampl\w*|analys[ie]s|depth|plow layer)\b", passage)
            and not re.search(r"\b(?:feed|hay|silage|ration|animal|ruminant|livestock)\b", passage)):
        return "feed_interpretation_subject_mismatch"
    if (re.search(r"\b(?:ruminant|monogastric|protein digestion|animal nutrition)\b", title_tags)
            and not re.search(r"\b(?:feed|forage|hay|silage|ration|ruminant|rumen|livestock|animal|cattle|cows?|pigs?|swine|sheep|amino[- ]acid|digestib\w*)\b", signals.query_text, re.I)):
        return "animal_nutrition_subject_mismatch"
    if (interpretation == "measurement_comparison"
            and re.search(r"\b(?:dry matter|as[- ]fed|moisture basis)\b", signals.query_text, re.I)
            and not re.search(r"\b(?:dry matter|as[- ]fed|moisture|water content)\b", haystack)):
        return "measurement_basis_mismatch"
    if interpretation == "measurement_comparison" and source_type == "ontology":
        # Shared measurement grammar ("per", "area", "units") does not make
        # a concept about another subject useful evidence for a comparison.
        generic = {
            "compare", "comparing", "comparison", "measurement", "measurements",
            "method", "methods", "unit", "units", "basis", "per", "plot",
            "hectare", "area", "same", "different", "check", "reported",
            "report", "reports", "data", "numbers", "percent", "records",
            "information", "before", "between", "must", "need", "two", "one",
        }
        subject_terms = set(signals.query_terms) - generic
        if subject_terms and subject_terms.isdisjoint(_meaningful_terms(title_tags)):
            return "measurement_subject_mismatch"
    if interpretation and re.search(r"\b(?:planting|seeding|traffic|trafficability|compaction)\b", title_tags) and not re.search(
        r"\b(?:planting|seeding|traffic|trafficability|compaction)\b", signals.query_text, re.I
    ):
        return "operational_guidance_not_evidence_interpretation"
    country_only_canola_harvest_transfer = False
    cross_border_analogue = _cross_border_analogue_allowed(doc, signals)

    named_regional_product_interpretation = False
    if source_type == "regional_environment_profile":
        named_regional_product_interpretation = bool(
            (
                source_id == "ca_aafc_sk_detailed_soil_survey_specification"
                and re.search(r"\bsaskatchewan detailed soil survey\b", signals.query_text, re.IGNORECASE)
            )
            or (
                source_id == "ca_aafc_annual_crop_inventory_specification"
                and re.search(r"\bannual crop inventory(?:\s+\d{4})?\b", signals.query_text, re.IGNORECASE)
            )
            or (
                source_id == "ca_aafc_qc_agropedological_atlas_specification"
                and re.search(r"\b(?:quebec|québec) agro[- ]pedological atlas\b|\bagro[- ]pedological atlas of (?:quebec|québec)\b", signals.query_text, re.IGNORECASE)
            )
            or (
                source_id == "nb_geonb_agricultural_soil_classes"
                and re.search(r"\b(?:geonb|new brunswick) agricultural soil classes\b", signals.query_text, re.IGNORECASE)
            )
            or (
                source_id == "nl_historical_weather_station_climate_metadata"
                and re.search(r"\bnewfoundland and labrador weather station climate monitoring data\b", signals.query_text, re.IGNORECASE)
            )
            or (
                source_id == "ca_aafc_historical_crop_yield_slc_specification"
                and re.search(
                    _AAFC_HISTORICAL_CROP_YIELD_SLC_PATTERN,
                    signals.query_text,
                    re.IGNORECASE,
                )
            )
            or (
                source_id in {
                    "ca_aafc_crop_health_indices_specification",
                    "ca_aafc_crop_health_indices_specification_fr",
                }
                and re.search(
                    _AAFC_CROP_HEALTH_PRODUCT_PATTERN,
                    signals.query_text,
                    re.IGNORECASE,
                )
            )
            or (
                source_id == "ca_aafc_canadian_crop_yields_specification_fr"
                and re.search(
                    r"\brendement des cultures au canada\b|"
                    r"\bpr[eé]visions? canadiennes? du rendement des cultures\b",
                    signals.query_text,
                    re.IGNORECASE,
                )
            )
            or (
                source_id == "ca_aafc_soil_erosion_risk_technical_chapter_2021"
                and re.search(
                    r"\baafc\b.{0,80}\bsoil (?:erosion|erision|eroshun) risk(?: indicator)?(?:\s+2021)?\b|"
                    r"\baafc\b.{0,40}\b(?:erosion|erision|eroshun)(?: risk)? (?:class|map|layer)\b|\bsoileri\b|"
                    r"\b(?:soil )?(?:erosion|erision|eroshun)(?: risk)? (?:map|layer)\b|"
                    r"\b(?:map|layer)\b.{0,40}\b(?:soil )?(?:erosion|erision|eroshun)(?: risk)?\b",
                    signals.query_text,
                    re.IGNORECASE,
                )
            )
        )
        specific_terms = tuple(term for term in signals.regional_terms if term not in signals.jurisdictions)
        _, doc_subdivisions = _normalize_jurisdiction_scope(
            getattr(doc, "jurisdictions", ()) or ()
        )
        _, query_subdivisions = _normalize_jurisdiction_scope(
            _applicable_query_jurisdictions(signals)
        )
        subdivision_scope_match = bool(doc_subdivisions & query_subdivisions)
        named_regional_product_interpretation = named_regional_product_interpretation or bool(
            signals.regional_context_requested
            and signals.country
            and signals.country in _normalize_jurisdiction_scope(
                getattr(doc, "jurisdictions", ()) or ()
            )[0]
            and re.search(
                r"\b(?:soil landscapes of canada|crop health indices?|crop stress index|"
                r"crop development stage|annual crop inventory|aafc crop type mapping|"
                r"estimated historical crop yields?|historical crop yield|"
                r"soil erosion risk indicator|soileri|national .*data product specification|"
                r"indices? de sant[eé] des cultures|indice de stress des cultures|"
                r"rendement des cultures au canada|pr[eé]visions? .*rendement des cultures)\b",
                haystack,
            )
        )
        if specific_terms and not named_regional_product_interpretation and not subdivision_scope_match:
            if not any(term in haystack for term in specific_terms):
                return "regional_context_mismatch"
        elif signals.jurisdictions and not signals.regional_context_requested:
            return "regional_scope_too_broad"
        elif not signals.regional_context_requested:
            return "regional_context_not_requested"

    if source_type in {"applied_guidance", "boundary", "regional_environment_profile"}:
        raw_doc_jurisdictions = tuple(getattr(doc, "jurisdictions", ()) or ())
        doc_countries, doc_subdivisions = _normalize_jurisdiction_scope(raw_doc_jurisdictions)
        raw_doc_jurisdiction_set = {
            str(value).strip().casefold()
            for value in raw_doc_jurisdictions
            if str(value).strip()
        }
        corpus_path_lower = str(getattr(doc, "corpus_path", "") or "").lower()
        explicitly_jurisdiction_neutral = bool(
            raw_doc_jurisdiction_set & {"not_jurisdiction_specific", "global", "general", "universal"}
            or "project_context" in corpus_path_lower
            or "project_decisive" in corpus_path_lower
            or "foundations" in corpus_path_lower
        )
        query_jurisdictions = _applicable_query_jurisdictions(signals)
        query_countries, query_subdivisions = _normalize_jurisdiction_scope(query_jurisdictions)
        if signals.country:
            query_countries.add(signals.country)
        if (
            source_type == "applied_guidance"
            and signals.country == "canada"
            and not doc_countries
            and not doc_subdivisions
            and not explicitly_jurisdiction_neutral
        ):
            return "jurisdiction_unscoped"
        if (
            doc_countries
            and query_countries
            and doc_countries.isdisjoint(query_countries)
            and not cross_border_analogue
        ):
            return "jurisdiction_mismatch"
        sampling_method_reference = bool(
            interpretation == "sampling_interpretation"
            and str(primary_intent or "") == "exam_review"
            and getattr(doc, "retrieval_policy", "") == "context_only"
            and getattr(doc, "answer_role", "") == "reference_context"
            and getattr(doc, "transfer_scope", "") == "general_explanation_or_named_study_only"
            and getattr(doc, "applicability_boundary", "")
            and doc_countries.intersection(query_countries)
            and re.search(r"\bsampl\w*\b", title_tags)
        )
        if (doc_subdivisions and query_subdivisions and doc_subdivisions.isdisjoint(query_subdivisions)
                and not sampling_method_reference):
            return "jurisdiction_mismatch"
        country_only_canola_harvest_transfer = bool(
            signals.country == "canada"
            and not query_subdivisions
            and source_type == "applied_guidance"
            and str(primary_intent or "") == "crop_management"
            and re.search(r"\bcanola\b", signals.query_text, re.IGNORECASE)
            and re.search(r"\bcanola\b", haystack)
            and re.search(r"\b(?:harvest|shatter|swath|straight[- ]?cut|direct combin)\w*\b", signals.query_text, re.IGNORECASE)
            and re.search(r"\b(?:harvest|shatter|swath|straight[- ]?cut|direct combin)\w*\b", haystack)
        )
        named_study_reference = bool(
            interpretation and str(primary_intent or "") == "exam_review"
            and getattr(doc, "retrieval_policy", "") == "context_only"
            and getattr(doc, "answer_role", "") == "reference_context"
            and getattr(doc, "transfer_scope", "") == "general_explanation_or_named_study_only"
            and getattr(doc, "applicability_boundary", "")
            and doc_countries.intersection(query_countries)
        )
        has_unrecognized_subdivision = bool(
            query_jurisdictions
            and not query_subdivisions
            and any(_normalize_explicit_country(value) is None for value in query_jurisdictions)
        )
        doc_policy = str(getattr(doc, "retrieval_policy", "standard") or "standard").strip().lower()
        doc_transfer_scope = str(getattr(doc, "transfer_scope", "") or "").strip().lower()
        canada_wide_provincial_context = bool(
            signals.country == "canada"
            and not query_subdivisions
            and not has_unrecognized_subdivision
            and "canada" in doc_countries
            and doc_transfer_scope != "general_explanation_or_named_study_only"
            and (
                doc_policy == "context_only"
                or str(primary_intent or "").lower() not in {"fertility_rate", "product_label"}
            )
        )
        if (
            doc_subdivisions
            and query_countries
            and not query_subdivisions
            and not country_only_canola_harvest_transfer
            and not named_study_reference
            and not canada_wide_provincial_context
        ):
            return "jurisdiction_too_specific"

    brassica_rejection = brassica_pathogen_rejection_reason(
        doc,
        signals.query_text,
        query_crops=signals.crops,
    )
    if brassica_rejection is not None:
        return brassica_rejection

    title_crops = set(_extract_crops(title_tags))
    declared_crops = {
        crop
        for value in getattr(doc, "crops", ()) or ()
        for crop in (_extract_crops(str(value).lower()) or (str(value).strip().lower(),))
        if crop and crop not in _GENERIC_CROP_CONTEXT and crop not in _CROP_SCOPE_WILDCARDS
    }
    doc_crops = title_crops | declared_crops
    if (
        source_type == "applied_guidance"
        and not (signals.jurisdictions or signals.country or signals.regional_terms)
        and not signals.crops
        and _is_subdivision_scoped_applied_doc(doc)
    ):
        specific_title_crops = title_crops - _BROAD_CROP_GROUPS
        specific_doc_crops = doc_crops - _BROAD_CROP_GROUPS
        has_broad_crop_group = bool(doc_crops & _BROAD_CROP_GROUPS)
        if (specific_title_crops and len(specific_title_crops) <= 2) or (
            specific_doc_crops and len(specific_doc_crops) <= 2 and not has_broad_crop_group
        ):
            return "unscoped_provincial_crop_bulletin"
    generic_specialty_doc = "specialty crop" in title_tags or "specialty-crop" in title_tags or "vegetable" in title_tags
    specialty_query = bool(set(signals.crops) & _SPECIALTY_CROPS)
    brassica_clubroot_compatible = bool(
        _CLUBROOT_PATHOGEN_RE.search(_doc_identity_text(doc))
        and (set(signals.crops) & _BRASSICA_HOST_CROPS)
    )
    if (
        signals.crops
        and doc_crops
        and doc_crops.isdisjoint(signals.crops)
        and not (generic_specialty_doc and specialty_query)
        and not brassica_clubroot_compatible
        and not named_regional_product_interpretation
    ):
        return "crop_mismatch"
    if (
        signals.primary_crop
        and doc_crops
        and signals.primary_crop not in doc_crops
        and str(primary_intent or "") in {"plant_health", "product_label", "crop_management"}
        and not (generic_specialty_doc and specialty_query)
        and not brassica_clubroot_compatible
        and not named_regional_product_interpretation
    ):
        return "primary_crop_mismatch"

    doc_topics = set(_topic_families(title_tags.replace("_", " ")))
    title = str(getattr(doc, "title", "")).lower()
    title_topics = set(_topic_families(title.replace("_", " ")))
    if source_type == "regional_environment_profile":
        doc_topics.add("regional")
        title_topics.add("regional")
    query = signals.query_text.lower()
    if re.search(r"\bfurrow[- ]irrigat", query) and re.search(
        r"\b(?:sprinkler|pivot|nozzle|drip emitter)\b", title_tags
    ) and not re.search(r"\bfurrow|surface irrigation\b", title_tags):
        return "irrigation_system_mismatch"
    if re.search(r"\b(?:volumetric water content|soil[- ]moisture sensor|sensor reading|VWC)\b", query, re.IGNORECASE) and re.search(
        r"\b(?:flood|submerg|ponding|pollination|salinity|sodicity)\b", title_tags
    ):
        return "decision_context_mismatch"
    if re.search(r"\bspring wheat\b", query) and re.search(r"\bwinter wheat\b", title_tags):
        return "crop_class_mismatch"
    if re.search(r"\b(?:freeze|freezing|frozen|frost)\s+(?:injury|damage)\b", title_tags) and not re.search(
        r"\b(?:freeze|freezing|frozen|frost|cold injury|cold damage|low[- ]temperature injury)\b",
        query,
    ):
        return "decision_context_mismatch"
    if re.search(r"\b(?:sorghum[- ]?sudan(?:grass)?|sudangrass)\b", query) and re.search(
        r"\b(?:frost|drought|regrowth|graz|feed|hay)\w*\b", query
    ) and re.search(r"\b(?:mycotoxin|grain mold|lot segregation)\b", title_tags) and not re.search(
        r"\b(?:prussic|hydrocyanic|nitrate|forage)\b", title_tags
    ):
        return "forage_hazard_mismatch"
    if re.search(r"\bvariable[- ]rate\s+P\s*(?:and|&)\s*K\b", signals.query_text, re.IGNORECASE) and re.search(
        r"\bnitrogen\b", title_tags
    ) and not re.search(r"\b(?:phosphorus|potassium|P and K)\b", title_tags, re.IGNORECASE):
        return "nutrient_entity_mismatch"
    if re.search(r"\b(?:fresh[- ]market|strawberr|leafy greens?)\b", query) and re.search(
        r"\b(?:field heat|cool|harvest|preharvest)\w*\b", query
    ) and re.search(r"\b(?:grain|kernel|ear mold|mycotoxin|sidewall|compaction|planting|seedbed)\b", title_tags):
        return "crop_system_mismatch"
    irrigation_context = _has_irrigation_context(signals)
    if (
        str(primary_intent or "").startswith("fertility")
        and re.search(r"\b(irrigation|chemigation|fertigation)\b", title)
        and not irrigation_context
    ):
        return "topic_mismatch"
    if re.search(r"\b(sandy|coarse[- ]textured)\b", title) and not any(
        term in signals.query_terms for term in ("sand", "sandy", "coarse", "coarse-textured")
    ):
        return "soil_context_mismatch"
    if re.search(r"\b(irrigation[- ]water|chemigation|applied water|flowmeter)\b", title) and not irrigation_context:
        return "topic_mismatch"
    for exclusive_topic in ("seed_treatment", "cover_crop", "precision", "economics"):
        if (
            exclusive_topic in title_topics
            and exclusive_topic not in signals.topics
            and not country_only_canola_harvest_transfer
        ):
            return "topic_mismatch"
    exclusive_domains = {"fertility", "disease", "insect", "weed", "product"}
    doc_exclusive_domains = title_topics & exclusive_domains
    query_exclusive_domains = set(signals.topics) & exclusive_domains
    if doc_exclusive_domains and query_exclusive_domains and doc_exclusive_domains.isdisjoint(query_exclusive_domains):
        forage_safety_bridge = bool(
            "fertility" in doc_exclusive_domains
            and "sorghum" in signals.crops
            and re.search(r"\b(?:forage|prussic|hydrocyanic|nitrate)\b", title_tags)
            and re.search(r"\b(?:frost|drought|regrowth|graz|feed|hay)\w*\b", query)
        )
        if not forage_safety_bridge:
            return "topic_mismatch"
    comparison_topics = title_topics or doc_topics
    primary_topics = _primary_topic_families(primary_intent, signals)
    if (
        primary_topics
        and title_topics
        and title_topics.isdisjoint(primary_topics)
        and not named_regional_product_interpretation
        and not country_only_canola_harvest_transfer
    ):
        return "primary_topic_mismatch"
    if (
        signals.topics
        and comparison_topics
        and comparison_topics.isdisjoint(signals.topics)
        and not (source_type == "regional_environment_profile" and signals.regional_terms)
        and not named_regional_product_interpretation
        and not country_only_canola_harvest_transfer
    ):
        return "topic_mismatch"
    title_pests = set(_pest_entities(title))
    if title_pests and title_pests.isdisjoint(signals.pest_entities):
        return "pest_entity_mismatch"
    has_agronomic_focus = bool(signals.topics or signals.crops or signals.pest_entities)
    if (
        not title_topics
        or (not has_agronomic_focus and not signals.regional_terms and not signals.jurisdictions)
    ) and source_type != "boundary":
        title_terms = set(_graph_meaningful_terms(title.replace("_", " ")))
        # A publication title is metadata, not an exhaustive description of
        # every passage. Require corroborating content overlap before relaxing
        # a title-only mismatch; jurisdiction and domain gates still apply.
        relevance_terms = (
            set(signals.query_terms)
            | set(_graph_meaningful_terms(signals.query_text))
            | set(_graph_meaningful_terms(explanation_focus_query(signals.query_text)))
        )
        doc_text_raw = str(getattr(doc, "text", ""))
        content_overlap = set(_graph_meaningful_terms(doc_text_raw)) & relevance_terms
        literal_acronyms = {term.lower() for term in re.findall(r"\b[A-Z]{2,8}s?\b", signals.query_text)}
        acronym_match = bool(content_overlap & literal_acronyms)
        unit_match = bool(
            has_agronomic_focus
            and (
                set(m.lower() for m in _GRAPH_SHORT_TERM_RE.findall(signals.query_text))
                & set(m.lower() for m in _GRAPH_SHORT_TERM_RE.findall(doc_text_raw))
            )
        )
        pure_unit_terms = frozenset({"lb/ac", "kg/ha", "ds/m", "ppm"})
        content_overlap = {
            term
            for term in content_overlap
            if (len(term) >= 5 or term in _SHORT_AGRO_TERMS)
            and (has_agronomic_focus or term not in pure_unit_terms)
            and term not in {
                "about", "their", "there", "these", "those", "which", "would", "could", "should",
                "first", "second", "number", "values", "value", "reports", "report",
                "different", "compare", "comparison", "available", "following", "using",
            }
        }
        if (
            title_terms
            and title_terms.isdisjoint(relevance_terms)
            and len(content_overlap) < 2
            and not acronym_match
            and not unit_match
        ):
            return "lexical_topic_mismatch"

    us_federal = any(
        term in haystack
        for term in (
            "nrcs",
            "ssurgo",
            "soil data access",
            "usda nass",
            "quick stats",
            "cropland data layer",
            "epa.gov",
            "mlra",
            "census of agriculture",
            "openet",
        )
    )
    canadian_federal = any(term in haystack for term in ("aafc", "agriculture and agri-food canada", "canada.ca", "cansis"))
    jurisdiction_sensitive = source_type in {"regional_environment_profile", "boundary"}
    if signals.country == "canada" and us_federal and not cross_border_analogue:
        return "jurisdiction_mismatch"
    if jurisdiction_sensitive and signals.country == "united states" and canadian_federal:
        return "jurisdiction_mismatch"
    return None


def _cross_border_analogue_allowed(doc: Any, signals: QueryContextSignals) -> bool:
    """Permit explicit, non-prescriptive US ecological analogues for Canada.

    This is intentionally narrower than generic cross-jurisdiction transfer.
    The document must be a row- and corpus-bounded regional profile, and the
    user must explicitly ask for an NRCS/MLRA/ecological-site analogue. It can
    never authorize a Canadian rate, threshold, diagnosis, product use, or law.
    """

    if signals.country != "canada" or not signals.regional_context_requested:
        return False
    if str(getattr(doc, "source_type", "")).lower() != "regional_environment_profile":
        return False
    if str(getattr(doc, "retrieval_policy", "")).lower() != "context_only":
        return False
    if str(getattr(doc, "transfer_scope", "")).lower() != "cross_border_analogue":
        return False
    return bool(
        re.search(
            r"\b(?:nrcs|usda|mlra|major land resource area|ecological site|"
            r"cross[- ]border|u\.?s\.? analogue|american analogue)\b",
            signals.query_text,
            re.IGNORECASE,
        )
    )


from functools import lru_cache


@lru_cache(maxsize=2048)
def _compiled_word_regex(term: str, ignorecase: bool = False) -> re.Pattern[str]:
    return re.compile(rf"\b{re.escape(term)}\b", re.IGNORECASE if ignorecase else 0)


def _extract_crops(text: str) -> tuple[str, ...]:
    found: list[tuple[int, int, str]] = []
    for alias_order, (canonical, aliases) in enumerate(_CROP_ALIASES):
        positions = [
            match.start()
            for alias in aliases
            if (match := _compiled_word_regex(alias, True).search(text)) is not None
        ]
        if positions:
            found.append((min(positions), alias_order, canonical))
    return tuple(canonical for _, _, canonical in sorted(found))


_TOPIC_FAMILY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("seed_treatment", r"\b(seed[- ]treatment|treated[- ]seed|seed-applied)\b|\b(?:insecticide|fungicide)[- ]treated\s+seed\b"),
        ("cover_crop", r"\bcover[- ]crops?\b"),
        ("fertility", r"\b(nitrogen|nitrate|phosphorus|potassium|sul(?:f|ph)ur|boron|zinc|lime|aglime|calcium|urea|nodulat\w*|inocul\w*|top[- ]?dress\w*|side[- ]?dress\w*|ppm|bitter pit|blossom[- ]end rot|tipburn|fertility|fertilizer|fertiliser|manure|nutrient|soil tests?)\b|\bP\s*(?:and|&)\s*K\b"),
        ("soil_water", r"\b(drainage|compaction|irrigat(?:e|ed|ing|ion)|infiltration|salin(?:e|ity)|sodic(?:ity)?|solonetzic|saline seep|salt crust|alkali|gypsum|water table|erosion|runoff|leaching|soil water|soil moisture|rainfall|heavy rain|wet soil|seed[- ]zone|seedbed|trafficability|sidewall smearing|water[- ]quality|riparian|buffer)\b"),
        ("disease", r"\b(disease|pathogen|fungicide|leaf spot|root rot|mold|mould|fungus|rust|blight|clubroot|blackleg|sclerotinia|fusarium|ascochyta|anthracnose|chlorosis|galls?|cankers?|lesions?|spores?|mildew|scab|smut|ergot|wilt|nematodes?|nematicide|plant diagnosis|photo diagnosis|diagnostic sample)\b"),
        ("insect", r"\b(aphids?|insects?|pests?|caterpillars?|moths?|flea beetles?|beetles?|midge|armyworms?|grasshoppers?|cutworms?|wireworms?|trap captures?|fruit injury|defoliat\w*|leaf[- ]feed\w*|rootworms?|silk clipping|insecticide|beneficial|natural enemies|economic threshold|ipm|pest management|integrated pest)\b"),
        ("weed", r"\b(weeds?|waterhemp|pigweed|ryegrass|volunteer canola|burndown|glyphosate|herbicide|preemergence|residual activation|control failure|resistance management|mode of action|site of action)\b"),
        ("product", r"\b(sprays?|spraying|drift|pesticide|herbicide|glyphosate|fungicide|insecticide|label|tank mix|application window|application record)\b"),
        ("precision", r"\b(variable-rate|variable rate|prescription|yield map|precision|check strip|trial design)\b"),
        ("economics", r"\b(econom\w*|roi|net returns?|return on investment|partial budget|profit\w*|payback|costs?|prices?|revenue|stochastic budget)\b"),
        ("regional", r"\b(mlra|ecoregion|ecological site|soil survey|soil map|map-unit|map unit|regional context)\b"),
        ("field_data", r"\b(source availability|adapter|geometry|shapefile|geojson|field-specific public|source card|provenance)\b"),
        ("produce_safety", r"\b(produce[- ]safety|food[- ]safety|crop[- ]contact water|agricultural water|water intake)\b"),
        ("transplant_establishment", r"\b(transplants?|root[- ]bound|root ball|hardening|transplant shock)\b"),
        ("planting_establishment", r"\b(seed[- ]zone|seedbed|planting depth|trafficability|sidewall smearing|stand establishment)\b"),
        ("crop_management", r"\b(variety|hybrid|cultivar|planting|replant|harvest|postharvest|field heat|cold chain|cooling|storage|forage|fourrages?|pâturages?|grazing|livestock|stand establishment|seed quality|germination|vigor|standability|crop stage|specialty[- ]crop|vegetable|leafy greens?|market quality|transplants?|root[- ]bound|root ball|hardening)\b"),
    )
)


def _topic_families(text: str) -> tuple[str, ...]:
    return tuple(name for name, pattern in _TOPIC_FAMILY_PATTERNS if pattern.search(text))


_SALINITY_SODICITY_QUERY_PATTERN = re.compile(
    r"\b(?:salin(?:e|ity)|sodic(?:ity)?|electrical conductivity|ec_?e|sodium adsorption ratio|\bsar\b|\besp\b)\b",
    re.IGNORECASE,
)


def _primary_topic_families(primary_intent: str | None, signals: QueryContextSignals) -> set[str]:
    intent = str(primary_intent or "").lower()
    salinity_query = bool(_SALINITY_SODICITY_QUERY_PATTERN.search(signals.query_text))
    if intent == "product_label" and "fertility" in signals.topics and "product" not in signals.topics:
        families = {"fertility"}
        if salinity_query:
            families.add("soil_water")
        if "precision" in signals.topics:
            families.update(set(signals.topics) & {"precision", "economics"})
        return families
    if intent.startswith("fertility"):
        families = {"fertility"}
        if salinity_query:
            families.add("soil_water")
        if "precision" in signals.topics:
            families.update(set(signals.topics) & {"precision", "economics"})
        return families
    if intent == "soil_water":
        return {"soil_water", "cover_crop", "regional"}
    if intent == "plant_health":
        families = set(signals.topics) & {"disease", "insect", "weed"}
        if salinity_query and families:
            families.add("soil_water")
        return families
    if intent in {"product_label", "seed_treatment"}:
        return ({"product", "seed_treatment"} | (set(signals.topics) & {"disease", "insect", "weed"}))
    if intent == "crop_management":
        specific_lanes = set(signals.topics) & {"produce_safety", "transplant_establishment", "planting_establishment"}
        if specific_lanes:
            families = {"crop_management", *specific_lanes}
        else:
            multi_domain = set(signals.topics) & {"fertility", "soil_water", "disease", "insect", "weed", "product", "produce_safety", "transplant_establishment", "planting_establishment"}
            families = ({"crop_management"} | multi_domain) if len(multi_domain) >= 3 else {"crop_management"}
        if salinity_query:
            families.add("soil_water")
        return families
    if intent == "field_data":
        return {"field_data", "regional"} | (set(signals.topics) & {"precision", "economics", "fertility", "soil_water"})
    return set()


def _meaningful_terms(text: str) -> tuple[str, ...]:
    stop = {
        "about", "actual", "advice", "agent", "and", "answer", "before", "change", "check", "context", "crop",
        "decision", "evidence", "field", "first", "grower", "likely", "management", "public", "question",
        "recommend", "should", "support", "the", "user", "what", "when", "where", "which", "with", "without",
    }
    return tuple(
        dict.fromkeys(
            token
            for token in re.findall(r"[a-z][a-z0-9-]{2,}", text.lower())
            if token not in stop
        )
    )


def _has_irrigation_context(signals: QueryContextSignals) -> bool:
    return any(term.startswith("irrigat") for term in signals.query_terms)


_PEST_ENTITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("aphid", r"\baphids?\b"),
        ("nematode", r"\b(?:nematodes?|nematicide)\b"),
        ("wireworm", r"\bwireworms?\b"),
        ("cutworm", r"\bcutworms?\b"),
        ("armyworm", r"\barmyworms?\b"),
        ("maggot", r"\bmaggots?\b"),
        ("beetle", r"\bbeetles?\b"),
        ("mite", r"\bmites?\b"),
        ("thrips", r"\bthrips\b"),
        ("moth", r"\bmoths?\b"),
        ("waterhemp", r"\bwaterhemp\b"),
        ("palmer amaranth", r"\bpalmer amaranth\b"),
        ("pigweed", r"\bpigweeds?\b"),
        ("kochia", r"\bkochia\b"),
        ("ryegrass", r"\bryegrass\b"),
        ("grassy weed", r"\bgrassy weeds?\b"),
    )
)


def _pest_entities(text: str) -> tuple[str, ...]:
    return tuple(name for name, pattern in _PEST_ENTITY_PATTERNS if pattern.search(text))


def _extract_jurisdictions(text: str) -> tuple[tuple[str, ...], str | None]:
    upper = text.upper()
    canadian = _canadian_jurisdictions_in_text(text)
    united_states = _jurisdictions_in_text(upper, US_STATE_NAME_TO_ALPHA)
    if canadian:
        return _ordered_unique(canadian), "canada"
    if united_states:
        return _ordered_unique(united_states), "united states"
    if re.search(r"\b(?:CANADA|CANADIAN)\b", upper):
        return (), "canada"
    if re.search(r"\b(?:UNITED STATES|U\.S\.|USA|AMERICAN)\b", upper):
        return (), "united states"
    return (), None


def _named_jurisdiction_spans(text: str) -> tuple[tuple[int, str, str, int], ...]:
    """Locate named provinces/states without treating a cited source as target."""

    spans: list[tuple[int, str, str, int]] = []
    for country, names in (("canada", CANADIAN_PROVINCE_NAMES_TO_CODE), ("united states", US_STATE_NAME_TO_ALPHA)):
        for name in names:
            for match in _compiled_word_regex(name, True).finditer(text):
                spans.append((match.start(), name.lower(), country, match.end()))
    return tuple(sorted(spans))


def _inferred_destination_jurisdiction(
    text: str,
    spans: tuple[tuple[int, str, str, int], ...],
    *,
    require_multiple: bool = True,
) -> tuple[str, str] | None:
    """Use explicit operation-site grammar when a source and field are named."""

    if not spans or (require_multiple and len({name for _, name, _, _ in spans}) < 2):
        return None
    scored: list[tuple[int, int, str, str]] = []
    for start, name, country, end in spans:
        left = text[max(0, start - 100):start].lower()
        right = text[end:end + 50].lower()
        score = 0
        if re.search(r"\b(?:my|our)\b[^.!?]{0,85}$", left):
            score += 3
        if re.search(r"\b(?:i|we)\s+(?:farm|grow|operate|raise|manage|run|own)\b[^.!?]{0,80}\b(?:in|near|on|at)\s+(?:\w+\s+){0,2}$", left):
            score += 5
        if re.match(r"\s+(?:\w+\s+){0,2}(?:farm|field|dairy|crop|enterprise|operation|orchard|ranch|grower|farmer|producer)\b", right):
            score += 4
        if re.search(r"\b(?:farm|field|dairy|crop|enterprise|operation|orchard|ranch|grower|farmer|producer)\b[^.!?]{0,30}\b(?:in|near|on|at)\s+(?:\w+\s+){0,2}$", left):
            score += 3
        if re.match(r"\s+(?:\w+[ -]){0,3}(?:guide|chart|worksheet|table|budget|example|label|publication|report)\b", right):
            score -= 4
        scored.append((score, -start, name, country))
    best = max(scored)
    return (best[2], best[3]) if best[0] >= 3 and sum(item[0] == best[0] for item in scored) == 1 else None


def _inferred_owned_country(text: str) -> str | None:
    """Resolve an owned field's country when a foreign province/state is cited."""

    country_pattern = r"(?P<country>U\.?S\.?A?\.?|United States|American|Canada|Canadian)"
    site_pattern = r"(?:farm|field|crop|dairy|operation|orchard|ranch)"
    patterns = (
        rf"\b(?:my|our|the|this)\s+{country_pattern}\s+{site_pattern}\b",
        rf"\b(?:my|our|the|this)\s+(?:\w+\s+){{0,2}}{site_pattern}\s+in\s+(?:the\s+)?{country_pattern}\b",
    )
    found = [match.group("country").lower() for pattern in patterns for match in re.finditer(pattern, text, re.IGNORECASE)]
    countries = {"canada" if value.startswith("canad") else "united states" for value in found}
    return next(iter(countries)) if len(countries) == 1 else None


def _unrecognized_operation_site(text: str) -> bool:
    """Resolve the first farm-site location, then immediate conjoined sites.

    A later ``in spring`` or ``in dry years`` is not a second operation site.
    Ambiguous multiple sites and explicitly foreign sites remain unknown.
    """

    place = (
        r"[A-Za-z-]+(?:\s+(?!(?:and|or|but|with|using|from|about|under|after|before|"
        r"following|according|looking)\b)[A-Za-z-]+){0,3}"
    )
    patterns = (
        rf"\b(?:I|we)\s+(?:farm|grow|operate|raise|manage)\b[^.!?]{{0,75}}?\b(?:in|near|at)\s+(?P<place>{place})",
        rf"\b(?:my|our)\s+(?:farms?|fields?|crops?|dairy|operations?|orchards?|ranches?)\b[^.!?]{{0,75}}?\b(?:in|near|at)\s+(?P<place>{place})",
    )
    locations: list[str] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            locations.append(match.group("place"))
            tail = text[match.end():]
            conjoined = re.match(
                r"\s+(?:and|or)\s+(?:also\s+)?(?P<preposition>in\s+)?"
                r"(?P<place>[A-Za-z-]+(?:\s+[A-Za-z-]+){0,3})",
                tail,
                re.IGNORECASE,
            )
            if conjoined:
                second = conjoined.group("place")
                first_token = second.split()[0]
                if (
                    first_token.lower() not in _NON_SITE_CONJOINED_PREFIXES
                ):
                    locations.append(second)
    # A named foreign demonym before an owned farm is also a site cue.
    # Common descriptive farm adjectives stay outside this narrow test.
    owned_demonyms = re.finditer(
        r"\b(?:my|our)\s+(?P<place>[A-Za-z-]+(?:\s+[A-Za-z-]+){0,2})\s+"
        r"(?:farms?|fields?|dairy|crops?|operations?|orchards?|ranches?)\b",
        text,
        re.IGNORECASE,
    )
    owned_scopes: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for match in owned_demonyms:
        place = match.group("place")
        countries, subdivisions = _normalize_jurisdiction_scope((place,))
        if not countries and (
            place[0].isupper()
            or re.search(r"(?:ian|ican|ese|ish)\b", place, re.IGNORECASE)
        ):
            return True
        if countries:
            owned_scopes.add((tuple(sorted(countries)), tuple(sorted(subdivisions))))
    if len(owned_scopes) > 1:
        return True
    for match in re.finditer(
        r"\b(?:my|our)\s+(?P<first>[A-Za-z-]+(?:\s+[A-Za-z-]+){0,2})\s+"
        r"(?:and|or)\s+(?P<second>[A-Za-z-]+(?:\s+[A-Za-z-]+){0,2})\s+"
        r"(?:farms?|fields?|operations?|orchards?|ranches?)\b",
        text,
        re.IGNORECASE,
    ):
        first_scope = _normalize_jurisdiction_scope((match.group("first"),))
        second_scope = _normalize_jurisdiction_scope((match.group("second"),))
        if not first_scope[0] or not second_scope[0] or first_scope != second_scope:
            return True
    if not locations:
        return False
    normalized: set[tuple[tuple[str, ...], tuple[str, ...]]] = set()
    for location in locations:
        countries, subdivisions = _normalize_jurisdiction_scope((location,))
        if not countries:
            return True
        normalized.add((tuple(sorted(countries)), tuple(sorted(subdivisions))))
    return len(normalized) > 1


def _canadian_jurisdictions_in_text(text: str) -> tuple[str, ...]:
    upper = text.upper()
    found: list[tuple[int, str]] = []
    for name in CANADIAN_PROVINCE_NAMES_TO_CODE:
        match = _compiled_word_regex(name, False).search(upper)
        if match is not None:
            found.append((match.start(), name.lower()))
    for alias, canonical_name in CANADIAN_PROVINCE_NAME_ALIASES.items():
        match = _compiled_word_regex(alias, False).search(upper)
        if match is not None:
            found.append((match.start(), canonical_name.lower()))
    for alias, name in CANADIAN_PROVINCE_TEXT_ALIASES.items():
        match = _compiled_word_regex(alias, False).search(text)
        if match is not None:
            found.append((match.start(), name))
    return _ordered_unique(name for _, name in sorted(found))


def _jurisdictions_in_text(text: str, names_to_code: dict[str, str]) -> tuple[str, ...]:
    found: list[tuple[int, str]] = []
    for name in names_to_code:
        match = _compiled_word_regex(name, False).search(text)
        if match is not None:
            found.append((match.start(), name.lower()))
    return tuple(name for _, name in sorted(found))


def _normalize_explicit_country(value: str) -> str | None:
    normalized = value.casefold().replace(".", "").strip()
    if normalized in {"canada", "canadian", "ca", "can"}:
        return "canada"
    if normalized in {"united states", "united states of america", "us", "usa", "american"}:
        return "united states"
    return None


def _normalize_iso_subdivision(value: str) -> tuple[str, str] | None:
    """Recognize exact CA-/US- subdivisions without inventing unknown codes."""
    prefix, separator, code = value.upper().partition("-")
    if separator and prefix == "CA":
        names = CANADIAN_PROVINCE_NAMES_TO_CODE
        country = "canada"
    elif separator and prefix == "US":
        names = US_STATE_NAME_TO_ALPHA
        country = "united states"
    else:
        return None
    return next(((country, name.lower()) for name, alpha in names.items() if alpha == code), None)


def _normalize_jurisdiction_scope(values: Iterable[str]) -> tuple[set[str], set[str]]:
    countries: set[str] = set()
    subdivisions: set[str] = set()
    canadian_codes = {code: name.lower() for name, code in CANADIAN_PROVINCE_NAMES_TO_CODE.items()}
    us_codes = {code: name.lower() for name, code in US_STATE_NAME_TO_ALPHA.items()}
    for value in values:
        raw = str(value).strip()
        if not raw:
            continue
        upper = raw.upper()
        iso_subdivision = _normalize_iso_subdivision(upper)
        if iso_subdivision:
            countries.add(iso_subdivision[0])
            subdivisions.add(iso_subdivision[1])
            continue
        if re.search(r"\b(?:CANADA|CANADIAN)\b", upper):
            countries.add("canada")
        if re.search(r"\b(?:UNITED STATES|U\.S\.|USA|AMERICAN)\b", upper):
            countries.add("united states")
        for name, code in CANADIAN_PROVINCE_NAMES_TO_CODE.items():
            if upper == code or re.search(rf"\b{re.escape(name)}\b", upper):
                countries.add("canada")
                subdivisions.add(canadian_codes[code])
        for alias, canonical_name in CANADIAN_PROVINCE_NAME_ALIASES.items():
            if upper == alias or re.search(rf"\b{re.escape(alias)}\b", upper):
                countries.add("canada")
                subdivisions.add(canonical_name.lower())
        for name, code in US_STATE_NAME_TO_ALPHA.items():
            if upper == code or re.search(rf"\b{re.escape(name)}\b", upper):
                countries.add("united states")
                subdivisions.add(us_codes[code])
    return countries, subdivisions


def _applicable_query_jurisdictions(signals: QueryContextSignals) -> tuple[str, ...]:
    explicit_field_jurisdiction = _clean(
        signals.field_context.get("province_state")
        or signals.field_context.get("province")
        or signals.field_context.get("state")
        or signals.field_context.get("jurisdiction")
    )
    if explicit_field_jurisdiction:
        return tuple(signals.target_jurisdictions)
    if _cross_jurisdiction_comparison_requested(signals.query_text):
        return tuple(signals.jurisdictions)
    return tuple(signals.target_jurisdictions)


def _cross_jurisdiction_comparison_requested(text: str) -> bool:
    lower = text.lower()
    comparison_action = re.search(
        r"\b(compare|comparison|transfer|interpret|adapt|apply|use|used|using)\b",
        lower,
    )
    source_artifact = re.search(
        r"\b(table|guide|guidance|recommendation|calibration|source|material)\b",
        lower,
    )
    return bool(comparison_action and source_artifact)


def _extract_place_terms(text: str) -> tuple[str, ...]:
    terms: list[str] = []
    for match in re.finditer(r"(?:^|\n)\s*(?:place|location|region)\s*:\s*([^\n]+)", text, re.IGNORECASE):
        terms.extend(part.strip().lower() for part in match.group(1).split(",") if len(part.strip()) >= 3)
    for match in re.finditer(
        r"\bnear\s+(?:the\s+)?([A-Z][A-Za-z.'-]*(?:\s+(?:(?:of|the)\s+)?[A-Z][A-Za-z.'-]*){0,4})",
        text,
    ):
        terms.append(match.group(1).strip().lower())
    for match in re.finditer(
        r"\b(?:in|within)\s+(?:the\s+)?([A-Z][A-Za-z]+(?:\s+[A-Z][A-Za-z]+){1,4}\s+"
        r"(?:Valley|Plain|Plateau|Basin|Delta|Prairie|Region|Zone|Lobe))\b",
        text,
    ):
        terms.append(match.group(1).strip().lower())
    return _ordered_unique(terms)


def _doc_text(doc: Any) -> str:
    return " ".join(
        [
            str(getattr(doc, "doc_id", "")),
            str(getattr(doc, "title", "")),
            str(getattr(doc, "text", "")),
            str(getattr(doc, "source", "")),
            " ".join(str(item) for item in getattr(doc, "tags", ()) or ()),
        ]
    ).lower()


def _ordered_unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value.strip().lower() for value in values if value and value.strip()))


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""

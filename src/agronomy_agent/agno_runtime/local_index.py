from __future__ import annotations

import json
import math
import pickle
import re
import shutil
import tempfile
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from functools import lru_cache
from heapq import nlargest
from pathlib import Path
from typing import Any, Iterable, Mapping

from agronomy_agent.paths import minimized_path_reference


TOKEN_RE = re.compile(r"4[rR]\b|[^\W\d_][\w-]*", re.UNICODE)
MLRA_CODE_RE = re.compile(r"\b0?(\d{2,3}[A-Za-z])\b")
_POSSESSIVE_RE = re.compile(r"(?<=[^\W\d_])['’]s\b", re.UNICODE)
_FRENCH_ELISION_RE = re.compile(
    r"(?<![^\W\d_])(?:qu|[ldscjnm])['’](?=[^\W\d_])",
    re.IGNORECASE | re.UNICODE,
)
_UNIT_LB_AC_RE = re.compile(r"\blb\s*/\s*ac\b", re.IGNORECASE)
_UNIT_KG_HA_RE = re.compile(r"\bkg\s*/\s*ha\b", re.IGNORECASE)
_UNIT_DS_M_RE = re.compile(r"\bds\s*/\s*m\b", re.IGNORECASE)
_UNIT_OM_PCT_RE = re.compile(r"\bom%", re.IGNORECASE)
INDEX_CACHE_VERSION = "agno_lexical_index_v22_bm25f"
BM25F_K1 = 1.2
BM25F_W_TITLE = 2.8
BM25F_W_META = 1.8
BM25F_W_BODY = 1.0
BM25F_B_TITLE = 0.5
BM25F_B_META = 0.5
BM25F_B_BODY = 0.75
BM25F_BIGRAM_TITLE_BOOST = 0.24
BM25F_BIGRAM_BODY_BOOST = 0.18
DEFAULT_QUERY_EXPANSION_WEIGHT = 0.40
LOW_SIGNAL_SCORING_IDF = 0.25
HIGH_FANOUT_SCORING_RATIO = 0.35
HIGH_FANOUT_SCORING_MIN_POSTINGS = 1000
DIRECT_SCORING_ALWAYS_ELIGIBLE_DOCS = 64
DIRECT_SCORING_MAX_ELIGIBLE_DOCS = 512
DIRECT_SCORING_COST_RATIO = 0.75
STATIC_FILTER_CACHE_MAX_ENTRIES = 512
QUERY_SCORING_PLAN_CACHE_MAX_ENTRIES = 512
QUERY_FOCUS_ELIGIBLE_CACHE_MAX_ENTRIES = 512
REGIONAL_MLRA_ELIGIBLE_CACHE_MAX_ENTRIES = 512
NAMESPACE_PREFILTER_MIN_ELIGIBLE_DOCS = 65
NAMESPACE_PREFILTER_MIN_MATCHES = 8
QUERY_FOCUS_NAMESPACE_PREFILTER_MIN_MATCHES = 8
AGRO_SHORT_TOKENS = frozenset(
    {
        "ph",
        "ec",
        "n",
        "p",
        "k",
        "s",
        "zn",
        "cu",
        "mn",
        "fe",
        "cl",
        "ca",
        "mg",
        "om",
        "lb",
        "ac",
        "kg",
        "ha",
        "bu",
        "4r",
    }
)
_PROTECTED_STEM_TOKENS = frozenset(
    {
        *AGRO_SHORT_TOKENS,
        "no3",
        "nh4",
        "so4",
        "p2o5",
        "k2o",
        "n2o",
        "om_pct",
        "lb_ac",
        "kg_ha",
        "ds_m",
        "ppm",
        "sar",
        "esp",
        "cec",
        "tkw",
        "fhb",
        "idc",
        "vra",
        "phi",
        "rei",
        "pmra",
        "ipm",
        "mlra",
        "aafc",
        "nrcs",
        "nass",
        "cdl",
        "slc",
        "vsmb",
        "ndvi",
        "roi",
    }
)
KNOWLEDGE_BUCKET_ALIASES: dict[str, tuple[str, ...]] = {
    "farmer_knowledge": ("farmer_knowledge", "canadian_official_guidance"),
    "regional_environment_context": ("regional_environment_context", "canadian_official_guidance"),
    "canadian_official_guidance": (
        "canadian_official_guidance",
        "farmer_knowledge",
        "regional_environment_context",
    ),
}
STOPWORDS = {
    "a",
    "about",
    "above",
    "after",
    "again",
    "all",
    "also",
    "am",
    "an",
    "and",
    "any",
    "are",
    "as",
    "at",
    "be",
    "been",
    "before",
    "being",
    "below",
    "between",
    "both",
    "but",
    "by",
    "can",
    "could",
    "did",
    "do",
    "does",
    "during",
    "each",
    "else",
    "few",
    "for",
    "from",
    "further",
    "had",
    "has",
    "have",
    "he",
    "here",
    "how",
    "i",
    "if",
    "in",
    "into",
    "is",
    "it",
    "its",
    "just",
    "may",
    "me",
    "might",
    "more",
    "most",
    "must",
    "my",
    "near",
    "need",
    "no",
    "nor",
    "not",
    "of",
    "off",
    "on",
    "once",
    "only",
    "onto",
    "or",
    "other",
    "our",
    "out",
    "over",
    "own",
    "per",
    "same",
    "shall",
    "should",
    "so",
    "some",
    "such",
    "than",
    "that",
    "the",
    "their",
    "them",
    "then",
    "there",
    "these",
    "they",
    "this",
    "those",
    "through",
    "to",
    "too",
    "under",
    "up",
    "us",
    "verify",
    "versus",
    "very",
    "vs",
    "was",
    "we",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "whom",
    "whose",
    "why",
    "will",
    "with",
    "would",
    "you",
    "your",
    "avec",
    "avant",
    "comment",
    "dans",
    "des",
    "dois",
    "doit",
    "est",
    "les",
    "pour",
    "pourquoi",
    "quelle",
    "quelles",
    "quels",
    "sont",
    "une",
    "vérifier",
}
FRENCH_QUERY_ANCHORS = {
    "avec",
    "comment",
    "cultures",
    "données",
    "dans",
    "des",
    "dois",
    "est",
    "les",
    "prévisions",
    "pourquoi",
    "quelle",
    "quelles",
    "quels",
    "rendement",
    "santé",
    "sont",
    "une",
    "vérifier",
}


@dataclass(frozen=True)
class RetrievedDoc:
    doc_id: str
    title: str
    text: str
    source: str
    score: float
    tags: tuple[str, ...]
    namespaces: tuple[str, ...]
    source_type: str
    allowed_roles: tuple[str, ...]
    crops: tuple[str, ...] = ()
    knowledge_domains: tuple[str, ...] = ()
    knowledge_bucket: str = ""
    token_set: tuple[str, ...] = ()
    source_id: str = ""
    jurisdictions: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    currency_status: str = "unspecified"
    retrieval_policy: str = "standard"
    content_risk_tags: tuple[str, ...] = ()
    license_status: str = "unknown"
    license_identifier: str = ""
    license_evidence_url: str = ""
    license_attribution: str = ""
    raw_sha256: str = ""
    chunk_sha256: str = ""
    manifest_sha256: str = ""
    corpus_path: str = ""
    distribution_scope: str = ""
    answer_role: str = ""
    transfer_scope: str = ""
    applicability_boundary: str = ""
    authority_tier: str = ""
    supporting_source_ids: tuple[str, ...] = ()
    source_jurisdictions: tuple[str, ...] = ()
    method_scope: dict[str, Any] | None = None
    source_locator: dict[str, Any] | None = None


@dataclass(frozen=True)
class SearchStats:
    query_token_count: int
    eligible_doc_count: int
    scoring_term_count: int
    deferred_low_signal_term_count: int
    deferred_high_fanout_term_count: int
    scoring_strategy: str
    scored_candidate_count: int
    result_count: int

    def as_record(self) -> dict[str, Any]:
        return {
            "query_token_count": self.query_token_count,
            "eligible_doc_count": self.eligible_doc_count,
            "scoring_term_count": self.scoring_term_count,
            "deferred_low_signal_term_count": self.deferred_low_signal_term_count,
            "deferred_high_fanout_term_count": self.deferred_high_fanout_term_count,
            "scoring_strategy": self.scoring_strategy,
            "scored_candidate_count": self.scored_candidate_count,
            "result_count": self.result_count,
        }


TOKEN_NORMALIZATIONS = {
    "sulphur": "sulfur",
    "sulphate": "sulfate",
    "sulphuric": "sulfuric",
    "fertiliser": "fertilizer",
    "fertilisers": "fertilizers",
    "mould": "mold",
    "moulds": "molds",
    "mouldy": "moldy",
    "colour": "color",
    "colours": "colors",
    "coloured": "colored",
    "discolouration": "discoloration",
    "analyse": "analyze",
    "analysed": "analyzed",
    "analysing": "analyzing",
    "analyses": "analyzes",
    "mobilisation": "mobilization",
    "mineralisation": "mineralization",
    "volatilisation": "volatilization",
    "neutralisation": "neutralization",
    "neutralising": "neutralizing",
    "odour": "odor",
    "odours": "odors",
    "favoured": "favored",
    "vapour": "vapor",
    "neighbour": "neighbor",
    "neighbouring": "neighboring",
}
_AGRO_STEM_OVERRIDES = {
    "saline": "salin",
    "salinity": "salin",
    "salinization": "salin",
    "sodic": "sodic",
    "sodicity": "sodic",
    "nodule": "nodul",
    "nodules": "nodul",
    "nodulated": "nodul",
    "nodulating": "nodul",
    "nodulation": "nodul",
    "gall": "gall",
    "galls": "gall",
    "leaf": "leaf",
    "leaves": "leaf",
    "foliage": "leaf",
    "beetle": "beetle",
    "beetles": "beetle",
    "aphid": "aphid",
    "aphids": "aphid",
    "seed": "seed",
    "seeds": "seed",
    "seeded": "seed",
    "seeding": "seed",
    "rot": "rot",
    "rots": "rot",
    "rotted": "rot",
    "rotting": "rot",
    "fertilize": "fertiliz",
    "fertilized": "fertiliz",
    "fertilizing": "fertiliz",
    "fertilizer": "fertiliz",
    "fertilizers": "fertiliz",
    "fertilization": "fertiliz",
    "inoculate": "inocul",
    "inoculated": "inocul",
    "inoculating": "inocul",
    "inoculant": "inocul",
    "inoculants": "inocul",
    "inoculation": "inocul",
    "scout": "scout",
    "scouts": "scout",
    "scouted": "scout",
    "scouting": "scout",
    "leach": "leach",
    "leaches": "leach",
    "leached": "leach",
    "leaching": "leach",
    "swollen": "swell",
    "fungi": "fung",
    "fungal": "fung",
    "fungus": "fung",
    "larvae": "larva",
    "spores": "spore",
    "liming": "lime",
    "limed": "lime",
    "acidic": "acid",
    "acidity": "acid",
    "acidification": "acid",
    "acidified": "acid",
    "erosion": "erod",
    "eroded": "erod",
    "eroding": "erod",
    "erodibility": "erod",
    "chlorotic": "chloros",
    "chlorosis": "chloros",
    "compacted": "compact",
    "compacting": "compact",
    "compaction": "compact",
    "applied": "apply",
    "applying": "apply",
    "applies": "apply",
}
_DOUBLE_CONSONANT_RE = re.compile(r"([bcdfghjklmnpqrstvwxz])\1$")
NUTRIENT_TOKENS = {
    "boron",
    "calcium",
    "copper",
    "iron",
    "magnesium",
    "manganese",
    "molybdenum",
    "nitrogen",
    "phosphorus",
    "potassium",
    "sulfate",
    "sulfur",
    "zinc",
}
NAMESPACE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "fertility",
        ("fertil", "nutrient", "nitrogen", "phosphorus", "potassium", "sulfur", "lime", "manure", "soil test", "crop removal", "nitrate"),
    ),
    (
        "soil_water",
        (
            "soil water",
            "drainage",
            "tile",
            "salinity",
            "sodicity",
            "irrigat",
            "compaction",
            "erosion",
            "runoff",
            "leaching",
            "cover crop",
            "dryland",
            "water table",
        ),
    ),
    (
        "product_stewardship",
        ("product", "herbicide", "fungicide", "insecticide", "pesticide", "spray", "mode of action", "threshold", "seed treatment"),
    ),
    ("label_boundary", ("label", "registration", "jurisdiction", "regulated", "buffer", "ppe", "restricted entry", "preharvest")),
    ("plant_health", ("disease", "pest", "aphid", "leaf", "chlorosis", "gray leaf spot", "white mold", "photo diagnosis", "scouting", "fungicide")),
    ("crop_management", ("hybrid", "variety", "planting", "stand", "replant", "harvest", "storage", "establishment", "crop management")),
    ("precision_ag", ("variable rate", "prescription", "yield map", "ndvi", "soil ec", "as-applied", "as_applied", "georeference", "field data", "precision")),
    ("economics", ("economics", "profit", "roi", "partial budget", "cost", "price", "yield response", "check strip")),
    ("soil_health", ("soil health", "soilwise", "soil organic", "soil function", "soil property", "soil attribute")),
    (
        "regional_environment",
        (
            "mlra",
            "major land resource",
            "ecological site",
            "ecoregion",
            "ecodistrict",
            "ecozone",
            "physiograph",
            "landform",
            "geology",
            "soil landscape",
            "climate",
            "water table",
        ),
    ),
    ("exam_review", ("cca", "certified crop adviser", "exam", "performance objective", "review", "checklist")),
    ("field_data_boundary", ("audit trail", "records", "boundary", "validated layers", "raw layers")),
)
BOUNDARY_SOURCE_RE = re.compile(r"\b(boundary|label|registration|jurisdiction|validated layers|audit trail)\b")
EXAM_SOURCE_RE = re.compile(r"\b(cca|exam|performance objective|review)\b")
PREFIX_NAMESPACE_HINTS = {"fertil", "irrigat", "susceptib"}
NAMESPACE_TOKEN_HINTS: tuple[tuple[str, frozenset[str]], ...] = tuple(
    (name, frozenset(hint for hint in hints if " " not in hint and hint not in PREFIX_NAMESPACE_HINTS))
    for name, hints in NAMESPACE_HINTS
)
NAMESPACE_PREFIX_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (name, tuple(hint for hint in hints if hint in PREFIX_NAMESPACE_HINTS))
    for name, hints in NAMESPACE_HINTS
)
NAMESPACE_PHRASE_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (name, tuple(hint for hint in hints if " " in hint))
    for name, hints in NAMESPACE_HINTS
)
NAMESPACE_HINT_TABLE: tuple[tuple[str, frozenset[str], tuple[str, ...], tuple[str, ...]], ...] = tuple(
    (name, token_hints, prefix_hints, phrase_hints)
    for (name, token_hints), (_, prefix_hints), (_, phrase_hints) in zip(
        NAMESPACE_TOKEN_HINTS,
        NAMESPACE_PREFIX_HINTS,
        NAMESPACE_PHRASE_HINTS,
    )
)
NAMESPACE_PHRASE_TOKEN_TABLE: tuple[tuple[str, frozenset[str], tuple[str, ...], tuple[frozenset[str], ...]], ...] = tuple(
    (
        name,
        token_hints,
        prefix_hints,
        tuple(frozenset(phrase.split()) for phrase in phrase_hints),
    )
    for name, token_hints, prefix_hints, phrase_hints in NAMESPACE_HINT_TABLE
)


@lru_cache(maxsize=8192)
def stem_token(word: str) -> str:
    """Lightweight deterministic morphological normalizer for agronomy tokens."""

    if not word:
        return ""
    w = TOKEN_NORMALIZATIONS.get(word.lower(), word.lower())
    if w in _PROTECTED_STEM_TOKENS or _looks_like_mlra_token(w):
        return w
    if w in _AGRO_STEM_OVERRIDES:
        return _AGRO_STEM_OVERRIDES[w]
    if "_" in w:
        parts = [stem_token(part) for part in w.split("_") if part]
        return "_".join(parts) if parts else w
    if len(w) <= 3:
        return w
    # Preserve non-ASCII accented words (e.g. French) from English suffix stripping.
    if not w.isascii():
        return w
    for suffix, repl, min_stem in (
        ("ization", "iz", 4),
        ("isation", "iz", 4),
        ("ification", "if", 4),
        ("ations", "at", 4),
        ("itions", "it", 4),
        ("ating", "at", 4),
        ("izing", "iz", 4),
        ("ising", "iz", 4),
        ("icity", "ic", 3),
        ("inity", "in", 3),
        ("ivity", "iv", 4),
        ("ation", "at", 4),
        ("ition", "it", 4),
        ("ments", "", 4),
        ("ment", "", 4),
        ("ness", "", 4),
        ("ying", "y", 3),
        ("ies", "y", 3),
        ("ied", "y", 3),
    ):
        if w.endswith(suffix) and len(w) - len(suffix) >= min_stem:
            w = w[: -len(suffix)] + repl
            break
    else:
        if w.endswith("ing") and len(w) - 3 >= 4:
            base = w[:-3]
            if _DOUBLE_CONSONANT_RE.search(base) and not base.endswith(("ll", "ss")):
                base = base[:-1]
            w = base
        elif w.endswith("ed") and len(w) - 2 >= 4:
            base = w[:-2]
            if _DOUBLE_CONSONANT_RE.search(base) and not base.endswith(("ll", "ss")):
                base = base[:-1]
            w = base
        elif w.endswith(("shes", "ches", "xes", "zes", "sses")) and len(w) - 2 >= 4:
            w = w[:-2]
        elif w.endswith("s") and len(w) >= 4 and not w.endswith(("ss", "us", "is", "os")):
            w = w[:-1]
    if w in _AGRO_STEM_OVERRIDES:
        return _AGRO_STEM_OVERRIDES[w]
    if len(w) >= 5 and w.endswith("e") and not w.endswith(("ee", "oe", "ye", "le")):
        w = w[:-1]
    return w


_LEGACY_TOKEN_RE = re.compile(r"[^\W\d_][\w+-]{2,}", re.UNICODE)
_LEGACY_TOKEN_NORMALIZATIONS = {
    "sulphur": "sulfur",
    "sulphate": "sulfate",
    "sulphuric": "sulfuric",
    "mobilisation": "mobilization",
    "mineralisation": "mineralization",
}
_LEGACY_STOPWORDS = frozenset(
    {
        "after",
        "before",
        "can",
        "heavy",
        "how",
        "near",
        "the",
        "and",
        "for",
        "with",
        "from",
        "that",
        "this",
        "field",
        "what",
        "when",
        "where",
        "should",
        "verify",
        "would",
        "could",
        "need",
        "avec",
        "avant",
        "comment",
        "dans",
        "des",
        "dois",
        "doit",
        "est",
        "les",
        "pour",
        "pourquoi",
        "quelle",
        "quelles",
        "quels",
        "sont",
        "une",
        "vérifier",
    }
)


def tokenize(text: str) -> list[str]:
    """Legacy tokenizer preserved for frozen on-demand NRCS BM25 statistics.

    Active BM25F indexing and retrieval use :func:`agro_tokenize` and
    :func:`tokenize_stemmed`.
    """

    return list(_legacy_tokenize_cached(text))


def agro_tokenize(text: str, *, stem: bool = False) -> list[str]:
    """Agronomy-safe tokenizer preserving short chemistry/unit tokens and splitting compounds."""

    if stem:
        return list(_tokenize_stemmed_cached(text))
    return list(_tokenize_cached(text))


def tokenize_stemmed(text: str) -> list[str]:
    return list(_tokenize_stemmed_cached(text))


def extract_bigrams(tokens: Iterable[str]) -> list[str]:
    """Return adjacent token bigrams, skipping synthetic underscore compounds."""

    seq = [tok for tok in tokens if tok and "_" not in tok]
    return [f"{seq[index]}_{seq[index + 1]}" for index in range(len(seq) - 1)]


def _detect_query_language(text: str) -> str | None:
    """Return a conservative language preference for retrieval reranking.

    This is intentionally not a general language classifier. It only detects a
    sufficiently strong French signal so bilingual government documents are not
    buried by a much larger English corpus. A preference changes ranking, never
    eligibility, so relevant English evidence remains available.
    """

    lowered = text.casefold()
    raw_tokens = {
        token.casefold()
        for token in re.findall(r"[^\W\d_][\w+-]{1,}", lowered, re.UNICODE)
    }
    anchor_count = len(raw_tokens & FRENCH_QUERY_ANCHORS)
    has_french_diacritic = bool(re.search(r"[àâçéèêëîïôùûüÿœæ]", lowered))
    if anchor_count >= 3 or (anchor_count >= 2 and has_french_diacritic):
        return "fr"
    return None


def _emit_normalized_token(raw_token: str, out: list[str]) -> None:
    token = TOKEN_NORMALIZATIONS.get(raw_token.lower(), raw_token.lower())
    if not token or token in STOPWORDS or token.isdigit():
        return
    if len(token) < 3 and token not in AGRO_SHORT_TOKENS:
        return
    out.append(token)


@lru_cache(maxsize=4096)
def _tokenize_cached(text: str) -> tuple[str, ...]:
    if not text:
        return ()
    cleaned = _FRENCH_ELISION_RE.sub(" ", text)
    cleaned = _POSSESSIVE_RE.sub("", cleaned)
    unit_compounds: list[str] = []
    if "/" in cleaned or "%" in cleaned:
        def _replace_lb_ac(_match: re.Match[str]) -> str:
            unit_compounds.append("lb_ac")
            return " lb ac "

        def _replace_kg_ha(_match: re.Match[str]) -> str:
            unit_compounds.append("kg_ha")
            return " kg ha "

        def _replace_ds_m(_match: re.Match[str]) -> str:
            unit_compounds.append("ds_m")
            return " "

        def _replace_om_pct(_match: re.Match[str]) -> str:
            unit_compounds.append("om_pct")
            return " om "

        cleaned = _UNIT_LB_AC_RE.sub(_replace_lb_ac, cleaned)
        cleaned = _UNIT_KG_HA_RE.sub(_replace_kg_ha, cleaned)
        cleaned = _UNIT_DS_M_RE.sub(_replace_ds_m, cleaned)
        cleaned = _UNIT_OM_PCT_RE.sub(_replace_om_pct, cleaned)
    tokens: list[str] = []
    for raw in TOKEN_RE.findall(cleaned):
        lower = raw.lower()
        if "_" in lower:
            for part in lower.split("_"):
                if "-" in part:
                    subparts = [sub for sub in part.split("-") if sub]
                    valid_subparts: list[str] = []
                    for sub in subparts:
                        before_len = len(tokens)
                        _emit_normalized_token(sub, tokens)
                        if len(tokens) > before_len:
                            valid_subparts.append(tokens[-1])
                    if 2 <= len(valid_subparts) <= 3:
                        tokens.append("_".join(valid_subparts))
                else:
                    _emit_normalized_token(part, tokens)
        elif "-" in lower:
            subparts = [sub for sub in lower.split("-") if sub]
            valid_subparts = []
            for sub in subparts:
                before_len = len(tokens)
                _emit_normalized_token(sub, tokens)
                if len(tokens) > before_len:
                    valid_subparts.append(tokens[-1])
            if 2 <= len(valid_subparts) <= 3:
                tokens.append("_".join(valid_subparts))
        else:
            _emit_normalized_token(lower, tokens)
    if unit_compounds:
        tokens.extend(unit_compounds)
    for raw in MLRA_CODE_RE.findall(text):
        tokens.append(raw.lower().zfill(4))
    return tuple(tokens)


@lru_cache(maxsize=4096)
def _legacy_tokenize_cached(text: str) -> tuple[str, ...]:
    tokens = []
    for raw in _LEGACY_TOKEN_RE.findall(text):
        token = _LEGACY_TOKEN_NORMALIZATIONS.get(raw.lower(), raw.lower())
        if token not in _LEGACY_STOPWORDS:
            tokens.append(token)
    for raw in MLRA_CODE_RE.findall(text):
        tokens.append(raw.lower().zfill(4))
    return tuple(tokens)


@lru_cache(maxsize=4096)
def _tokenize_stemmed_cached(text: str) -> tuple[str, ...]:
    return tuple(stem_token(tok) for tok in _tokenize_cached(text))


@lru_cache(maxsize=2048)
def _source_name_trigrams(source_id: str) -> frozenset[tuple[str, str, str]]:
    """Find distinctive three-word names in a source identifier."""

    words = agro_tokenize(source_id.replace("_", " ").replace("-", " "))
    return frozenset(
        tuple(words[index : index + 3])
        for index in range(max(0, len(words) - 2))
        if all(len(word) >= 3 for word in words[index : index + 3])
    )


def load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


class LexicalRetriever:
    """Local field-weighted BM25F + bigram index used by the Agno compatibility Knowledge layer."""

    def __init__(self, docs: Iterable[dict]) -> None:
        self.docs = list(docs)
        n_docs = len(self.docs)
        doc_texts = [_doc_search_text(doc) for doc in self.docs]
        self.doc_token_sets = [tuple(sorted(set(agro_tokenize(text)))) for text in doc_texts]

        title_tokens_list = [tokenize_stemmed(_doc_title_text(doc)) for doc in self.docs]
        meta_tokens_list = [tokenize_stemmed(_doc_meta_text(doc)) for doc in self.docs]
        body_tokens_list = [tokenize_stemmed(_doc_body_text(doc)) for doc in self.docs]

        title_lens = [len(toks) for toks in title_tokens_list]
        meta_lens = [len(toks) for toks in meta_tokens_list]
        body_lens = [len(toks) for toks in body_tokens_list]
        self.avg_title_len = max(1.0, sum(title_lens) / max(1, n_docs))
        self.avg_meta_len = max(1.0, sum(meta_lens) / max(1, n_docs))
        self.avg_body_len = max(1.0, sum(body_lens) / max(1, n_docs))
        self.doc_lengths = [t + m + b for t, m, b in zip(title_lens, meta_lens, body_lens)]
        self.avg_len = sum(self.doc_lengths) / max(1, n_docs)

        self.doc_title_bigrams = [frozenset(extract_bigrams(toks)) for toks in title_tokens_list]
        self.doc_body_bigrams = [
            frozenset(extract_bigrams(m_toks)) | frozenset(extract_bigrams(b_toks))
            for m_toks, b_toks in zip(meta_tokens_list, body_tokens_list)
        ]

        doc_freq: dict[str, int] = {}
        self.doc_term_weights: list[dict[str, float]] = []
        self.doc_counts: list[dict[str, int]] = []
        self.inverted_index: dict[str, list[tuple[int, float]]] = defaultdict(list)

        k1 = BM25F_K1
        k1_plus_1 = k1 + 1.0
        for idx in range(n_docs):
            tc = Counter(title_tokens_list[idx])
            mc = Counter(meta_tokens_list[idx])
            bc = Counter(body_tokens_list[idx])
            t_norm = (
                1.0 - BM25F_B_TITLE + BM25F_B_TITLE * (title_lens[idx] / self.avg_title_len)
                if title_lens[idx]
                else 1.0
            )
            m_norm = (
                1.0 - BM25F_B_META + BM25F_B_META * (meta_lens[idx] / self.avg_meta_len)
                if meta_lens[idx]
                else 1.0
            )
            b_norm = (
                1.0 - BM25F_B_BODY + BM25F_B_BODY * (body_lens[idx] / self.avg_body_len)
                if body_lens[idx]
                else 1.0
            )
            term_weights: dict[str, float] = {}
            raw_counts: dict[str, int] = {}
            vocab = set(tc) | set(mc) | set(bc)
            for token in vocab:
                tf_t = tc.get(token, 0)
                tf_m = mc.get(token, 0)
                tf_b = bc.get(token, 0)
                pseudo_tf = (
                    (BM25F_W_TITLE * tf_t / t_norm if tf_t else 0.0)
                    + (BM25F_W_META * tf_m / m_norm if tf_m else 0.0)
                    + (BM25F_W_BODY * tf_b / b_norm if tf_b else 0.0)
                )
                bm25f_tf = (pseudo_tf * k1_plus_1) / (pseudo_tf + k1)
                term_weights[token] = bm25f_tf
                raw_counts[token] = tf_t + tf_m + tf_b
                doc_freq[token] = doc_freq.get(token, 0) + 1
                self.inverted_index[token].append((idx, bm25f_tf))
            self.doc_term_weights.append(term_weights)
            self.doc_counts.append(raw_counts)

        total_docs = max(1, n_docs)
        self.idf = {
            token: math.log(1 + (total_docs - freq + 0.5) / (freq + 0.5))
            for token, freq in doc_freq.items()
        }
        self.doc_namespaces = [
            tuple(_infer_namespaces_from_token_set(doc, text, set(token_set)))
            for doc, text, token_set in zip(self.docs, doc_texts, self.doc_token_sets)
        ]
        self.doc_namespace_sets = [set(namespaces) for namespaces in self.doc_namespaces]
        self._namespace_index = _multi_value_index(self.doc_namespaces)[0]
        self.doc_source_types = [infer_source_type(doc) for doc in self.docs]
        self.doc_allowed_roles = [tuple(self._normalize_roles(doc.get("allowed_roles", []))) for doc in self.docs]
        self.doc_allowed_role_sets = [set(roles) for roles in self.doc_allowed_roles]
        self.doc_knowledge_domains = [tuple(self._normalize_knowledge_domains(doc.get("knowledge_domains", []))) for doc in self.docs]
        self.doc_knowledge_domain_sets = [set(domains) for domains in self.doc_knowledge_domains]
        self.doc_knowledge_buckets = [str(doc.get("knowledge_bucket", "")).strip().lower() for doc in self.docs]
        self.doc_retrieval_policies = [str(doc.get("retrieval_policy") or "standard").strip().lower() for doc in self.docs]
        self.doc_jurisdictions = [
            tuple(_normalize_string_values(doc.get("jurisdiction") or doc.get("region")))
            for doc in self.docs
        ]
        self.doc_languages = [
            tuple(_normalize_string_values(doc.get("language")))
            for doc in self.docs
        ]
        self._all_doc_indices = frozenset(range(n_docs))
        self._source_type_index = _single_value_index(self.doc_source_types)
        self._allowed_role_index, self._empty_allowed_role_indices = _multi_value_index(self.doc_allowed_roles)
        self._knowledge_domain_index, self._empty_knowledge_domain_indices = _multi_value_index(self.doc_knowledge_domains)
        self._knowledge_bucket_index, self._empty_knowledge_bucket_indices = _single_value_index_with_empty(self.doc_knowledge_buckets)
        self._retrieval_policy_index = _single_value_index(self.doc_retrieval_policies)
        self._jurisdiction_index, self._empty_jurisdiction_indices = _multi_value_index(self.doc_jurisdictions)
        self._static_filter_cache: OrderedDict[
            tuple[
                tuple[str, ...],
                tuple[str, ...],
                str,
                tuple[str, ...],
                tuple[str, ...],
                tuple[str, ...],
                tuple[str, ...],
                bool,
            ],
            frozenset[int],
        ] = OrderedDict()
        self._query_scoring_plan_cache: OrderedDict[
            tuple[tuple[tuple[str, float], ...], int],
            tuple[
                tuple[tuple[str, float, float, int], ...],
                tuple[tuple[str, float, float], ...],
                tuple[tuple[str, float, float], ...],
            ],
        ] = OrderedDict()
        self._query_focus_eligible_cache: OrderedDict[
            tuple[frozenset[int], tuple[str, ...], tuple[str, ...]],
            frozenset[int],
        ] = OrderedDict()
        self._regional_mlra_eligible_cache: OrderedDict[
            tuple[frozenset[int], tuple[str, ...], tuple[str, ...]],
            frozenset[int],
        ] = OrderedDict()
        self.last_search_stats = SearchStats(
            query_token_count=0,
            eligible_doc_count=0,
            scoring_term_count=0,
            deferred_low_signal_term_count=0,
            deferred_high_fanout_term_count=0,
            scoring_strategy="not_run",
            scored_candidate_count=0,
            result_count=0,
        )

    @staticmethod
    def _normalize_knowledge_domains(values: Iterable[str] | None) -> list[str]:
        if not values:
            return []
        return sorted({str(value).strip().lower() for value in values if str(value).strip()})

    @staticmethod
    def _normalize_roles(values: Iterable[str] | None) -> list[str]:
        if not values:
            return []
        return sorted({str(value).strip().lower() for value in values if str(value).strip()})

    @classmethod
    def from_jsonl(cls, path: Path) -> "LexicalRetriever":
        return cls(load_jsonl(path))

    @classmethod
    def from_jsonl_paths(
        cls,
        paths: Iterable[Path],
        *,
        corpus_eligibility_by_path: Mapping[str, str] | None = None,
    ) -> "LexicalRetriever":
        docs: list[dict] = []
        for path in paths:
            path_key = str(path.resolve())
            corpus_eligibility = str(
                (corpus_eligibility_by_path or {}).get(path_key, "")
            ).strip().lower()
            if path.exists():
                for row in load_jsonl(path):
                    row_policy = str(row.get("retrieval_policy") or "standard").strip().lower()
                    if row_policy == "requires_live_authority":
                        effective_policy = row_policy
                    elif corpus_eligibility == "context_only" or row_policy == "context_only":
                        effective_policy = "context_only"
                    else:
                        effective_policy = row_policy
                    docs.append(
                        {
                            **row,
                            "retrieval_policy": effective_policy,
                            "_corpus_runtime_eligibility": corpus_eligibility,
                            "_corpus_path": minimized_path_reference(path),
                        }
                    )
        return cls(docs)

    @classmethod
    def from_compiled_cache(cls, path: Path) -> "LexicalRetriever":
        with path.open("rb") as handle:
            payload = pickle.load(handle)
        if not isinstance(payload, dict) or payload.get("version") != INDEX_CACHE_VERSION:
            raise ValueError("compiled lexical index cache version mismatch")
        retriever = payload.get("retriever")
        if not isinstance(retriever, cls):
            raise ValueError("compiled lexical index cache payload is invalid")
        return retriever

    def write_compiled_cache(
        self, path: Path, *, max_bytes: int | None = None, min_free_bytes: int = 0,
    ) -> None:
        if (max_bytes is not None and max_bytes < 0) or min_free_bytes < 0:
            raise ValueError("cache budgets must be non-negative")
        path.parent.mkdir(parents=True, exist_ok=True)
        # Separate staging inodes prevent parallel compilers from overwriting
        # each other's temporary file. Failed writes preserve the old cache.
        with tempfile.NamedTemporaryFile(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, delete=False) as handle:
            tmp_path = Path(handle.name)
            class BudgetedWriter:
                written = 0
                def write(self, data):
                    if max_bytes is not None and self.written + len(data) > max_bytes:
                        raise OSError("compiled index exceeds byte budget")
                    if shutil.disk_usage(path.parent).free - len(data) < min_free_bytes:
                        raise OSError("compiled index free-space reserve reached")
                    count = handle.write(data)
                    self.written += count
                    return count
            try:
                pickle.dump({"version": INDEX_CACHE_VERSION, "retriever": self}, BudgetedWriter(), protocol=pickle.HIGHEST_PROTOCOL)
                handle.flush()
                tmp_path.replace(path)
            finally:
                tmp_path.unlink(missing_ok=True)

    def search(
        self,
        query: str,
        top_k: int = 5,
        min_score: float = 0.0,
        allowed_roles: Iterable[str] | None = None,
        knowledge_domains: Iterable[str] | None = None,
        knowledge_bucket: str | None = None,
        namespaces: Iterable[str] | None = None,
        query_expansion: Iterable[str] | None = None,
        query_expansion_weights: Mapping[str, float] | None = None,
        source_types: Iterable[str] | None = None,
        retrieval_policies: Iterable[str] | None = None,
        jurisdictions: Iterable[str] | None = None,
        strict_jurisdictions: bool = False,
    ) -> list[RetrievedDoc]:
        route_namespaces = set(namespaces or [])
        allowed_role_set = set(self._normalize_roles(allowed_roles))
        knowledge_domain_set = set(self._normalize_knowledge_domains(knowledge_domains))
        knowledge_bucket = (knowledge_bucket or "").strip().lower()
        source_type_set = {str(value).strip().lower() for value in (source_types or []) if str(value).strip()}
        retrieval_policy_set = {
            str(value).strip().lower() for value in (retrieval_policies or []) if str(value).strip()
        }
        jurisdiction_set = set(_normalize_string_values(jurisdictions))

        raw_query_tokens = agro_tokenize(query)
        raw_stemmed_tokens = [stem_token(tok) for tok in raw_query_tokens]
        weighted_query_terms: dict[str, float] = {}
        for tok in raw_stemmed_tokens:
            weighted_query_terms[tok] = weighted_query_terms.get(tok, 0.0) + 1.0
        original_stemmed_set = set(raw_stemmed_tokens)

        expansion_raw_tokens: list[str] = []
        if query_expansion:
            for item in query_expansion:
                item_tokens = agro_tokenize(str(item))
                expansion_raw_tokens.extend(item_tokens)
                for tok in item_tokens:
                    stemmed = stem_token(tok)
                    if stemmed not in original_stemmed_set:
                        weighted_query_terms[stemmed] = max(
                            weighted_query_terms.get(stemmed, 0.0),
                            DEFAULT_QUERY_EXPANSION_WEIGHT,
                        )
        if query_expansion_weights:
            for term_text, raw_weight in query_expansion_weights.items():
                clamped_weight = max(0.25, min(0.45, float(raw_weight)))
                item_tokens = agro_tokenize(str(term_text))
                expansion_raw_tokens.extend(item_tokens)
                for tok in item_tokens:
                    stemmed = stem_token(tok)
                    if stemmed not in original_stemmed_set:
                        weighted_query_terms[stemmed] = max(
                            weighted_query_terms.get(stemmed, 0.0),
                            clamped_weight,
                        )

        all_query_tokens = [*raw_query_tokens, *expansion_raw_tokens]
        if not weighted_query_terms:
            self._record_search_stats(
                query_token_count=0,
                eligible_doc_count=0,
                scoring_term_count=0,
                deferred_low_signal_term_count=0,
                deferred_high_fanout_term_count=0,
                scoring_strategy="empty_query",
                scored_candidate_count=0,
                result_count=0,
            )
            return []
        self._ensure_runtime_caches()
        query_token_set = set(all_query_tokens)
        named_source_tokens = raw_query_tokens
        query_trigrams = {
            tuple(named_source_tokens[index : index + 3])
            for index in range(max(0, len(named_source_tokens) - 2))
        }
        query_bigrams = frozenset(extract_bigrams(raw_stemmed_tokens))
        eligible_indices = self._eligible_indices_for_filters(
            allowed_role_set=allowed_role_set,
            knowledge_domain_set=knowledge_domain_set,
            knowledge_bucket=knowledge_bucket,
            source_type_set=source_type_set,
            route_namespace_set=route_namespaces,
            retrieval_policy_set=retrieval_policy_set,
            jurisdiction_set=jurisdiction_set,
            strict_jurisdictions=strict_jurisdictions,
        )
        eligible_indices = self._query_focus_namespace_eligible_indices(
            eligible_indices,
            route_namespaces=route_namespaces,
            query_token_set=query_token_set,
        )
        eligible_indices = self._regional_mlra_eligible_indices(
            eligible_indices,
            route_namespaces=route_namespaces,
            query_token_set=query_token_set,
        )
        query_nutrients = query_token_set & NUTRIENT_TOKENS
        query_language = _detect_query_language(query)
        total_query_weight = sum(weighted_query_terms.values())
        score_normalizer = 1.0 / max(1.0, total_query_weight)
        candidate_scores: dict[int, float] = {}
        eligible_contains = eligible_indices.__contains__
        inverted_index = self.inverted_index
        doc_term_weights = self.doc_term_weights
        doc_lengths = self.doc_lengths
        high_fanout_limit = max(HIGH_FANOUT_SCORING_MIN_POSTINGS, int(len(eligible_indices) * HIGH_FANOUT_SCORING_RATIO))
        weighted_term_tuple = tuple(sorted(weighted_query_terms.items()))
        if len(eligible_indices) <= DIRECT_SCORING_ALWAYS_ELIGIBLE_DOCS:
            scoring_terms = tuple(
                (token, query_weight, self.idf[token], len(inverted_index.get(token, ())))
                for token, query_weight in weighted_term_tuple
                if token in self.idf
            )
            deferred_low_signal_terms: tuple[tuple[str, float, float], ...] = ()
            deferred_high_fanout_terms: tuple[tuple[str, float, float], ...] = ()
        else:
            scoring_terms, deferred_low_signal_terms, deferred_high_fanout_terms = self._query_scoring_plan(
                weighted_term_tuple,
                high_fanout_limit=high_fanout_limit,
            )
        scoring_strategy = "none"
        if _should_score_eligible_docs_directly(eligible_indices, scoring_terms):
            scoring_strategy = "direct"
            _score_eligible_docs(
                candidate_scores,
                eligible_indices=eligible_indices,
                doc_term_weights=doc_term_weights,
                doc_lengths=doc_lengths,
                scoring_terms=scoring_terms,
            )
        else:
            scoring_strategy = "postings" if scoring_terms else "none"
            for token, query_weight, idf, _posting_count in scoring_terms:
                _score_token_postings(
                    candidate_scores,
                    postings=inverted_index.get(token, ()),
                    eligible_contains=eligible_contains,
                    doc_lengths=doc_lengths,
                    query_weight=query_weight,
                    idf=idf,
                )
        deferred_fallback_terms = [*deferred_high_fanout_terms, *deferred_low_signal_terms]
        if not candidate_scores and deferred_fallback_terms:
            fallback_terms = [
                (token, query_weight, idf, len(inverted_index.get(token, ())))
                for token, query_weight, idf in deferred_fallback_terms
            ]
            if _should_score_eligible_docs_directly(eligible_indices, fallback_terms):
                scoring_strategy = "fallback_direct"
                _score_eligible_docs(
                    candidate_scores,
                    eligible_indices=eligible_indices,
                    doc_term_weights=doc_term_weights,
                    doc_lengths=doc_lengths,
                    scoring_terms=fallback_terms,
                )
            else:
                scoring_strategy = "fallback_postings"
                for token, query_weight, idf, _posting_count in fallback_terms:
                    _score_token_postings(
                        candidate_scores,
                        postings=inverted_index.get(token, ()),
                        eligible_contains=eligible_contains,
                        doc_lengths=doc_lengths,
                        query_weight=query_weight,
                        idf=idf,
                    )
        scored: list[tuple[float, int]] = []
        doc_token_sets = self.doc_token_sets
        doc_namespace_sets = self.doc_namespace_sets
        doc_source_types = self.doc_source_types
        doc_languages = self.doc_languages
        doc_title_bigrams = self.doc_title_bigrams
        doc_body_bigrams = self.doc_body_bigrams
        applied_route = bool(
            route_namespaces
            & {"crop_management", "fertility", "plant_health", "product_stewardship", "soil_water"}
        )
        route_label_boundary = bool(route_namespaces & {"label_boundary", "field_data_boundary"})
        sulfur_context_absent = not ({"dioxide", "acid"} & query_token_set)
        for idx, score in candidate_scores.items():
            if query_bigrams:
                title_bg_matches = query_bigrams & doc_title_bigrams[idx]
                body_bg_matches = (query_bigrams - title_bg_matches) & doc_body_bigrams[idx]
                if title_bg_matches or body_bg_matches:
                    bg_boost = (
                        len(title_bg_matches) * BM25F_BIGRAM_TITLE_BOOST
                        + len(body_bg_matches) * BM25F_BIGRAM_BODY_BOOST
                    )
                    score += bg_boost / score_normalizer
            doc_token_set = doc_token_sets[idx]
            if query_nutrients and not any(token in doc_token_set for token in query_nutrients):
                score *= 0.72
            if "sulfur" in query_nutrients and sulfur_context_absent and any(token in doc_token_set for token in ("dioxide", "acid")):
                score *= 0.25
            doc_namespace_set = doc_namespace_sets[idx]
            if route_namespaces:
                overlap = len(route_namespaces & doc_namespace_set)
                if overlap:
                    score *= 1.0 + min(0.45, 0.18 * overlap)
                else:
                    score *= 0.82
            source_type = doc_source_types[idx]
            if source_type == "ontology" and applied_route and not route_namespaces <= {"soil_health", "exam_review"}:
                score *= 0.55
            elif source_type == "applied_guidance" and applied_route:
                score *= 1.12
            elif source_type == "boundary" and route_label_boundary:
                score *= 1.12
            if query_language:
                language_prefixes = {
                    language.split("-", 1)[0]
                    for language in doc_languages[idx]
                    if language
                }
                if query_language in language_prefixes:
                    score *= 1.35
                elif language_prefixes:
                    score *= 0.78
            doc = self.docs[idx]
            if (
                str(doc.get("authority_tier") or "").casefold().startswith("canadian_official")
                and query_trigrams
                and _source_name_trigrams(str(doc.get("source_id") or "")) & query_trigrams
            ):
                # An explicitly named official guide should outrank a project
                # synthesis with incidental lexical overlap. This changes
                # ranking only; later corpus policy still decides authority.
                score *= 1.70
            normalized = score * score_normalizer
            if normalized >= min_score:
                scored.append((normalized, idx))
        results: list[RetrievedDoc] = []
        for score, idx in nlargest(top_k, scored):
            doc = self.docs[idx]
            license_snapshot = doc.get("license_snapshot") if isinstance(doc.get("license_snapshot"), dict) else {}
            lineage = doc.get("lineage") if isinstance(doc.get("lineage"), dict) else {}
            currency = doc.get("currency") if isinstance(doc.get("currency"), dict) else {}
            results.append(
                RetrievedDoc(
                    doc_id=str(doc.get("doc_id", f"doc_{idx}")),
                    title=str(doc.get("title", "")),
                    text=str(doc.get("text", "")),
                    source=str(doc.get("source", "seed")),
                    score=round(score, 4),
                    tags=tuple(str(tag) for tag in doc.get("tags", [])),
                    namespaces=self.doc_namespaces[idx],
                    source_type=self.doc_source_types[idx],
                    allowed_roles=self.doc_allowed_roles[idx],
                    crops=tuple(_preserve_string_values(doc.get("crops"))),
                    knowledge_domains=self.doc_knowledge_domains[idx],
                    knowledge_bucket=self.doc_knowledge_buckets[idx],
                    token_set=self.doc_token_sets[idx],
                    source_id=str(doc.get("source_id") or doc.get("source") or ""),
                    jurisdictions=tuple(_preserve_string_values(doc.get("jurisdiction") or doc.get("region"))),
                    languages=tuple(_preserve_string_values(doc.get("language"))),
                    currency_status=str(currency.get("status") or "unspecified"),
                    retrieval_policy=str(doc.get("retrieval_policy") or "standard").strip().lower(),
                    content_risk_tags=tuple(_normalize_string_values(doc.get("content_risk_tags"))),
                    license_status=str(license_snapshot.get("status") or doc.get("license") or "unknown"),
                    license_identifier=str(license_snapshot.get("identifier") or ""),
                    license_evidence_url=str(license_snapshot.get("evidence_url") or ""),
                    license_attribution=str(license_snapshot.get("attribution") or ""),
                    raw_sha256=str(lineage.get("raw_sha256") or ""),
                    chunk_sha256=str(lineage.get("chunk_sha256") or ""),
                    manifest_sha256=str(lineage.get("manifest_sha256") or ""),
                    corpus_path=str(doc.get("_corpus_path") or ""),
                    distribution_scope=str(doc.get("distribution_scope") or ""),
                    answer_role=str(doc.get("answer_role") or ""),
                    transfer_scope=str(doc.get("transfer_scope") or ""),
                    applicability_boundary=str(doc.get("applicability_boundary") or ""),
                    authority_tier=str(doc.get("authority_tier") or ""),
                    supporting_source_ids=tuple(_preserve_string_values(doc.get("supporting_source_ids"))),
                    source_jurisdictions=tuple(_preserve_string_values(doc.get("source_jurisdictions"))),
                    method_scope=(dict(doc.get("method_scope")) if isinstance(doc.get("method_scope"), dict) else None),
                    source_locator=(dict(doc.get("source_locator")) if isinstance(doc.get("source_locator"), dict) else None),
                )
            )
        self._record_search_stats(
            query_token_count=len(all_query_tokens),
            eligible_doc_count=len(eligible_indices),
            scoring_term_count=len(scoring_terms),
            deferred_low_signal_term_count=len(deferred_low_signal_terms),
            deferred_high_fanout_term_count=len(deferred_high_fanout_terms),
            scoring_strategy=scoring_strategy,
            scored_candidate_count=len(scored),
            result_count=len(results),
        )
        return results

    def _query_scoring_plan(
        self,
        weighted_term_tuple: tuple[tuple[str, float], ...],
        *,
        high_fanout_limit: int,
    ) -> tuple[
        tuple[tuple[str, float, float, int], ...],
        tuple[tuple[str, float, float], ...],
        tuple[tuple[str, float, float], ...],
    ]:
        self._ensure_runtime_caches()
        key = (weighted_term_tuple, high_fanout_limit)
        cached = self._query_scoring_plan_cache.get(key)
        if cached is not None:
            self._query_scoring_plan_cache.move_to_end(key)
            return cached
        plan = self._build_query_scoring_plan(weighted_term_tuple, high_fanout_limit=high_fanout_limit)
        if len(self._query_scoring_plan_cache) >= QUERY_SCORING_PLAN_CACHE_MAX_ENTRIES:
            self._query_scoring_plan_cache.popitem(last=False)
        self._query_scoring_plan_cache[key] = plan
        return plan

    def _ensure_runtime_caches(self) -> None:
        if not hasattr(self, "_static_filter_cache"):
            self._static_filter_cache = OrderedDict()
        elif not isinstance(self._static_filter_cache, OrderedDict):
            self._static_filter_cache = OrderedDict(self._static_filter_cache)
        if not hasattr(self, "_query_scoring_plan_cache"):
            self._query_scoring_plan_cache = OrderedDict()
        elif not isinstance(self._query_scoring_plan_cache, OrderedDict):
            self._query_scoring_plan_cache = OrderedDict(self._query_scoring_plan_cache)
        if not hasattr(self, "_query_focus_eligible_cache"):
            self._query_focus_eligible_cache = OrderedDict()
        elif not isinstance(self._query_focus_eligible_cache, OrderedDict):
            self._query_focus_eligible_cache = OrderedDict(self._query_focus_eligible_cache)
        if not hasattr(self, "_regional_mlra_eligible_cache"):
            self._regional_mlra_eligible_cache = OrderedDict()
        elif not isinstance(self._regional_mlra_eligible_cache, OrderedDict):
            self._regional_mlra_eligible_cache = OrderedDict(self._regional_mlra_eligible_cache)

    def _build_query_scoring_plan(
        self,
        weighted_term_tuple: tuple[tuple[str, float], ...],
        *,
        high_fanout_limit: int,
    ) -> tuple[
        tuple[tuple[str, float, float, int], ...],
        tuple[tuple[str, float, float], ...],
        tuple[tuple[str, float, float], ...],
    ]:
        scoring_terms: list[tuple[str, float, float, int]] = []
        deferred_low_signal_terms: list[tuple[str, float, float]] = []
        deferred_high_fanout_terms: list[tuple[str, float, float]] = []
        for token, query_weight in weighted_term_tuple:
            idf = self.idf.get(token, 0.0)
            if idf <= 0:
                continue
            postings = self.inverted_index.get(token, ())
            if idf < LOW_SIGNAL_SCORING_IDF:
                deferred_low_signal_terms.append((token, query_weight, idf))
                continue
            if len(postings) > high_fanout_limit:
                deferred_high_fanout_terms.append((token, query_weight, idf))
                continue
            scoring_terms.append((token, query_weight, idf, len(postings)))
        return (
            tuple(scoring_terms),
            tuple(deferred_low_signal_terms),
            tuple(deferred_high_fanout_terms),
        )

    def _record_search_stats(
        self,
        *,
        query_token_count: int,
        eligible_doc_count: int,
        scoring_term_count: int,
        deferred_low_signal_term_count: int,
        deferred_high_fanout_term_count: int,
        scoring_strategy: str,
        scored_candidate_count: int,
        result_count: int,
    ) -> None:
        self.last_search_stats = SearchStats(
            query_token_count=query_token_count,
            eligible_doc_count=eligible_doc_count,
            scoring_term_count=scoring_term_count,
            deferred_low_signal_term_count=deferred_low_signal_term_count,
            deferred_high_fanout_term_count=deferred_high_fanout_term_count,
            scoring_strategy=scoring_strategy,
            scored_candidate_count=scored_candidate_count,
            result_count=result_count,
        )

    def _eligible_indices_for_filters(
        self,
        *,
        allowed_role_set: set[str],
        knowledge_domain_set: set[str],
        knowledge_bucket: str,
        source_type_set: set[str],
        route_namespace_set: set[str],
        retrieval_policy_set: set[str],
        jurisdiction_set: set[str],
        strict_jurisdictions: bool,
    ) -> frozenset[int]:
        key = (
            tuple(sorted(allowed_role_set)),
            tuple(sorted(knowledge_domain_set)),
            knowledge_bucket,
            tuple(sorted(source_type_set)),
            tuple(sorted(route_namespace_set)),
            tuple(sorted(retrieval_policy_set)),
            tuple(sorted(jurisdiction_set)),
            strict_jurisdictions,
        )
        cached = self._static_filter_cache.get(key)
        if cached is not None:
            self._static_filter_cache.move_to_end(key)
            return cached
        eligible = self._all_doc_indices
        if source_type_set:
            eligible &= _union_index_values(self._source_type_index, source_type_set)
        if retrieval_policy_set:
            eligible &= _union_index_values(self._retrieval_policy_index, retrieval_policy_set)
        if jurisdiction_set:
            jurisdiction_matches = _union_index_values(self._jurisdiction_index, jurisdiction_set)
            eligible &= jurisdiction_matches if strict_jurisdictions else self._empty_jurisdiction_indices | jurisdiction_matches
        if allowed_role_set:
            eligible &= self._empty_allowed_role_indices | _union_index_values(self._allowed_role_index, allowed_role_set)
        boundary_or_decisive = (
            self._source_type_index.get("boundary", frozenset())
            | self._retrieval_policy_index.get("decisive", frozenset())
        )
        if knowledge_domain_set:
            eligible &= (
                self._empty_knowledge_domain_indices
                | boundary_or_decisive
                | _union_index_values(self._knowledge_domain_index, knowledge_domain_set)
            )
        if knowledge_bucket:
            accepted_buckets = KNOWLEDGE_BUCKET_ALIASES.get(
                knowledge_bucket.strip().lower(),
                (knowledge_bucket.strip().lower(),),
            )
            eligible &= (
                self._empty_knowledge_bucket_indices
                | boundary_or_decisive
                | _union_index_values(
                    self._knowledge_bucket_index,
                    accepted_buckets,
                )
            )
        if route_namespace_set and len(eligible) >= NAMESPACE_PREFILTER_MIN_ELIGIBLE_DOCS:
            namespace_matches = _union_index_values(self._namespace_index, route_namespace_set)
            narrowed = eligible & namespace_matches
            if len(narrowed) >= NAMESPACE_PREFILTER_MIN_MATCHES:
                eligible = narrowed
        if len(self._static_filter_cache) >= STATIC_FILTER_CACHE_MAX_ENTRIES:
            self._static_filter_cache.popitem(last=False)
        self._static_filter_cache[key] = eligible
        return eligible

    def runtime_cache_stats(self) -> dict[str, dict[str, int | bool]]:
        self._ensure_runtime_caches()
        return {
            "static_filter": _cache_budget_record(
                len(self._static_filter_cache),
                STATIC_FILTER_CACHE_MAX_ENTRIES,
            ),
            "query_scoring_plan": _cache_budget_record(
                len(self._query_scoring_plan_cache),
                QUERY_SCORING_PLAN_CACHE_MAX_ENTRIES,
            ),
            "query_focus_eligible": _cache_budget_record(
                len(self._query_focus_eligible_cache),
                QUERY_FOCUS_ELIGIBLE_CACHE_MAX_ENTRIES,
            ),
            "regional_mlra_eligible": _cache_budget_record(
                len(self._regional_mlra_eligible_cache),
                REGIONAL_MLRA_ELIGIBLE_CACHE_MAX_ENTRIES,
            ),
        }

    def _query_focus_namespace_eligible_indices(
        self,
        eligible_indices: frozenset[int],
        *,
        route_namespaces: set[str],
        query_token_set: set[str],
    ) -> frozenset[int]:
        if len(eligible_indices) < NAMESPACE_PREFILTER_MIN_ELIGIBLE_DOCS or len(route_namespaces) <= 1:
            return eligible_indices
        key = (
            eligible_indices,
            tuple(sorted(route_namespaces)),
            tuple(sorted(query_token_set)),
        )
        cached = self._query_focus_eligible_cache.get(key)
        if cached is not None:
            self._query_focus_eligible_cache.move_to_end(key)
            return cached
        query_namespaces = set(_infer_namespaces_from_token_set({}, "", query_token_set))
        focus_namespaces = (query_namespaces & route_namespaces) - {"general"}
        focus_namespaces = _prioritized_query_focus_namespaces(focus_namespaces, query_token_set)
        if not focus_namespaces or focus_namespaces == route_namespaces:
            self._put_query_focus_eligible_cache(key, eligible_indices)
            return eligible_indices
        narrowed = eligible_indices & _union_index_values(self._namespace_index, focus_namespaces)
        if len(narrowed) >= QUERY_FOCUS_NAMESPACE_PREFILTER_MIN_MATCHES:
            self._put_query_focus_eligible_cache(key, narrowed)
            return narrowed
        self._put_query_focus_eligible_cache(key, eligible_indices)
        return eligible_indices

    def _regional_mlra_eligible_indices(
        self,
        eligible_indices: frozenset[int],
        *,
        route_namespaces: set[str],
        query_token_set: set[str],
    ) -> frozenset[int]:
        if "regional_environment" not in route_namespaces:
            return eligible_indices
        mlra_tokens = {token for token in query_token_set if _looks_like_mlra_token(token)}
        if not mlra_tokens:
            return eligible_indices
        key = (
            eligible_indices,
            tuple(sorted(route_namespaces)),
            tuple(sorted(mlra_tokens)),
        )
        cached = self._regional_mlra_eligible_cache.get(key)
        if cached is not None:
            self._regional_mlra_eligible_cache.move_to_end(key)
            return cached
        focused_indices: set[int] = set()
        for token in mlra_tokens:
            focused_indices.update(idx for idx, _count in self.inverted_index.get(token, ()))
        if not focused_indices:
            self._put_regional_mlra_eligible_cache(key, eligible_indices)
            return eligible_indices
        narrowed = eligible_indices & frozenset(focused_indices)
        result = narrowed or eligible_indices
        self._put_regional_mlra_eligible_cache(key, result)
        return result

    def _put_query_focus_eligible_cache(
        self,
        key: tuple[frozenset[int], tuple[str, ...], tuple[str, ...]],
        value: frozenset[int],
    ) -> None:
        if len(self._query_focus_eligible_cache) >= QUERY_FOCUS_ELIGIBLE_CACHE_MAX_ENTRIES:
            self._query_focus_eligible_cache.popitem(last=False)
        self._query_focus_eligible_cache[key] = value

    def _put_regional_mlra_eligible_cache(
        self,
        key: tuple[frozenset[int], tuple[str, ...], tuple[str, ...]],
        value: frozenset[int],
    ) -> None:
        if len(self._regional_mlra_eligible_cache) >= REGIONAL_MLRA_ELIGIBLE_CACHE_MAX_ENTRIES:
            self._regional_mlra_eligible_cache.popitem(last=False)
        self._regional_mlra_eligible_cache[key] = value

def infer_namespaces(doc: dict) -> list[str]:
    return _infer_namespaces_from_text(doc, _doc_search_text(doc))


def _prioritized_query_focus_namespaces(focus_namespaces: set[str], query_token_set: set[str]) -> set[str]:
    if "soil_health" in focus_namespaces and {"soil", "health"} <= query_token_set:
        return {"soil_health"}
    return focus_namespaces


def _infer_namespaces_from_text(doc: dict, text: str) -> list[str]:
    return _infer_namespaces_from_token_set(doc, text, set(agro_tokenize(text)))


def _infer_namespaces_from_token_set(doc: dict, text: str, token_set: set[str]) -> list[str]:
    explicit = _normalize_string_values(doc.get("namespaces"))
    if explicit:
        return explicit
    namespaces: list[str] = []
    for name, token_hints, prefix_hints, phrase_token_hints in NAMESPACE_PHRASE_TOKEN_TABLE:
        if token_hints and token_hints & token_set:
            namespaces.append(name)
            continue
        if prefix_hints and any(token.startswith(prefix) for prefix in prefix_hints for token in token_set):
            namespaces.append(name)
            continue
        if phrase_token_hints and any(phrase_tokens <= token_set for phrase_tokens in phrase_token_hints):
            namespaces.append(name)
    return namespaces or ["general"]


def infer_source_type(doc: dict) -> str:
    explicit = str(doc.get("source_type", "")).strip().lower()
    if explicit:
        if explicit in {"diagnostic_guidance", "measurement_guidance", "extension_document"}:
            return "applied_guidance"
        return explicit
    text = " ".join(
        [
            str(doc.get("doc_id", "")),
            str(doc.get("title", "")),
            str(doc.get("source", "")),
            " ".join(str(tag) for tag in doc.get("tags", [])),
        ]
    ).lower()
    if "soilwise" in text or "knowledge graph" in text or "ontology" in text:
        return "ontology"
    if BOUNDARY_SOURCE_RE.search(text):
        return "boundary"
    if EXAM_SOURCE_RE.search(text):
        return "exam"
    return "applied_guidance"


def _single_value_index(values: Iterable[str]) -> dict[str, frozenset[int]]:
    buckets: dict[str, set[int]] = defaultdict(set)
    for idx, value in enumerate(values):
        text = str(value).strip().lower()
        if text:
            buckets[text].add(idx)
    return {value: frozenset(indices) for value, indices in buckets.items()}


def _single_value_index_with_empty(values: Iterable[str]) -> tuple[dict[str, frozenset[int]], frozenset[int]]:
    buckets: dict[str, set[int]] = defaultdict(set)
    empty: set[int] = set()
    for idx, value in enumerate(values):
        text = str(value).strip().lower()
        if text:
            buckets[text].add(idx)
        else:
            empty.add(idx)
    return {value: frozenset(indices) for value, indices in buckets.items()}, frozenset(empty)


def _multi_value_index(values: Iterable[Iterable[str]]) -> tuple[dict[str, frozenset[int]], frozenset[int]]:
    buckets: dict[str, set[int]] = defaultdict(set)
    empty: set[int] = set()
    for idx, row in enumerate(values):
        normalized = [str(value).strip().lower() for value in row if str(value).strip()]
        if not normalized:
            empty.add(idx)
            continue
        for value in normalized:
            buckets[value].add(idx)
    return {value: frozenset(indices) for value, indices in buckets.items()}, frozenset(empty)


def _cache_budget_record(entries: int, max_entries: int) -> dict[str, int | bool]:
    return {
        "entries": entries,
        "max_entries": max_entries,
        "within_budget": entries <= max_entries,
    }


def _union_index_values(index: dict[str, frozenset[int]], values: Iterable[str]) -> frozenset[int]:
    selected: set[int] = set()
    for value in values:
        selected.update(index.get(str(value).strip().lower(), ()))
    return frozenset(selected)


def _looks_like_mlra_token(token: str) -> bool:
    return len(token) == 4 and token[:3].isdigit() and token[3].isalpha()


def _score_token_postings(
    candidate_scores: dict[int, float],
    *,
    postings: Iterable[tuple[int, float]],
    eligible_contains: Any,
    doc_lengths: list[int],
    query_weight: float,
    idf: float,
) -> None:
    term_scale = idf * query_weight
    for idx, bm25f_tf in postings:
        if eligible_contains(idx) and doc_lengths[idx]:
            candidate_scores[idx] = candidate_scores.get(idx, 0.0) + term_scale * bm25f_tf


def _should_score_eligible_docs_directly(
    eligible_indices: frozenset[int],
    scoring_terms: Iterable[tuple[str, float, float, int]],
) -> bool:
    terms = tuple(scoring_terms)
    if not terms or len(eligible_indices) > DIRECT_SCORING_MAX_ELIGIBLE_DOCS:
        return False
    if len(eligible_indices) <= DIRECT_SCORING_ALWAYS_ELIGIBLE_DOCS:
        return True
    direct_cost = len(eligible_indices) * len(terms)
    postings_cost = sum(posting_count for _token, _query_weight, _idf, posting_count in terms)
    return direct_cost < postings_cost * DIRECT_SCORING_COST_RATIO


def _score_eligible_docs(
    candidate_scores: dict[int, float],
    *,
    eligible_indices: frozenset[int],
    doc_term_weights: list[dict[str, float]],
    doc_lengths: list[int],
    scoring_terms: Iterable[tuple[str, float, float, int]],
) -> None:
    term_scales = [(token, idf * query_weight) for token, query_weight, idf, _posting_count in scoring_terms]
    for idx in eligible_indices:
        if not doc_lengths[idx]:
            continue
        weights = doc_term_weights[idx]
        score = 0.0
        for token, term_scale in term_scales:
            bm25f_tf = weights.get(token, 0.0)
            if bm25f_tf:
                score += term_scale * bm25f_tf
        if score:
            candidate_scores[idx] = candidate_scores.get(idx, 0.0) + score


def _doc_title_text(doc: dict) -> str:
    return str(doc.get("title", "") or "")


def _doc_meta_text(doc: dict) -> str:
    parts = [
        str(doc.get("section", "") or ""),
        str(doc.get("section_heading", "") or ""),
        " ".join(_preserve_string_values(doc.get("topic"))),
        " ".join(_preserve_string_values(doc.get("topics"))),
        " ".join(str(tag) for tag in (doc.get("tags") or [])),
        " ".join(_preserve_string_values(doc.get("crops"))),
        str(doc.get("source_id", "") or ""),
        str(doc.get("doc_id", "") or ""),
    ]
    return " ".join(part for part in parts if part)


def _doc_body_text(doc: dict) -> str:
    return str(doc.get("text", "") or "")


def _doc_search_text(doc: dict) -> str:
    return " ".join(
        part
        for part in (
            _doc_title_text(doc),
            _doc_meta_text(doc),
            _doc_body_text(doc),
        )
        if part
    )


def _normalize_string_values(values: Iterable[str] | str | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(value).strip().lower() for value in values if str(value).strip()]


def _preserve_string_values(values: Iterable[str] | str | None) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    return [str(value).strip() for value in values if str(value).strip()]

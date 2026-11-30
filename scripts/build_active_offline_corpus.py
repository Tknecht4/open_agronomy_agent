#!/usr/bin/env python3
"""Build the source-exact, rights-cleared, stable-path offline corpus.

All Canadian official sources are governed by `data/manifests/canada_agronomy_sources.json`
and must carry a commercially redistributable Canadian open government licence
(`OGLA`, `OpenMB`, `OGL-Ontario`, or `OGL-Canada`). Raw downloaded PDF/HTML/XLSX
artifacts live in an external cache directory (never committed into git); only their
SHA-256, URL, and licence provenance are recorded in `data/raw/canada_agronomy/<id>/*.lineage.json`
and `source_receipt.json`.

Key guarantees:
- Per-chunk `retrieval_policy` classification via `chunk_risk()` (never source-level
  contagion). Educational/scouting/fertility chunks land in `canadian_context-0001.jsonl`
  (`context_only`); regulated pesticide rate / PHI / REI / numeric pest threshold chunks
  land in `canadian_live-0001.jsonl` (`requires_live_authority`).
- `knowledge_bucket` matches `router.py` (`farmer_knowledge` for applied guidance,
  `regional_environment_context` for regional/soil-survey specs).
- Sentence/paragraph-aware chunking (~240 words, 35-word overlap, min 50 words),
  drop-cap & line-wrap hyphen repair, repeated header/footer stripping, HTML main-content
  extraction, clean multi-row XLSX table-section extraction (`table_cells` locators),
  and human-readable document + section titles.
- Restores the 4 reviewed MB/AB scouting & rotation semantic-companion sources.
- Excludes SoilWise ontology stubs (kept as governed KG in `graph_paths`) from the BM25
  text index.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import pymupdf as fitz


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from agronomy_agent.canada_sources import (  # noqa: E402
    load_canada_source_manifest,
    source_allowed_for,
    source_license_snapshot,
)
from agronomy_agent.corpus_release import (  # noqa: E402
    CORPUS_RELEASE_SCHEMA,
    answer_evidence_disposition,
    canonical_json,
    normalized_text_sha256,
    quality_ledger_row,
    sha256_text,
    shard_records,
    write_jsonl,
)
from agronomy_agent.query_context import (  # noqa: E402
    extract_crop_entities,
    extract_topic_entities,
)
from build_ontario_crop_statistics_context import (  # noqa: E402
    _format_number as _format_ontario_number,
    extract_sections as _extract_ontario_xlsx_sections,
    read_sheet_rows as _read_ontario_xlsx_rows,
)
from ingest_document_sources import (  # noqa: E402
    _reflow_pdf_paragraphs,
    chunk_risk,
    chunk_text_with_spans,
    clean_text,
    download_source,
    extract_html_sections,
    extract_section_heading,
    source_raw_path,
    strip_repeated_headers_footers,
)


DEFAULT_OUTPUT = ROOT / "data" / "derived" / "rag" / "offline_agronomy" / "active"
DEFAULT_MANIFEST = ROOT / "data" / "manifests" / "canada_agronomy_sources.json"
DEFAULT_RAW_LINEAGE_DIR = ROOT / "data" / "raw" / "canada_agronomy"
CURATED_INPUTS_DIR = ROOT / "data" / "derived" / "rag" / "curated_canada" / "inputs" / "2026-08-14"
PROJECT_CONTEXT_SOURCE = Path("data/seed/agronomy_rag_corpus_v2.jsonl")
PROJECT_DECISIVE_SOURCE = Path("data/seed/boundary_rag_corpus.jsonl")
MAX_SHARD_BYTES = 16 * 1024 * 1024
EXCLUDED_TEXT_SOURCE_IDS: set[str] = set()
RESTORED_CURATED_COMPANION_IDS = (
    "ab_tame_pasture_range_health_2017",
    "mb_2023_crop_rotation_context",
    "mb_2026_canola_insect_scouting",
    "mb_2026_crop_disease_scouting",
)
_BOILERPLATE_HTML_SECTIONS = {
    "additional information",
    "references",
    "for more information",
    "contact us",
    "related links",
    "related resources",
    "table of contents",
}
_SPACE = re.compile(r"\s+")
_REFERENCES_PAGE_RE = re.compile(
    r"^(?:references|bibliography|works cited|acknowledgements?|table of contents|list of (?:figures|tables)|contents)\b",
    re.IGNORECASE,
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize(value: str) -> str:
    return _SPACE.sub(" ", value).strip().casefold()


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _source_bucket_and_type(source: dict[str, Any]) -> tuple[str, str, list[str]]:
    runtime_source_type = str(source.get("runtime_source_type") or "applied_guidance").strip()
    raw_buckets = [str(b).strip().lower() for b in source.get("buckets") or [] if str(b).strip()]
    if runtime_source_type == "regional_environment_profile":
        knowledge_bucket = "regional_environment_context"
        domains = sorted(set(["regional_environment_context", *raw_buckets]))
    else:
        runtime_source_type = "applied_guidance"
        knowledge_bucket = "farmer_knowledge"
        domains = sorted(set(["farmer_knowledge", *raw_buckets]))
    return runtime_source_type, knowledge_bucket, domains


def _write_lineage_sidecar(
    source: dict[str, Any],
    raw_path: Path,
    *,
    raw_sha: str,
    lineage_root: Path,
) -> Path:
    fmt = str(source.get("format") or "").lower()
    ext = raw_path.suffix or (".pdf" if fmt == "pdf" else ".xlsx" if fmt == "xlsx" else ".html")
    sidecar_dir = lineage_root / str(source["id"])
    sidecar_dir.mkdir(parents=True, exist_ok=True)
    sidecar_path = sidecar_dir / f"source{ext}.lineage.json"
    existing = json.loads(sidecar_path.read_text(encoding="utf-8")) if sidecar_path.is_file() else {}
    fetched_at = existing.get("fetched_at") if existing.get("raw_sha256") == raw_sha else None
    if not fetched_at:
        fetched_at = dt.datetime.fromtimestamp(
            raw_path.stat().st_mtime, tz=dt.timezone.utc
        ).isoformat(timespec="seconds")
    license_record = source.get("license") if isinstance(source.get("license"), dict) else {}
    payload = {
        "canonical_url": str(source.get("url") or ""),
        "download_url": str(source.get("download_url") or source.get("url") or ""),
        "fetched_at": fetched_at,
        "license_identifier": str(license_record.get("identifier") or ""),
        "license_status": str(license_record.get("status") or ""),
        "raw_bytes": raw_path.stat().st_size,
        "raw_path": f"data/raw/canada_agronomy/{source['id']}/source{ext}",
        "raw_sha256": raw_sha,
        "source_id": str(source["id"]),
    }
    sidecar_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return sidecar_path


def _page_allowed(page_num: int, policy: dict[str, Any]) -> bool:
    include_ranges = policy.get("include_page_ranges") or []
    exclude_ranges = policy.get("exclude_page_ranges") or []
    if include_ranges and not any(int(start) <= page_num <= int(end) for start, end in include_ranges):
        return False
    if exclude_ranges and any(int(start) <= page_num <= int(end) for start, end in exclude_ranges):
        return False
    return True


def _format_title(doc_title: str, heading: str, *, page_num: int | None = None) -> str:
    clean_doc = _SPACE.sub(" ", doc_title).strip()
    clean_heading = _SPACE.sub(" ", heading).strip()
    if clean_heading and clean_heading.casefold() in clean_doc.casefold():
        clean_heading = ""
    if clean_heading and clean_doc.casefold() in clean_heading.casefold():
        clean_heading = ""
    base = f"{clean_doc} — {clean_heading}" if clean_heading else clean_doc
    if page_num is not None:
        return f"{base} (p. {page_num})"
    return base


def _extract_pdf_source_records(
    source: dict[str, Any],
    raw_path: Path,
    *,
    raw_sha: str,
    lineage_rel: str,
    max_words: int = 240,
    overlap_words: int = 35,
    min_words: int = 50,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    doc = fitz.open(str(raw_path))
    raw_pages = [page.get_text("text") for page in doc]
    doc.close()
    stripped_pages = strip_repeated_headers_footers(raw_pages)
    ingest_policy = source.get("ingest_policy") or {}
    line_patterns = [re.compile(str(pat)) for pat in ingest_policy.get("exclude_line_patterns") or []]
    runtime_source_type, knowledge_bucket, knowledge_domains = _source_bucket_and_type(source)
    license_snapshot = source_license_snapshot(source)
    license_status = str(license_snapshot.get("status") or "redistributable")
    license_identifier = str(license_snapshot.get("identifier") or license_status)
    jurisdictions = list(source.get("jurisdiction") or [])
    base_tags = sorted(set(list(source.get("buckets") or []) + list(source.get("crops") or []) + jurisdictions))
    doc_title = str(source.get("title") or source["id"]).strip()
    source_url = str(source.get("url") or "")
    download_url = str(source.get("download_url") or source_url)

    records: list[dict[str, Any]] = []
    selected_pages: list[int] = []
    running_heading = ""

    for page_index, raw_page in enumerate(stripped_pages):
        page_num = page_index + 1
        if not _page_allowed(page_num, ingest_policy):
            continue
        if line_patterns:
            raw_page = "\n".join(
                line for line in raw_page.splitlines() if not any(pat.search(line) for pat in line_patterns)
            )
        cleaned_page = clean_text(raw_page)
        if len(cleaned_page.split()) < 25:
            continue
        first_nonempty = next((ln.strip() for ln in cleaned_page.splitlines() if ln.strip()), "")
        if _REFERENCES_PAGE_RE.match(first_nonempty):
            continue
        page_heading = extract_section_heading(cleaned_page, fallback=running_heading)
        if page_heading:
            running_heading = page_heading
        reflowed = _reflow_pdf_paragraphs(cleaned_page)
        page_sha = sha256_text(reflowed)
        spans = chunk_text_with_spans(
            reflowed,
            max_words=max_words,
            overlap_words=overlap_words,
            min_words=min_words,
        )
        if not spans:
            continue
        selected_pages.append(page_num)
        for chunk_index, (char_start, char_end, chunk_body) in enumerate(spans, start=1):
            if answer_evidence_disposition(chunk_body) != "answer_evidence_candidate":
                continue
            chunk_heading = extract_section_heading(chunk_body, fallback=page_heading or running_heading)
            title = _format_title(doc_title, chunk_heading, page_num=page_num)
            risk_tags, raw_policy = chunk_risk(source, chunk_body)
            policy = "requires_live_authority" if raw_policy == "requires_live_authority" else "context_only"
            chunk_crops = list(extract_crop_entities(chunk_body))
            chunk_topics = list(extract_topic_entities(chunk_body))
            tags = sorted(set(base_tags + chunk_crops + chunk_topics))
            records.append(
                {
                    "doc_id": f"{source['id']}:p{page_num}:c{chunk_index}",
                    "title": title,
                    "section": chunk_heading or doc_title,
                    "text": chunk_body,
                    "source": source_url,
                    "source_id": str(source["id"]),
                    "download_url": download_url,
                    "publisher": str(source.get("publisher") or ""),
                    "source_type": runtime_source_type,
                    "document_type": str(source.get("runtime_document_type") or "extension_document"),
                    "jurisdiction": jurisdictions,
                    "language": list(source.get("language") or ["en-CA"]),
                    "authority_tier": "Canadian_official_or_provincial_source",
                    "rights_status": license_status,
                    "license": license_identifier,
                    "license_snapshot": license_snapshot,
                    "content_risk_tags": risk_tags,
                    "retrieval_policy": policy,
                    "knowledge_bucket": knowledge_bucket,
                    "knowledge_domains": knowledge_domains,
                    "crops": list(source.get("crops") or []),
                    "chunk_crops": chunk_crops,
                    "chunk_topics": chunk_topics,
                    "tags": tags,
                    "raw_sha256": raw_sha,
                    "chunk_sha256": sha256_text(chunk_body),
                    "source_locator": {
                        "precision": "page_char_span",
                        "archive_relative_path": lineage_rel,
                        "raw_sha256": raw_sha,
                        "source_url": download_url,
                        "extraction_method": "pymupdf_sentence_aware_v2",
                        "page": page_num,
                        "char_start": char_start,
                        "char_end": char_end,
                        "page_text_sha256": page_sha,
                    },
                    "quality": {
                        "extraction_fidelity": "pymupdf_cleaned_sentence_aware_v2",
                        "language": "English",
                        "authority_tier": "Canadian_official_or_provincial_source",
                        "jurisdiction": "; ".join(jurisdictions),
                        "temporal_scope": str((source.get("currency") or {}).get("status") or "source_publication_snapshot"),
                        "risk_class": policy,
                        "retrieval_eligibility": policy,
                        "duplicate_disposition": "pending_global_deduplication",
                        "near_duplicate_disposition": "pending_global_near_duplicate_clustering",
                    },
                }
            )
    receipt = {
        "source_id": str(source["id"]),
        "format": "pdf",
        "lineage_path": lineage_rel,
        "raw_sha256": raw_sha,
        "source_url": download_url,
        "license": license_identifier,
        "selected_pages": selected_pages,
        "chunk_count": len(records),
        "extraction_method": "pymupdf_sentence_aware_v2",
    }
    return records, receipt


def _extract_html_source_records(
    source: dict[str, Any],
    raw_path: Path,
    *,
    raw_sha: str,
    lineage_rel: str,
    max_words: int = 240,
    overlap_words: int = 35,
    min_words: int = 50,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    sections = extract_html_sections(raw_path)
    runtime_source_type, knowledge_bucket, knowledge_domains = _source_bucket_and_type(source)
    license_snapshot = source_license_snapshot(source)
    license_status = str(license_snapshot.get("status") or "redistributable")
    license_identifier = str(license_snapshot.get("identifier") or license_status)
    jurisdictions = list(source.get("jurisdiction") or [])
    base_tags = sorted(set(list(source.get("buckets") or []) + list(source.get("crops") or []) + jurisdictions))
    doc_title = str(source.get("title") or source["id"]).strip()
    source_url = str(source.get("url") or "")
    download_url = str(source.get("download_url") or source_url)

    records: list[dict[str, Any]] = []
    section_index = 0
    for heading_path, body in sections:
        cleaned_body = clean_text(body)
        if len(cleaned_body.split()) < 25:
            continue
        leaf_heading = heading_path[-1] if heading_path else ""
        if leaf_heading.strip().casefold() in _BOILERPLATE_HTML_SECTIONS:
            continue
        effective_headings = [h for h in heading_path if h.strip()] or [doc_title]
        spans = chunk_text_with_spans(
            cleaned_body,
            max_words=max_words,
            overlap_words=overlap_words,
            min_words=min_words,
        )
        if not spans:
            continue
        section_index += 1
        for chunk_index, (char_start, char_end, chunk_body) in enumerate(spans, start=1):
            if answer_evidence_disposition(chunk_body) != "answer_evidence_candidate":
                continue
            title = _format_title(doc_title, leaf_heading)
            risk_tags, raw_policy = chunk_risk(source, chunk_body)
            policy = "requires_live_authority" if raw_policy == "requires_live_authority" else "context_only"
            chunk_crops = list(extract_crop_entities(chunk_body))
            chunk_topics = list(extract_topic_entities(chunk_body))
            tags = sorted(set(base_tags + chunk_crops + chunk_topics))
            records.append(
                {
                    "doc_id": f"{source['id']}:s{section_index}:c{chunk_index}",
                    "title": title,
                    "section": leaf_heading or doc_title,
                    "text": chunk_body,
                    "source": source_url,
                    "source_id": str(source["id"]),
                    "download_url": download_url,
                    "publisher": str(source.get("publisher") or ""),
                    "source_type": runtime_source_type,
                    "document_type": str(source.get("runtime_document_type") or "extension_document"),
                    "jurisdiction": jurisdictions,
                    "language": list(source.get("language") or ["en-CA"]),
                    "authority_tier": "Canadian_official_or_provincial_source",
                    "rights_status": license_status,
                    "license": license_identifier,
                    "license_snapshot": license_snapshot,
                    "content_risk_tags": risk_tags,
                    "retrieval_policy": policy,
                    "knowledge_bucket": knowledge_bucket,
                    "knowledge_domains": knowledge_domains,
                    "crops": list(source.get("crops") or []),
                    "chunk_crops": chunk_crops,
                    "chunk_topics": chunk_topics,
                    "tags": tags,
                    "raw_sha256": raw_sha,
                    "chunk_sha256": sha256_text(chunk_body),
                    "source_locator": {
                        "precision": "section_char_span",
                        "archive_relative_path": lineage_rel,
                        "raw_sha256": raw_sha,
                        "source_url": download_url,
                        "extraction_method": "html_main_section_v2",
                        "heading_path": effective_headings,
                        "char_start": char_start,
                        "char_end": char_end,
                    },
                    "quality": {
                        "extraction_fidelity": "html_main_content_section_v2",
                        "language": "English",
                        "authority_tier": "Canadian_official_or_provincial_source",
                        "jurisdiction": "; ".join(jurisdictions),
                        "temporal_scope": str((source.get("currency") or {}).get("status") or "source_publication_snapshot"),
                        "risk_class": policy,
                        "retrieval_eligibility": policy,
                        "duplicate_disposition": "pending_global_deduplication",
                        "near_duplicate_disposition": "pending_global_near_duplicate_clustering",
                    },
                }
            )
    receipt = {
        "source_id": str(source["id"]),
        "format": "html",
        "lineage_path": lineage_rel,
        "raw_sha256": raw_sha,
        "source_url": download_url,
        "license": license_identifier,
        "sections": section_index,
        "chunk_count": len(records),
        "extraction_method": "html_main_section_v2",
    }
    return records, receipt


def _extract_xlsx_source_records(
    source: dict[str, Any],
    raw_path: Path,
    *,
    raw_sha: str,
    lineage_rel: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract clean, section-grouped table records with valid table_cells locators."""
    sheet_rows = _read_ontario_xlsx_rows(raw_path)
    sections = _extract_ontario_xlsx_sections(sheet_rows)
    runtime_source_type, knowledge_bucket, knowledge_domains = _source_bucket_and_type(source)
    license_snapshot = source_license_snapshot(source)
    license_status = str(license_snapshot.get("status") or "redistributable")
    license_identifier = str(license_snapshot.get("identifier") or license_status)
    jurisdictions = list(source.get("jurisdiction") or [])
    base_tags = sorted(set(list(source.get("buckets") or []) + list(source.get("crops") or []) + jurisdictions))
    doc_title = str(source.get("title") or source["id"]).strip()
    source_url = str(source.get("url") or "")
    download_url = str(source.get("download_url") or source_url)
    risk_tags = [
        "regional_statistics_not_field_truth",
        "not_management_authority",
        "volatile_source_requires_currency_check",
    ]
    records: list[dict[str, Any]] = []
    for section in sections:
        year = int(section["year"])
        category = str(section["section"])
        category_slug = re.sub(r"[^a-z0-9]+", "_", category.lower()).strip("_")
        header_row = int(section["header_row"])
        raw_headers = sheet_rows.get(header_row, [])
        column_headers = [
            _SPACE.sub(" ", str(value or "")).strip()
            for value in raw_headers
            if _SPACE.sub(" ", str(value or "")).strip()
        ]
        cells: list[dict[str, int]] = [
            {"row": header_row, "column": col_idx}
            for col_idx, value in enumerate(raw_headers)
            if _SPACE.sub(" ", str(value or "")).strip()
        ]
        crop_lines: list[str] = []
        section_crops: list[str] = []
        for item in section["records"]:
            crop_name = str(item["crop"]).strip()
            section_crops.append(crop_name)
            row_num = int(item["source_row"])
            row_vals = sheet_rows.get(row_num, [])
            for col_idx, cell_val in enumerate(row_vals):
                if cell_val is not None and str(cell_val).strip() != "":
                    cells.append({"row": row_num, "column": col_idx})
            values = item["values"]
            harvested_missing = values.get("Acres Harvested") is None
            yield_missing = all(
                v is None for k, v in values.items() if k.startswith("Yield")
            )
            measurements: list[str] = []
            for header, val in values.items():
                if (
                    harvested_missing
                    and yield_missing
                    and header.startswith("Production")
                    and val == 0
                ):
                    val = None
                if val is not None and str(val).strip() not in {"", "-", "NA", "N/A"}:
                    measurements.append(f"{header}: {_format_ontario_number(val, language='en-CA')}")
            if not measurements:
                continue
            if harvested_missing and yield_missing:
                crop_lines.append(
                    f"{crop_name} — {'; '.join(measurements)} (later-season harvest, yield, production, and farm value not yet available)."
                )
            else:
                crop_lines.append(f"{crop_name} — {'; '.join(measurements)}.")
        if not crop_lines:
            continue
        moisture_notes: list[str] = []
        if "Grain Corn" in section_crops:
            moisture_notes.append("Grain Corn estimates use 15.5% standard moisture.")
        if "Fodder Corn" in section_crops:
            moisture_notes.append("Fodder Corn estimates use 70% standard moisture.")
        if "Hay" in section_crops:
            moisture_notes.append("Hay estimates (bales, haylage, silage) are converted to 10% standard moisture.")
        notes_text = f" {' '.join(moisture_notes)}" if moisture_notes else ""
        chunk_body = (
            f"Ontario field crop production workbook table — {year} {category} (Imperial Units). "
            "Province-level crop statistics are regional context only; they do not measure an individual "
            "field, predict field yield, or establish an agronomic management recommendation. "
            f"Columns: {', '.join(column_headers)}. "
            + " ".join(crop_lines)
            + notes_text
            + " Workbook reference: Statistics Canada, Field Crop Reporting Series."
        )
        if answer_evidence_disposition(chunk_body) != "answer_evidence_candidate":
            continue
        section_heading = f"{year} {category}"
        title = _format_title(doc_title, section_heading)
        chunk_crops = list(extract_crop_entities(chunk_body))
        chunk_topics = list(extract_topic_entities(chunk_body))
        tags = sorted(
            set(
                base_tags
                + [str(year), category, "table", "workbook", "crop statistics"]
                + section_crops
                + chunk_crops
                + chunk_topics
            )
        )
        records.append(
            {
                "doc_id": f"{source['id']}:{year}:{category_slug}",
                "title": title,
                "section": section_heading,
                "text": chunk_body,
                "source": source_url,
                "source_id": str(source["id"]),
                "download_url": download_url,
                "publisher": str(source.get("publisher") or ""),
                "source_type": runtime_source_type,
                "document_type": str(source.get("runtime_document_type") or "provincial_crop_statistics"),
                "jurisdiction": jurisdictions,
                "language": list(source.get("language") or ["en-CA"]),
                "authority_tier": "Canadian_official_or_provincial_source",
                "rights_status": license_status,
                "license": license_identifier,
                "license_snapshot": license_snapshot,
                "content_risk_tags": risk_tags,
                "retrieval_policy": "context_only",
                "knowledge_bucket": knowledge_bucket,
                "knowledge_domains": knowledge_domains,
                "crops": [crop.lower() for crop in section_crops],
                "chunk_crops": chunk_crops,
                "chunk_topics": chunk_topics,
                "tags": tags,
                "raw_sha256": raw_sha,
                "chunk_sha256": sha256_text(chunk_body),
                "source_locator": {
                    "precision": "table_cells",
                    "archive_relative_path": lineage_rel,
                    "raw_sha256": raw_sha,
                    "source_url": download_url,
                    "extraction_method": "xlsx_table_section_v2",
                    "table_title": f"{year} {category} (Ontario Field Crop Production Workbook, Imperial Units)",
                    "column_headers": column_headers,
                    "cells": cells,
                },
                "quality": {
                    "extraction_fidelity": "xlsx_section_table_projection_v2",
                    "language": "English",
                    "authority_tier": "Canadian_official_or_provincial_source",
                    "jurisdiction": "; ".join(jurisdictions),
                    "temporal_scope": str((source.get("currency") or {}).get("status") or "workbook_snapshot"),
                    "risk_class": "context_only",
                    "retrieval_eligibility": "context_only",
                    "duplicate_disposition": "pending_global_deduplication",
                    "near_duplicate_disposition": "pending_global_near_duplicate_clustering",
                },
            }
        )
    receipt = {
        "source_id": str(source["id"]),
        "format": "xlsx",
        "lineage_path": lineage_rel,
        "raw_sha256": raw_sha,
        "source_url": download_url,
        "license": license_identifier,
        "sections": len(sections),
        "chunk_count": len(records),
        "extraction_method": "xlsx_table_section_v2",
    }
    return records, receipt


def _restored_curated_companion_records(
    sources_by_id: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Restore the 4 redistributable reviewed MB/AB scouting & rotation sources."""
    records: list[dict[str, Any]] = []
    receipts: list[dict[str, Any]] = []
    for source_id in RESTORED_CURATED_COMPANION_IDS:
        source = sources_by_id.get(source_id)
        input_path = CURATED_INPUTS_DIR / f"{source_id}.jsonl"
        if source is None or not input_path.is_file():
            continue
        if not (source_allowed_for(source, "distributable_bundle") and source_allowed_for(source, "local_rag")):
            continue
        runtime_source_type, knowledge_bucket, knowledge_domains = _source_bucket_and_type(source)
        license_snapshot = source_license_snapshot(source)
        license_status = str(license_snapshot.get("status") or "redistributable")
        license_identifier = str(license_snapshot.get("identifier") or license_status)
        rows = [json.loads(line) for line in input_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        source_raw_sha = ""
        for idx, row in enumerate(rows):
            text = clean_text(str(row.get("text") or ""))
            if not text:
                continue
            lineage = row.get("lineage") if isinstance(row.get("lineage"), dict) else {}
            raw_sha = str(lineage.get("raw_sha256") or _sha256(input_path))
            source_raw_sha = source_raw_sha or raw_sha
            raw_policy = str(row.get("retrieval_policy") or "context_only")
            policy = "requires_live_authority" if raw_policy == "requires_live_authority" else "context_only"
            jurisdictions = list(row.get("jurisdiction") or source.get("jurisdiction") or [])
            chunk_crops = list(row.get("chunk_crops") or extract_crop_entities(text))
            chunk_topics = list(row.get("chunk_topics") or extract_topic_entities(text))
            tags = sorted(set(list(row.get("tags") or []) + chunk_crops + chunk_topics + jurisdictions))
            doc_id = str(row.get("doc_id") or f"{source_id}_semantic_{idx + 1:04d}")
            companion = row.get("semantic_companion") if isinstance(row.get("semantic_companion"), dict) else {}
            companion_path = str(companion.get("companion_path") or input_path.relative_to(ROOT).as_posix())
            source_url = str(row.get("download_url") or row.get("source") or source.get("download_url") or source.get("url") or "")
            records.append(
                {
                    "doc_id": doc_id,
                    "title": str(row.get("title") or source.get("title") or doc_id),
                    "section": str(row.get("title") or source.get("title") or doc_id),
                    "text": text,
                    "source": str(row.get("source") or source.get("url") or ""),
                    "source_id": source_id,
                    "download_url": source_url,
                    "publisher": str(row.get("publisher") or source.get("publisher") or ""),
                    "source_type": runtime_source_type,
                    "document_type": str(row.get("document_type") or source.get("runtime_document_type") or "reviewed_semantic_companion"),
                    "jurisdiction": jurisdictions,
                    "language": list(row.get("language") or source.get("language") or ["en-CA"]),
                    "authority_tier": "Canadian_official_or_provincial_source",
                    "rights_status": license_status,
                    "license": license_identifier,
                    "license_snapshot": license_snapshot,
                    "content_risk_tags": list(row.get("content_risk_tags") or []),
                    "retrieval_policy": policy,
                    "knowledge_bucket": knowledge_bucket,
                    "knowledge_domains": knowledge_domains,
                    "crops": list(row.get("crops") or source.get("crops") or []),
                    "chunk_crops": chunk_crops,
                    "chunk_topics": chunk_topics,
                    "tags": tags,
                    "semantic_companion": companion,
                    "raw_sha256": raw_sha,
                    "chunk_sha256": sha256_text(text),
                    "source_locator": {
                        "precision": "json_document_chunk",
                        "archive_relative_path": companion_path,
                        "raw_sha256": raw_sha,
                        "source_url": source_url,
                        "extraction_method": "reviewed_semantic_companion_v1",
                        "json_document_id": doc_id,
                        "chunk_index": idx,
                        "chunk_text_sha256": sha256_text(text),
                    },
                    "quality": {
                        "extraction_fidelity": "reviewed_semantic_companion_exact_hash",
                        "language": "English",
                        "authority_tier": "Canadian_official_or_provincial_source",
                        "jurisdiction": "; ".join(jurisdictions),
                        "temporal_scope": str((source.get("currency") or {}).get("status") or "reviewed_context_snapshot"),
                        "risk_class": policy,
                        "retrieval_eligibility": policy,
                        "duplicate_disposition": "pending_global_deduplication",
                        "near_duplicate_disposition": "pending_global_near_duplicate_clustering",
                    },
                }
            )
        receipts.append(
            {
                "source_id": source_id,
                "format": "reviewed_semantic_companion",
                "lineage_path": input_path.relative_to(ROOT).as_posix(),
                "raw_sha256": source_raw_sha,
                "source_url": str(source.get("download_url") or source.get("url") or ""),
                "license": license_identifier,
                "chunk_count": len(rows),
                "extraction_method": "reviewed_semantic_companion_v1",
            }
        )
    return records, receipts


def _resolve_raw_artifact(
    source: dict[str, Any],
    *,
    cache_dir: Path | None,
    archive: Path | None,
    download: bool,
) -> Path | None:
    fmt = str(source.get("format") or "").lower()
    ext = ".pdf" if fmt == "pdf" else ".xlsx" if fmt == "xlsx" else ".html"
    if cache_dir is not None:
        candidate = cache_dir / str(source["id"]) / f"source{ext}"
        if candidate.is_file() and candidate.stat().st_size >= 1024:
            return candidate
        alt = source_raw_path(source, cache_dir)
        if alt.is_file() and alt.stat().st_size >= 1024:
            return alt
    if archive is not None:
        lineage_file = DEFAULT_RAW_LINEAGE_DIR / str(source["id"]) / f"source{ext}.lineage.json"
        if lineage_file.is_file():
            expected_sha = json.loads(lineage_file.read_text(encoding="utf-8")).get("raw_sha256")
            for path in archive.glob(f"data/raw/**/*{ext}"):
                if path.is_file() and not path.name.startswith("._") and _sha256(path) == expected_sha:
                    return path
    if download and cache_dir is not None:
        return download_source(source, cache_dir, force=False)
    return None


_PROJECT_BOUNDARY_DOMAINS: dict[str, list[str]] = {
    "boundary_product_label_required": ["crop_protection", "farmer_knowledge", "field_data", "operations"],
    "boundary_label_versioning": ["crop_protection", "farmer_knowledge", "field_data", "operations"],
    "boundary_fertility_rate_required_data": ["farmer_knowledge", "field_data", "nutrient_management", "soil_health"],
    "boundary_soil_test_method_units": ["farmer_knowledge", "field_data", "nutrient_management", "soil_health"],
    "boundary_field_data_prescription": ["farm_management", "farmer_knowledge", "field_data", "nutrient_management", "operations"],
    "boundary_regulated_advice_record": ["crop_protection", "farm_management", "farmer_knowledge", "field_data", "nutrient_management", "operations"],
}


def _project_records(path: Path, *, evidence_tier: str, eligibility: str, source_kind: str) -> list[dict[str, Any]]:
    raw_sha = _sha256(path)
    source_url = f"https://github.com/Tknecht4/open_agronomy_agent/blob/main/{path.relative_to(ROOT).as_posix()}"
    records: list[dict[str, Any]] = []
    for index, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        source = json.loads(line)
        text = str(source.get("text") or "").strip()
        if not text:
            continue
        doc_id = str(source.get("doc_id") or f"{source_kind}:{index + 1}")
        source_id = str(source.get("source_id") or source_kind)
        explicit_meta: dict[str, Any] = {}
        if source_kind == "project_boundary":
            explicit_meta = {
                "source_type": str(source.get("source_type") or "boundary"),
                "knowledge_bucket": str(source.get("knowledge_bucket") or "farmer_knowledge"),
                "knowledge_domains": list(
                    source.get("knowledge_domains")
                    or _PROJECT_BOUNDARY_DOMAINS.get(
                        doc_id,
                        ["crop_protection", "farmer_knowledge", "field_data", "nutrient_management"],
                    )
                ),
            }
        records.append(
            {
                **source,
                **explicit_meta,
                "doc_id": doc_id,
                "text": text,
                "source_id": source_id,
                "authority_tier": evidence_tier,
                "rights_status": "project_authored",
                "jurisdiction": list(source.get("jurisdiction") or ["not_jurisdiction_specific"]),
                "retrieval_policy": eligibility,
                "raw_sha256": raw_sha,
                "chunk_sha256": sha256_text(text),
                "source_locator": {
                    "precision": "json_document_chunk",
                    "archive_relative_path": path.relative_to(ROOT).as_posix(),
                    "raw_sha256": raw_sha,
                    "source_url": source_url,
                    "extraction_method": "checked_in_jsonl_record_v1",
                    "json_document_id": doc_id,
                    "chunk_index": index,
                    "chunk_text_sha256": sha256_text(text),
                },
                "quality": {
                    "extraction_fidelity": "checked_in_source_record_exact_hash",
                    "language": "English",
                    "authority_tier": evidence_tier,
                    "jurisdiction": "; ".join(source.get("jurisdiction") or ["not_jurisdiction_specific"]),
                    "temporal_scope": "repository_source_snapshot",
                    "risk_class": eligibility,
                    "retrieval_eligibility": eligibility,
                    "duplicate_disposition": "pending_global_deduplication",
                    "near_duplicate_disposition": "pending_global_near_duplicate_clustering",
                },
            }
        )
    return records


def _deduplicate(records: Iterable[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    records = list(records)
    kept: list[dict[str, Any]] = []
    clusters: dict[str, list[str]] = defaultdict(list)
    by_id: dict[str, dict[str, Any]] = {}
    for record in sorted(records, key=lambda value: (str(value.get("source_id")), str(value.get("doc_id")))):
        doc_id = str(record.get("doc_id") or "")
        by_id[doc_id] = record
        normalized = normalized_text_sha256(str(record.get("text") or ""))
        clusters[normalized].append(doc_id)
    for normalized, members in sorted(clusters.items()):
        winner = sorted(members)[0]
        record = dict(by_id[winner])
        quality = dict(record["quality"])
        quality["duplicate_disposition"] = "retained_first_exact_normalized_text"
        quality["near_duplicate_disposition"] = "not_clustered"
        record["quality"] = quality
        kept.append(record)
    cluster_rows = [
        {
            "cluster_id": f"exact-{index:06d}",
            "normalized_text_sha256": normalized,
            "member_doc_ids": sorted(members),
            "disposition": "retained_first_exact_normalized_text",
            "retained_doc_id": sorted(members)[0],
        }
        for index, (normalized, members) in enumerate(sorted(clusters.items()), start=1)
        if len(members) > 1
    ]
    return sorted(kept, key=lambda value: str(value["doc_id"])), cluster_rows


def _write_component(output: Path, name: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    shards: list[dict[str, Any]] = []
    for index, shard in enumerate(shard_records(records, maximum_bytes=MAX_SHARD_BYTES), start=1):
        path = output / "shards" / f"{name}-{index:04d}.jsonl"
        rows, digest, size = write_jsonl(path, shard)
        policies = {str(row.get("retrieval_policy") or "") for row in shard}
        shards.append(
            {
                "path": path.relative_to(output).as_posix(),
                "rows": rows,
                "bytes": size,
                "sha256": digest,
                "retrieval_policies": sorted(policies),
            }
        )
    return shards


def build(
    *,
    archive: Path | None = None,
    source_cache: Path | None = None,
    download: bool = False,
    manifest_path: Path = DEFAULT_MANIFEST,
    lineage_dir: Path = DEFAULT_RAW_LINEAGE_DIR,
    output: Path = DEFAULT_OUTPUT,
) -> dict[str, Any]:
    if output.exists():
        shutil.rmtree(output)

    source_manifest = load_canada_source_manifest(manifest_path)
    sources_by_id = {str(s["id"]): s for s in source_manifest["sources"]}
    canadian_records: list[dict[str, Any]] = []
    source_receipts: list[dict[str, Any]] = []
    skipped_sources: list[dict[str, Any]] = []

    restored_records, restored_receipts = _restored_curated_companion_records(sources_by_id)
    canadian_records.extend(restored_records)
    source_receipts.extend(restored_receipts)

    for source in sorted(source_manifest["sources"], key=lambda s: str(s["id"])):
        sid = str(source["id"])
        if sid in EXCLUDED_TEXT_SOURCE_IDS or sid in RESTORED_CURATED_COMPANION_IDS:
            continue
        if source.get("content_mode") != "corpus_document":
            continue
        if not (source_allowed_for(source, "distributable_bundle") and source_allowed_for(source, "local_rag")):
            continue
        if (source.get("ingest_policy") or {}).get("emit_source_chunks", True) is False:
            continue
        fmt = str(source.get("format") or "").lower()
        if fmt not in {"pdf", "html", "xlsx"}:
            skipped_sources.append({"source_id": sid, "reason": f"unsupported_format:{fmt}"})
            continue
        raw_path = _resolve_raw_artifact(source, cache_dir=source_cache, archive=archive, download=download)
        if raw_path is None:
            skipped_sources.append({"source_id": sid, "reason": "raw_artifact_not_in_cache"})
            continue
        raw_sha = _sha256(raw_path)
        sidecar_path = _write_lineage_sidecar(source, raw_path, raw_sha=raw_sha, lineage_root=lineage_dir)
        lineage_rel = sidecar_path.relative_to(ROOT).as_posix() if sidecar_path.is_relative_to(ROOT) else str(sidecar_path)
        if fmt == "pdf":
            recs, receipt = _extract_pdf_source_records(source, raw_path, raw_sha=raw_sha, lineage_rel=lineage_rel)
        elif fmt == "xlsx":
            recs, receipt = _extract_xlsx_source_records(source, raw_path, raw_sha=raw_sha, lineage_rel=lineage_rel)
        else:
            recs, receipt = _extract_html_source_records(source, raw_path, raw_sha=raw_sha, lineage_rel=lineage_rel)
        if recs:
            canadian_records.extend(recs)
            source_receipts.append(receipt)
        else:
            skipped_sources.append({"source_id": sid, "reason": "no_extractable_chunks"})

    project = _project_records(
        ROOT / PROJECT_CONTEXT_SOURCE,
        evidence_tier="internal_synthesis",
        eligibility="context_only",
        source_kind="project_seed",
    )
    boundary = _project_records(
        ROOT / PROJECT_DECISIVE_SOURCE,
        evidence_tier="project_safety_policy",
        eligibility="decisive",
        source_kind="project_boundary",
    )
    components = {
        "canadian_context": [row for row in canadian_records if row["retrieval_policy"] == "context_only"],
        "canadian_live": [row for row in canadian_records if row["retrieval_policy"] == "requires_live_authority"],
        "project_context": project,
        "project_decisive": boundary,
    }
    all_records, exact_clusters = _deduplicate(record for records in components.values() for record in records)
    by_component: dict[str, list[dict[str, Any]]] = defaultdict(list)
    all_ids = {str(record["doc_id"]): record for record in all_records}
    for name, records in components.items():
        by_component[name] = [all_ids[str(record["doc_id"])] for record in records if str(record["doc_id"]) in all_ids]
    shards = [entry for name in sorted(by_component) for entry in _write_component(output, name, by_component[name])]
    ledger: list[dict[str, Any]] = []
    for shard in shards:
        path = output / shard["path"]
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            ledger.append(
                quality_ledger_row(
                    record,
                    corpus_path=shard["path"],
                    duplicate_cluster=normalized_text_sha256(record["text"]),
                    duplicate_disposition=record["quality"]["duplicate_disposition"],
                )
            )
    ledger_path = output / "quality_ledger.json"
    ledger_path.write_text(
        json.dumps({"schema_version": "open_agronomy_agent.corpus_quality_ledger.v1", "rows": ledger}, indent=2) + "\n",
        encoding="utf-8",
    )
    clusters_path = output / "exact_duplicate_clusters.json"
    clusters_path.write_text(
        json.dumps(
            {"schema_version": "open_agronomy_agent.corpus_exact_duplicate_clusters.v1", "clusters": exact_clusters},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    source_receipt = {
        "schema_version": "open_agronomy_agent.active_corpus_source_receipt.v2",
        "source_manifest_path": manifest_path.relative_to(ROOT).as_posix() if manifest_path.is_relative_to(ROOT) else str(manifest_path),
        "source_manifest_sha256": _sha256(manifest_path),
        "raw_binaries_committed": False,
        "admitted_raw_sources": sorted(source_receipts, key=lambda r: str(r["source_id"])),
        "skipped_sources": skipped_sources,
        "excluded_text_sources": sorted(EXCLUDED_TEXT_SOURCE_IDS),
        "soilwise_text_shard_retired": True,
        "reason": (
            "All Canadian active chunks are extracted from commercially redistributable Canadian open government "
            "sources (OGLA, OpenMB, OGL-Ontario, OGL-Canada) or reviewed semantic companions with per-chunk policy segregation. "
            "SoilWise remains active as a governed knowledge graph in graph_paths."
        ),
    }
    source_receipt_path = output / "source_receipt.json"
    source_receipt_path.write_text(json.dumps(source_receipt, indent=2) + "\n", encoding="utf-8")
    manifest = {
        "schema_version": CORPUS_RELEASE_SCHEMA,
        "store_id": "offline-agronomy",
        "profile": "active-development-offline-corpus",
        "shards": shards,
        "row_count": sum(item["rows"] for item in shards),
        "component_rows": {name: len(values) for name, values in sorted(by_component.items())},
        "quality_ledger_path": ledger_path.relative_to(output).as_posix(),
        "quality_ledger_sha256": _sha256(ledger_path),
        "exact_duplicate_clusters_path": clusters_path.relative_to(output).as_posix(),
        "exact_duplicate_clusters_sha256": _sha256(clusters_path),
        "source_receipt_path": source_receipt_path.relative_to(output).as_posix(),
        "source_receipt_sha256": _sha256(source_receipt_path),
        "unrecoverable_legacy_rows_excluded": 0,
        "jurisdiction_policy": "Canadian official sources rank before U.S. analogue context; community sources are not loaded.",
    }
    manifest["store_sha256"] = hashlib.sha256(canonical_json(manifest).encode("utf-8")).hexdigest()
    (output / "store_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def refresh_project_context(*, previous: Path, output: Path) -> dict[str, Any]:
    """Rebuild project context without re-extracting unchanged external sources.

    The input is a complete hash-verified release, never loose legacy chunks.
    No external record, policy or source receipt is regenerated or promoted.
    This narrow path cannot add/remove IDs or change duplicate membership.
    """
    previous, output = previous.resolve(), output.resolve()
    if output.exists() or output.is_relative_to(previous) or previous.is_relative_to(output):
        raise ValueError("refresh requires a new, separate output directory")
    manifest = json.loads((previous / "store_manifest.json").read_text())
    claimed = manifest.pop("store_sha256")
    if manifest["schema_version"] != CORPUS_RELEASE_SCHEMA or sha256_text(canonical_json(manifest)) != claimed:
        raise ValueError("previous store identity mismatch")
    members = [(item["path"], item["sha256"]) for item in manifest["shards"]]
    members += [
        (manifest[key + "_path"], manifest[key + "_sha256"])
        for key in ("quality_ledger", "exact_duplicate_clusters", "source_receipt")
    ]
    names = [name for name, _ in members]
    if len(set(names)) != len(names):
        raise ValueError("duplicate release member paths")
    for name, digest in members:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name or name == ".":
            raise ValueError(f"noncanonical release member path: {name}")
        path = previous / name
        if path.is_symlink() or not path.resolve().is_relative_to(previous) or _sha256(path) != digest:
            raise ValueError(f"previous release member mismatch: {name}")
    project_shards = [item for item in manifest["shards"] if Path(item["path"]).name.startswith("project_context-")]
    if len(project_shards) != 1:
        raise ValueError("refresh supports one project-context shard")
    shard = project_shards[0]
    old_project = [json.loads(line) for line in (previous / shard["path"]).read_text().splitlines() if line.strip()]
    project = _project_records(
        ROOT / PROJECT_CONTEXT_SOURCE,
        evidence_tier="internal_synthesis",
        eligibility="context_only",
        source_kind="project_seed",
    )
    old_ids = {row["doc_id"] for row in old_project}
    if len(old_ids) != len(old_project) or old_ids != {row["doc_id"] for row in project} or len(project) != len(old_project):
        raise ValueError("project document membership changed; full rebuild required")
    clusters = json.loads((previous / manifest["exact_duplicate_clusters_path"]).read_text())["clusters"]
    if any(old_ids.intersection(row["member_doc_ids"]) for row in clusters):
        raise ValueError("project duplicate membership requires full rebuild")
    external_hashes = set()
    for item in manifest["shards"]:
        if item is not shard:
            external_hashes.update(
                normalized_text_sha256(json.loads(line)["text"])
                for line in (previous / item["path"]).read_text().splitlines()
                if line.strip()
            )
    hashes = [normalized_text_sha256(row["text"]) for row in project]
    if len(set(hashes)) != len(hashes) or external_hashes.intersection(hashes):
        raise ValueError("new project duplicates require full rebuild")
    project, _ = _deduplicate(project)
    # All validation precedes output creation; the previous release stays intact.
    output.mkdir(parents=True)
    for name, _ in members:
        destination = output / name
        if not destination.resolve().is_relative_to(output):
            raise ValueError(f"release destination escapes output: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(previous / name, destination)
    rows, digest, size = write_jsonl(output / shard["path"], project)
    shard.update(rows=rows, sha256=digest, bytes=size)
    ledger = []
    for item in manifest["shards"]:
        for line in (output / item["path"]).read_text().splitlines():
            record = json.loads(line)
            ledger.append(
                quality_ledger_row(
                    record,
                    corpus_path=item["path"],
                    duplicate_cluster=normalized_text_sha256(record["text"]),
                    duplicate_disposition=record["quality"]["duplicate_disposition"],
                )
            )
    ledger_path = output / manifest["quality_ledger_path"]
    ledger_path.write_text(
        json.dumps({"schema_version": "open_agronomy_agent.corpus_quality_ledger.v1", "rows": ledger}, indent=2) + "\n"
    )
    manifest["quality_ledger_sha256"] = _sha256(ledger_path)
    manifest["store_sha256"] = sha256_text(canonical_json(manifest))
    (output / "store_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source-cache", type=Path, help="external scratch cache holding raw downloaded PDFs/HTMLs")
    mode.add_argument("--archive", type=Path, help="mounted historical source archive")
    mode.add_argument("--refresh-project-context-from", type=Path, help="hash-verified previous complete store; output must be new")
    parser.add_argument("--download", action="store_true", help="download missing rights-cleared sources into --source-cache")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--lineage-dir", type=Path, default=DEFAULT_RAW_LINEAGE_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.refresh_project_context_from:
        manifest = refresh_project_context(previous=args.refresh_project_context_from, output=args.output)
    else:
        manifest = build(
            archive=args.archive,
            source_cache=args.source_cache,
            download=args.download,
            manifest_path=args.manifest,
            lineage_dir=args.lineage_dir,
            output=args.output,
        )
    print(
        json.dumps(
            {
                "output": str(args.output),
                "rows": manifest["row_count"],
                "component_rows": manifest["component_rows"],
                "sha256": manifest["store_sha256"],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

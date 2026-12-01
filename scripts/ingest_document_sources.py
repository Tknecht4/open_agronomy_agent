#!/usr/bin/env python3
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html.parser
import json
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agronomy_agent.canada_sources import (  # noqa: E402
    SCHEMA_VERSION as CANADA_SOURCE_SCHEMA_VERSION,
    load_canada_source_manifest,
    source_allowed_for,
    source_license_snapshot as registry_source_license_snapshot,
)
from agronomy_agent.query_context import extract_crop_entities, extract_topic_entities  # noqa: E402

DEFAULT_MANIFEST = ROOT / "data" / "manifests" / "rag_corpus_expansion_sources.json"
DEFAULT_RAW_DIR = ROOT / "data" / "raw" / "documents"
DEFAULT_OUTPUT = ROOT / "data" / "derived" / "rag" / "document_expansion_rag_corpus.jsonl"
DEFAULT_SUMMARY = ROOT / "data" / "derived" / "rag" / "document_expansion_summary.json"
DEFAULT_SHARD_DIR = ROOT / "data" / "derived" / "rag" / "document_expansion_shards"
EXTRACTOR_SCHEMA_VERSION = 10
SOURCE_SHARD_RECEIPT_SCHEMA_VERSION = "open_agronomy_agent.document_source_shard_receipt.v1"
SOURCE_SHARD_INDEX_SCHEMA_VERSION = "open_agronomy_agent.document_source_shard_index.v1"
SOURCE_SHARD_SUMMARY_SCHEMA_VERSION = "open_agronomy_agent.document_source_shard_summary.v1"
LEGACY_LOCAL_RAG_LICENSE_STATUSES = {
    "CC-BY-4.0",
    "CC-BY-IGO-3.0_for_listed_languages",
    "us_government_public_source_with_citation",
}

_SAFE_SOURCE_ARTIFACT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class RawSha256MismatchError(RuntimeError):
    """A source's fetched or reused raw bytes differ from its declared pin."""


_HTML_SKIP_TAGS = {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "form"}
_HTML_CHROME_TOKENS = (
    "access-links",
    "sidemenu",
    "breadcrumb",
    "navigation",
    "nav_inner",
    "top-links",
    "site-footer",
    "share_toolbox",
    "addthis_",
    "skip-link",
    "cookie-banner",
    "col-left",
)
_HTML_MAIN_IDS = {"main-content", "wb-cont", "maincontent", "content-main"}


class VisibleTextParser(html.parser.HTMLParser):
    def __init__(self, *, restrict_to_main: bool = False) -> None:
        super().__init__()
        self._skip_depth = 0
        self._skip_tags: list[str] = []
        self._restrict_to_main = restrict_to_main
        self._in_main = not restrict_to_main
        self._main_depth = 0
        self._in_heading_level: int | None = None
        self._heading_buf: list[str] = []
        self._cell_depth = 0
        self._cell_buf: list[str] = []
        self._row_cells: list[str] = []
        self._in_tr = False
        self.parts: list[str] = []
        self.events: list[tuple[str, Any]] = []  # ("heading", (level, text)) | ("text", str) | ("break", None) | ("row_break", None)

    def _flush_cell(self) -> None:
        if not self._cell_buf:
            return
        cell_text = " ".join(" ".join(self._cell_buf).split()).strip(" ;")
        cell_text = re.sub(r"\s*;\s*(?:;\s*)*", "; ", cell_text).strip(" ;")
        self._cell_buf = []
        if cell_text:
            self._row_cells.append(cell_text)

    def _flush_row(self) -> None:
        self._flush_cell()
        if not self._row_cells:
            return
        row_line = " | ".join(self._row_cells)
        self._row_cells = []
        self.parts.append("\n")
        self.parts.append(row_line)
        self.parts.append("\n")
        self.events.append(("row_break", None))
        self.events.append(("text", row_line))
        self.events.append(("row_break", None))

    def _is_chrome_or_hidden(self, tag: str, attrs: list[tuple[str, str | None]]) -> bool:
        if tag in _HTML_SKIP_TAGS:
            return True
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if attr_map.get("aria-hidden", "").strip().lower() == "true":
            return True
        style = attr_map.get("style", "").replace(" ", "").lower()
        if "display:none" in style or "visibility:hidden" in style:
            return True
        ident = f"{attr_map.get('id', '')} {attr_map.get('class', '')}".lower()
        if ident.strip():
            for token in _HTML_CHROME_TOKENS:
                if token in ident:
                    return True
            if re.search(r"(?:^|\s)(?:header|footer|search|logo)(?:\s|$)", ident):
                return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if self._restrict_to_main and not self._in_main:
            if tag == "main" or attr_map.get("id", "").strip().lower() in _HTML_MAIN_IDS:
                self._in_main = True
                self._main_depth = 1
            return
        if self._restrict_to_main and self._in_main and tag not in {"br", "img", "hr", "input", "meta", "link"}:
            self._main_depth += 1
        if self._skip_depth:
            if tag not in {"br", "img", "hr", "input", "meta", "link"}:
                self._skip_depth += 1
            return
        if self._is_chrome_or_hidden(tag, attrs):
            if tag not in {"br", "img", "hr", "input", "meta", "link"}:
                self._skip_depth = 1
            return
        if tag in {"h1", "h2", "h3", "h4"}:
            self._flush_row()
            self._cell_depth = 0
            self._in_tr = False
            self._in_heading_level = int(tag[1])
            self._heading_buf = []
            self.parts.append("\n\n")
            self.events.append(("break", None))
        elif tag == "tr":
            self._flush_row()
            self._in_tr = True
            self._cell_depth = 0
        elif tag in {"td", "th"}:
            if self._cell_depth > 0:
                self._flush_cell()
            self._cell_depth = 1
            self._in_tr = True
        elif self._cell_depth > 0:
            if tag in {"p", "br", "li", "div"} and self._cell_buf:
                self._cell_buf.append(";")
        elif tag in {"p", "br", "li", "section", "article", "div", "table", "ul", "ol"}:
            if tag == "table":
                self._flush_row()
            self.parts.append("\n\n" if tag in {"p", "section", "article", "table"} else "\n")
            self.events.append(("break", None))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._restrict_to_main and not self._in_main:
            return
        if self._skip_depth:
            if tag not in {"br", "img", "hr", "input", "meta", "link"}:
                self._skip_depth = max(0, self._skip_depth - 1)
        else:
            if tag in {"h1", "h2", "h3", "h4"} and self._in_heading_level is not None:
                heading = " ".join("".join(self._heading_buf).split()).strip()
                if heading:
                    self.events.append(("heading", (self._in_heading_level, heading)))
                self._in_heading_level = None
                self._heading_buf = []
                self.parts.append("\n\n")
                self.events.append(("break", None))
            elif tag in {"td", "th"}:
                self._flush_cell()
                self._cell_depth = 0
            elif tag == "tr":
                self._flush_row()
                self._in_tr = False
                self._cell_depth = 0
            elif tag == "table":
                self._flush_row()
                self._in_tr = False
                self._cell_depth = 0
                self.parts.append("\n\n")
                self.events.append(("break", None))
            elif self._cell_depth > 0:
                if tag in {"p", "li", "div"} and self._cell_buf:
                    self._cell_buf.append(";")
            elif tag in {"p", "li", "section", "article"}:
                self.parts.append("\n\n" if tag in {"p", "section", "article"} else "\n")
                self.events.append(("break", None))
        if self._restrict_to_main and self._in_main and tag not in {"br", "img", "hr", "input", "meta", "link"}:
            self._main_depth -= 1
            if self._main_depth <= 0:
                self._in_main = False

    def handle_data(self, data: str) -> None:
        if not self._in_main or self._skip_depth:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._in_heading_level is not None:
            self._heading_buf.append(text + " ")
            self.parts.append(text)
            return
        if self._cell_depth > 0:
            self._cell_buf.append(text)
            return
        self.parts.append(text)
        self.events.append(("text", text))

    def text(self) -> str:
        self._flush_row()
        raw = " ".join(self.parts)
        raw = re.sub(r"\s*\n\s*", "\n", raw)
        raw = re.sub(r"[ \t]{2,}", " ", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()

    def sections(self) -> list[tuple[list[str], str]]:
        self._flush_row()
        stack: list[tuple[int, str]] = []
        sections: list[tuple[list[str], list[str]]] = []
        current_heading: list[str] = []
        current_parts: list[str] = []

        def _flush() -> None:
            nonlocal current_parts
            raw = " ".join(current_parts)
            raw = re.sub(r"[ \t]*\n[ \t]*", "\n", raw)
            raw = re.sub(r"[ \t]{2,}", " ", raw)
            raw = re.sub(r"\n{3,}", "\n\n", raw).strip()
            if raw:
                sections.append((list(current_heading), [raw]))
            current_parts = []

        for kind, payload in self.events:
            if kind == "heading":
                _flush()
                level, heading = payload
                while stack and stack[-1][0] >= level:
                    stack.pop()
                stack.append((level, heading))
                current_heading = [item[1] for item in stack]
            elif kind == "break":
                if current_parts and current_parts[-1] != "\n\n":
                    current_parts.append("\n\n")
            elif kind == "row_break":
                if current_parts and current_parts[-1] not in {"\n", "\n\n"}:
                    current_parts.append("\n")
            elif kind == "text":
                current_parts.append(payload)
        _flush()
        return [(headings, "\n\n".join(parts)) for headings, parts in sections]


def safe_id(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")[:80]
    digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]
    return f"{slug}_{digest}" if slug else digest


def load_manifest(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") == CANADA_SOURCE_SCHEMA_VERSION:
        return load_canada_source_manifest(path)
    return payload


def semantic_companion_sha256(source: dict[str, Any]) -> str | None:
    ingest_policy = source.get("ingest_policy") or {}
    companion_value = str(ingest_policy.get("semantic_companion_path") or "").strip()
    if not companion_value:
        return None
    companion_path = Path(companion_value)
    if not companion_path.is_absolute():
        companion_path = ROOT / companion_path
    if not companion_path.is_file():
        raise ValueError(f"semantic companion does not exist for {source.get('id')}: {companion_value}")
    actual_sha256 = sha256_path(companion_path)
    expected_sha256 = str(ingest_policy.get("semantic_companion_sha256") or "").strip()
    if not expected_sha256:
        raise ValueError(f"semantic companion SHA-256 is not declared for {source.get('id')}")
    if actual_sha256 != expected_sha256:
        raise ValueError(
            f"semantic companion SHA-256 mismatch for {source.get('id')}: "
            f"expected {expected_sha256}, observed {actual_sha256}"
        )
    return actual_sha256


def selected_sources(
    manifest: dict[str, Any],
    source_ids: set[str],
    buckets: set[str],
    priority: set[str],
    *,
    use_case: str = "local_rag",
) -> list[dict[str, Any]]:
    sources = manifest.get("sources", [])
    if source_ids:
        sources = [source for source in sources if source["id"] in source_ids]
    if buckets:
        sources = [source for source in sources if buckets.intersection(source.get("buckets", []))]
    if priority:
        sources = [source for source in sources if source.get("priority") in priority]
    if manifest.get("schema_version") == CANADA_SOURCE_SCHEMA_VERSION:
        sources = [
            source
            for source in sources
            if source.get("content_mode") != "structured_snapshot"
            and source_allowed_for(source, use_case)
            and source_allowed_for(source, "download")
        ]
    else:
        sources = [
            source
            for source in sources
            if source.get("license_status") in LEGACY_LOCAL_RAG_LICENSE_STATUSES
        ]
    return sources


def sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_expected_raw_sha256(source: dict[str, Any]) -> str | None:
    """Return a source's optional pinned raw SHA-256 in canonical lowercase."""

    value = source.get("expected_raw_sha256")
    if value is None:
        return None
    expected = str(value).strip()
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError(
            f"source {source.get('id', '<unknown>')} expected_raw_sha256 must be a "
            "64-character hexadecimal SHA-256"
        )
    return expected.lower()


def verify_expected_raw_sha256(
    source: dict[str, Any],
    path: Path,
    *,
    phase: str,
) -> str:
    """Hash a raw file and fail closed when its registry pin does not match."""

    actual = sha256_path(path)
    expected = source_expected_raw_sha256(source)
    if expected is not None and actual != expected:
        raise RawSha256MismatchError(
            f"{phase} raw SHA-256 mismatch for {source['id']}: "
            f"expected {expected}, got {actual}"
        )
    return actual


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def raw_lineage(source: dict[str, Any], raw_path: Path) -> dict[str, Any]:
    sidecar_path = raw_path.with_suffix(raw_path.suffix + ".lineage.json")
    raw_sha256 = verify_expected_raw_sha256(source, raw_path, phase="raw lineage")
    cached = json.loads(sidecar_path.read_text(encoding="utf-8")) if sidecar_path.is_file() else {}
    fetched_at = cached.get("fetched_at")
    if cached.get("raw_sha256") != raw_sha256 or not fetched_at:
        fetched_at = dt.datetime.fromtimestamp(raw_path.stat().st_mtime, tz=dt.timezone.utc).isoformat(timespec="seconds")
    lineage = {
        "source_id": source["id"],
        "canonical_url": source.get("url"),
        "download_url": source.get("download_url") or source.get("url"),
        "fetched_at": fetched_at,
        "raw_sha256": raw_sha256,
        "expected_raw_sha256": source_expected_raw_sha256(source),
        "raw_bytes": raw_path.stat().st_size,
        "raw_path": str(raw_path),
    }
    sidecar_path.write_text(json.dumps(lineage, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return lineage


def _download_with_curl(url: str, destination: Path, timeout: int) -> None:
    subprocess.run(
        [
            "curl",
            "-L",
            "--fail",
            "--retry",
            "2",
            "--retry-delay",
            "2",
            "--max-time",
            str(timeout),
            "-o",
            str(destination),
            url,
        ],
        check=True,
    )


def _validate_downloaded_raw(source: dict[str, Any], path: Path) -> None:
    if path.stat().st_size < 1024:
        preview = path.read_text(encoding="utf-8", errors="ignore")[:300]
        raise RuntimeError(f"download for {source['id']} was too small; preview={preview!r}")
    if source.get("format") == "pdf":
        head = path.read_bytes()[:1024]
        if not head.startswith(b"%PDF"):
            preview = path.read_text(encoding="utf-8", errors="ignore")[:300]
            raise RuntimeError(
                f"download for {source['id']} did not return a PDF; preview={preview!r}"
            )
    verify_expected_raw_sha256(source, path, phase="downloaded")


def source_raw_path(source: dict[str, Any], raw_dir: Path) -> Path:
    url = source.get("download_url") or source["url"]
    suffix = Path(urlparse(url).path).suffix
    if not suffix:
        suffix = ".pdf" if source.get("format") == "pdf" else ".html"
    return raw_dir / source["id"] / f"source{suffix}"


def verify_existing_pinned_raw(source: dict[str, Any], raw_dir: Path) -> None:
    """Reject on-disk raw drift before reusing an existing extraction shard."""

    if source_expected_raw_sha256(source) is None:
        return
    raw_path = source_raw_path(source, raw_dir)
    if raw_path.is_file():
        verify_expected_raw_sha256(source, raw_path, phase="reused")


def download_source(source: dict[str, Any], raw_dir: Path, force: bool = False, timeout: int = 180) -> Path:
    # Validate the optional registry pin before treating a pre-existing local
    # artifact as trusted.  Existing source records without a pin retain the
    # historical reuse behavior.
    source_expected_raw_sha256(source)
    url = source.get("download_url") or source["url"]
    out = source_raw_path(source, raw_dir)
    if out.exists() and not force:
        verify_expected_raw_sha256(source, out, phase="reused")
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    req = Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) agronomy-agent-corpus-builder/0.1",
            "Accept": "text/html,application/pdf,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    tmp = out.with_suffix(out.suffix + ".part")
    errors: list[str] = []
    for attempt in range(1, 4):
        try:
            with urlopen(req, timeout=timeout) as response, tmp.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
            break
        except Exception as exc:  # noqa: BLE001 - collect retry diagnostics
            errors.append(f"urlopen attempt {attempt}: {exc!r}")
            tmp.unlink(missing_ok=True)
            try:
                _download_with_curl(url, tmp, timeout)
                break
            except subprocess.CalledProcessError as curl_exc:
                errors.append(f"curl attempt {attempt}: {curl_exc!r}")
                tmp.unlink(missing_ok=True)
                time.sleep(min(10, attempt * 2))
    if not tmp.exists():
        raise RuntimeError(f"download failed for {source['id']}: {' | '.join(errors)}")

    # A successful transport can still be an HTML error page, a truncated body,
    # or a changed edition.  Validate the temporary bytes before they replace a
    # known-good raw artifact.  Keep the historical curl fallback for a bad
    # response, but apply the same checks before promotion.
    try:
        _validate_downloaded_raw(source, tmp)
    except RawSha256MismatchError:
        tmp.unlink(missing_ok=True)
        raise
    except RuntimeError as initial_validation_error:
        errors.append(f"download validation: {initial_validation_error}")
        tmp.unlink(missing_ok=True)
        try:
            _download_with_curl(url, tmp, timeout)
            _validate_downloaded_raw(source, tmp)
        except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(
                f"download validation failed for {source['id']}: {' | '.join(errors)} | {exc!r}"
            ) from exc
    tmp.replace(out)
    return out


def extract_pdf(path: Path) -> tuple[str, dict[str, Any]]:
    try:
        import pymupdf as fitz  # type: ignore
    except Exception as exc:  # pragma: no cover - dependency varies by machine
        try:
            import fitz  # type: ignore
        except Exception:
            raise RuntimeError("PDF extraction requires PyMuPDF/fitz in the local environment") from exc

    doc = fitz.open(str(path))
    page_text: list[str] = []
    low_text_pages = 0
    low_text_page_numbers: list[int] = []
    for page in doc:
        text = page.get_text("text").strip()
        if len(text) < 120:
            low_text_pages += 1
            low_text_page_numbers.append(page.number + 1)
        page_text.append(f"\n\n[page {page.number + 1}]\n{text}")
    return "\n".join(page_text).strip(), {
        "pages": doc.page_count,
        "low_text_pages": low_text_pages,
        "low_text_page_numbers": low_text_page_numbers,
    }


def _html_has_main_container(raw_html: str) -> bool:
    return bool(
        re.search(
            r"<main\b|id\s*=\s*[\"'](?:main-content|wb-cont|maincontent|content-main)[\"']",
            raw_html,
            re.IGNORECASE,
        )
    )


def extract_html(path: Path) -> tuple[str, dict[str, Any]]:
    raw_html = path.read_text(encoding="utf-8", errors="ignore")
    restrict = _html_has_main_container(raw_html)
    parser = VisibleTextParser(restrict_to_main=restrict)
    parser.feed(raw_html)
    text = parser.text()
    if restrict and len(text.split()) < 40:
        fallback = VisibleTextParser(restrict_to_main=False)
        fallback.feed(raw_html)
        text = fallback.text()
    return text, {"pages": None, "low_text_pages": 0}


def extract_html_sections(path: Path) -> list[tuple[list[str], str]]:
    raw_html = path.read_text(encoding="utf-8", errors="ignore")
    restrict = _html_has_main_container(raw_html)
    parser = VisibleTextParser(restrict_to_main=restrict)
    parser.feed(raw_html)
    sections = parser.sections()
    if restrict and sum(len(body.split()) for _, body in sections) < 40:
        fallback = VisibleTextParser(restrict_to_main=False)
        fallback.feed(raw_html)
        sections = fallback.sections()
    return sections


_ASCII_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PUA_CHAR_MAP = str.maketrans(
    {
        "\uf0b0": "°",
        "\uf0e5": "↓",
        "\uf020": " ",
        "\uf0b7": "• ",
        "\uf0a7": "• ",
        "\uf0d8": "• ",
        "\uf076": "• ",
        "\uf0fc": "• ",
        "\uf0fe": "• ",
        "\uf0fd": "• ",
        "\uf0a8": "• ",
        "\uf071": "• ",
        "\uf06e": "• ",
        "\uf0a0": "• ",
    }
)
_REMAINING_PUA_RE = re.compile(r"[\uf000-\uf8ff]")
_INLINE_HYPHEN_FRAGMENT_RE = re.compile(
    r"\b([a-z]{3,})-[ \t]+("
    r"ization|isation|izing|ising|ized|ised|izer|iser|ation|ition|ution|"
    r"ments?|ness|able|ible|tions?|sions?|ical|ally|eous|ious|ences?|ances?|"
    r"logy|phorus|sium|ogen|phur|lizers?|lity|tility|cides?|tance|tives?|"
    r"tory|tures?|ities|ings|fication|fying|fied|bility|metry|nomy|pathy|"
    r"phyt\w*|rhiz\w*|spor\w*|root\w*|leaf|seed\w*|soil\w*|crop\w*|water|"
    r"rus|gen|ide|ate|ite|ose|ase|oid|ium|ent|ant|ive|ous|ary|ory"
    r")\b"
)
_SUSPENDED_HYPHEN_FOLLOWERS = frozenset(
    {
        "and", "or", "to", "nor", "vs", "versus", "but",
        "is", "are", "was", "were", "be", "the", "a", "an",
        "of", "in", "on", "at", "by", "for", "from", "with", "into", "as",
    }
)
_HYPHEN_SPACE_COMPOUND_RE = re.compile(r"\b([A-Za-z]{2,})-[ \t]+([a-z]{2,})\b")
_DROP_CAP_TAB_RE = re.compile(r"(?<![A-Za-z])([A-Z])(?:\n[ \t]*\t+|\t+)([a-z]{2,})")
_DROP_CAP_NEWLINE_RE = re.compile(r"(?m)^([A-Z])\n([a-z]{2,})")
_DROP_CAP_KNOWN_SPACE_RE = re.compile(
    r"(?m)(^|[.!?]\s+)([A-Z]) ("
    r"lubroot|ulphur|hosphorus|otassium|itrogen|alinity|odicity|olonetzic|"
    r"usarium|clerotinia|lackleg|lea|ertilizer|utrient|anola|heat|arley|"
    r"oybean|entil|oil|eed|rop|ield|lant|ater|anitoba|lberta"
    r")\b"
)
_STANDALONE_NUTRIENT_FOLLOWERS = {
    "is", "in", "of", "to", "on", "at", "or", "by", "as", "an", "for", "and",
    "are", "was", "can", "may", "not", "has", "had", "the", "from", "with",
    "that", "this", "will", "does", "into", "over", "also", "more", "less",
    "most", "some", "such", "when", "then", "than", "only", "very", "well",
    "high", "low", "soil", "crop", "rate", "test", "used", "need", "loss",
    "flux", "form", "type", "pool", "uptake", "levels", "rates", "tests",
    "needs", "losses", "forms", "types", "deficiency", "fertilizer",
    "fertilizers", "application", "availability", "management", "requirements",
    "recommendations", "concentration", "concentrations", "content", "status",
    "supply", "balance", "budget", "cycle", "fixation", "leaching",
    "mineralization", "nitrification", "volatilization", "denitrification",
    "immobilization", "placement", "timing", "source", "sources", "response",
    "index", "values", "value", "level", "credit", "credits", "toxicity",
}
_KNOWN_DROP_CAP_JOINS = {
    ("S", "oil"), ("S", "ulphur"), ("S", "alinity"), ("S", "odicity"),
    ("S", "olonetzic"), ("S", "clerotinia"), ("S", "eed"), ("S", "oybean"),
    ("C", "lubroot"), ("C", "rop"), ("C", "anola"), ("P", "hosphorus"),
    ("P", "otassium"), ("P", "lant"), ("N", "itrogen"), ("N", "utrient"),
    ("F", "usarium"), ("F", "lea"), ("F", "ield"), ("F", "ertilizer"),
    ("B", "lackleg"), ("B", "arley"), ("W", "heat"), ("W", "ater"),
    ("M", "anitoba"), ("A", "lberta"), ("I", "n"), ("T", "he"),
}
_BOILERPLATE_LINE_PATTERNS = (
    re.compile(r"^ISO\s+19131\b", re.IGNORECASE),
    re.compile(r"^Data\s+Product\s+Specifications?\s*(?:\(ISO\s*19131\))?$", re.IGNORECASE),
    re.compile(r"^Unclassified\s*/\s*Non\s+classifi[eé]$", re.IGNORECASE),
    re.compile(r"^Page\s+\d+\s+of\s+\d+$", re.IGNORECASE),
    re.compile(r"^\d+\s+of\s+\d+$", re.IGNORECASE),
    re.compile(r"^Agri-Facts$", re.IGNORECASE),
    re.compile(r"^Practical Information for Alberta'?s Agriculture Industry$", re.IGNORECASE),
    re.compile(r"^©?\s*20\d{2}\s+Government of Alberta\b", re.IGNORECASE),
    re.compile(r"^Classification:\s*Public$", re.IGNORECASE),
    re.compile(r"^Contact the Ag-Info Centre,\s*toll-free in Alberta\b", re.IGNORECASE),
    re.compile(r"^Agriculture and Agri-Food Canada$", re.IGNORECASE),
    re.compile(r"^(?:[•\-\*]|\uf0b7)?\s*Email\s+us\s+at\s+\S+@\S+", re.IGNORECASE),
    re.compile(r"^(?:[•\-\*]|\uf0b7)?\s*Follow\s+us\s+on\s+(?:Twitter|X|Facebook|YouTube|Instagram)\b", re.IGNORECASE),
    re.compile(r"^(?:[•\-\*]|\uf0b7)?\s*Go\s+to\s+(?:www\.)?manitoba\.ca/agriculture\b", re.IGNORECASE),
    re.compile(r"^(?:[•\-\*]|\uf0b7)?\s*(?:Online|Email|Phone)\s+(?:www\.manitoba\.ca/agriculture|crops@gov\.mb\.ca|1-844-769-6224)\b", re.IGNORECASE),
    re.compile(r"^\d{1,3}$"),
)
_CONTACT_HEADER_RE = re.compile(r"^Contact\s+us$", re.IGNORECASE)
_CONTACT_FOOTER_SIGNAL_RE = re.compile(
    r"(?:manitoba\.ca/agriculture|crops@gov\.mb\.ca|@MBGovAg|Follow\s+us\s+on\s+|"
    r"Email\s+us\s+at\s+|1-844-769-6224|310-FARM|For\s+more\s+information,\s*contact\s+the\s+department)",
    re.IGNORECASE,
)
_LONE_BULLET_LINE_RE = re.compile(r"^[•\-\*\uf0b7\uf0a7\uf0d8\uf076\uf0fc]$")


def _repair_drop_cap_match(match: re.Match[str]) -> str:
    lead, tail = match.group(1), match.group(2)
    if (lead, tail) in _KNOWN_DROP_CAP_JOINS:
        return lead + tail
    if lead in {"A", "I"}:
        return match.group(0)
    if tail.lower() in _STANDALONE_NUTRIENT_FOLLOWERS:
        return match.group(0)
    return lead + tail


def _repair_hyphen_space_compound(match: re.Match[str]) -> str:
    left, right = match.group(1), match.group(2)
    if right.lower() in _SUSPENDED_HYPHEN_FOLLOWERS:
        return match.group(0)
    return f"{left}-{right}"


def clean_text(text: str) -> str:
    text = _ASCII_CTRL_RE.sub(" ", text)
    text = text.replace("\u00ad", "")
    text = text.replace("\ufeff", "")
    text = text.translate(_PUA_CHAR_MAP)
    text = _REMAINING_PUA_RE.sub(" ", text)
    # Rejoin lone bullet markers sitting on their own line before the bullet body.
    text = re.sub(r"(?m)^[ \t]*•[ \t]*\n[ \t]*(?=\S)", "• ", text)
    # Only rejoin line-end hyphenation. Suspended compounds such as
    # "macro- and mesopores" must keep their hyphens and word boundaries.
    text = re.sub(r"([a-z])-[ \t]*\n[ \t]*([a-z])", r"\1\2", text)
    text = _INLINE_HYPHEN_FRAGMENT_RE.sub(r"\1\2", text)
    text = _HYPHEN_SPACE_COMPOUND_RE.sub(_repair_hyphen_space_compound, text)
    text = _DROP_CAP_TAB_RE.sub(_repair_drop_cap_match, text)
    text = _DROP_CAP_NEWLINE_RE.sub(_repair_drop_cap_match, text)
    text = _DROP_CAP_KNOWN_SPACE_RE.sub(r"\1\2\3", text)
    text = re.sub(r"•[ \t]{2,}", "• ", text)
    # Remove decorative PDF dot-separator runs (e.g. "• • • • •").
    text = re.sub(r"(?:(?<=\s)|^)(?:[»•][ \t]*){3,}(?=\s|$)", " ", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def strip_repeated_headers_footers(pages: list[str]) -> list[str]:
    """Strip known boilerplate and verbatim running headers/footers across pages."""
    edge_counts: Counter[str] = Counter()
    if len(pages) >= 4:
        for page in pages:
            lines = [line.strip() for line in page.splitlines() if line.strip()]
            edges = set(lines[:3] + lines[-3:])
            for line in edges:
                norm = re.sub(r"\s+", " ", line).strip()
                if 4 <= len(norm) <= 95 and not norm.endswith("."):
                    edge_counts[norm] += 1
    repeated_edges = {
        line for line, count in edge_counts.items() if count >= max(3, int(len(pages) * 0.25))
    }

    cleaned_pages: list[str] = []
    for page in pages:
        kept: list[str] = []
        raw_lines = page.splitlines()
        norm_lines = [re.sub(r"\s+", " ", line).strip() for line in raw_lines]
        skip_indices: set[int] = set()
        for idx, stripped in enumerate(norm_lines):
            if not stripped:
                continue
            if any(pat.search(stripped) for pat in _BOILERPLATE_LINE_PATTERNS):
                skip_indices.add(idx)
                # Drop a lone bullet immediately preceding a stripped contact/social line.
                if idx > 0 and _LONE_BULLET_LINE_RE.match(norm_lines[idx - 1]):
                    skip_indices.add(idx - 1)
                continue
            if _CONTACT_HEADER_RE.match(stripped):
                window = " ".join(norm_lines[idx + 1 : idx + 10])
                if _CONTACT_FOOTER_SIGNAL_RE.search(window):
                    skip_indices.add(idx)
                    continue
            if stripped in repeated_edges and (idx < 4 or idx >= len(raw_lines) - 4):
                skip_indices.add(idx)
                continue
        for idx, line in enumerate(raw_lines):
            if idx in skip_indices:
                continue
            if not norm_lines[idx]:
                kept.append("")
                continue
            kept.append(line.rstrip())
        cleaned_pages.append("\n".join(kept).strip())
    return cleaned_pages


def extract_section_heading(text: str, *, fallback: str = "") -> str:
    """Extract a clean human-readable section heading from a page or chunk."""
    for raw_line in text.splitlines()[:12]:
        line = re.sub(r"\s+", " ", raw_line).strip()
        line = re.sub(r"^\d+(?:\.\d+)*\s+", "", line).strip()
        if not (4 <= len(line) <= 85):
            continue
        if line.endswith((".", ",", ";", ":")):
            continue
        if re.match(r"^(?:Table|Figure|Fig\.?|Appendix|Source|Note|Page|Agdex|Revised|Updated)\b", line, re.I):
            continue
        if re.search(r"https?://|www\.|@", line):
            continue
        alpha = sum(ch.isalpha() for ch in line)
        if alpha < 4 or alpha / max(1, len(line)) < 0.65:
            continue
        words = line.split()
        if not (1 <= len(words) <= 11):
            continue
        if words[-1].lower() in {"and", "or", "of", "in", "to", "for", "the", "a", "an", "with", "by", "on", "from", "at", "as"}:
            continue
        if len(words) >= 2 and any(w.lower() in {"cannot", "should", "must", "will", "were", "have", "has", "does"} for w in words):
            continue
        if line[0].isupper() and (line.isupper() or sum(w[0].isupper() for w in words if w and w[0].isalpha()) >= max(1, (len(words) + 1) // 2)):
            return line.title() if line.isupper() and len(line) > 8 else line
    return fallback


_ABBREV_END_RE = re.compile(
    r"(?:\b(?:Fig|Figs|No|Nos|Dr|Mr|Mrs|Ms|St|vs|approx|Dept|Gov|Inc|Ltd|pp|p|vol|ed|"
    r"Jan|Feb|Mar|Apr|Aug|Sep|Sept|Oct|Nov|Dec|Can|Agric|Sci|Univ|Prov|Ave|Rd)|"
    r"\b(?:e\.g|i\.e|et al))\.$",
    re.IGNORECASE,
)
_SENTENCE_END_PUNCT_RE = re.compile(r'[.!?][)"\'”’]?$')
_CLEAN_CHUNK_END_RE = re.compile(r'[.!?:)\]"”’]$')
_NON_HEADING_END_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
        "if", "in", "into", "is", "may", "might", "must", "nor", "not", "of",
        "on", "or", "shall", "should", "so", "than", "that", "the", "their",
        "these", "this", "those", "to", "was", "were", "which", "who", "will",
        "with", "would",
    }
)
_CLAUSE_VERBS = frozenset(
    {
        "is", "are", "was", "were", "has", "have", "had", "can", "could",
        "may", "might", "will", "would", "should", "must", "cannot", "does", "did",
    }
)


def _split_sentences(paragraph: str) -> list[str]:
    if "\n" in paragraph:
        units: list[str] = []
        for raw_line in paragraph.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if len(line.split()) > 45:
                units.extend(_split_sentences(line))
            else:
                units.append(line)
        return units or [paragraph]

    # Split on sentence-ending punctuation or inline bullet markers while
    # avoiding false breaks after common abbreviations (Fig., Dr., e.g.).
    raw_parts = re.split(
        r'(?:(?<=[.!?])|(?<=[.!?][)"\'”’]))\s+(?=[A-Z0-9(\[•"\'“‘])|\s+(?=•\s)',
        paragraph,
    )
    merged: list[str] = []
    for part in raw_parts:
        s = part.strip()
        if not s:
            continue
        if merged and _ABBREV_END_RE.search(merged[-1]):
            merged[-1] = f"{merged[-1]} {s}"
        else:
            merged.append(s)
    return merged if len(merged) > 1 else [paragraph]


def _is_reflow_heading(line: str, *, prev_line: str | None, next_line: str | None) -> bool:
    if not (4 <= len(line) <= 80):
        return False
    if line.endswith((".", ",", ";", "-", "–", "—")):
        return False
    if re.match(r"^(?:[-•*]|\d+[.)])\s+", line):
        return False
    words = line.split()
    if not (1 <= len(words) <= 9):
        return False
    numbered_heading = bool(re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z]", line))
    if not (line[0].isupper() or numbered_heading):
        return False
    if words[-1].lower().rstrip(":") in _NON_HEADING_END_WORDS:
        return False
    # If the previous line in the current paragraph did not end a sentence,
    # this line is almost certainly a continuation of the wrapped sentence.
    if prev_line and not _CLEAN_CHUNK_END_RE.search(prev_line):
        return False
    # If the next non-empty line starts lowercase or with a parenthetical
    # continuation, this line is the start of a wrapped sentence, not a heading.
    if next_line and not re.match(r"^(?:[-•*]|\d+[.)]|\[page \d+\])", next_line, re.IGNORECASE):
        if next_line[0].islower() or next_line[0] == "(":
            return False
    if len(words) >= 3 and not line.isupper() and not numbered_heading:
        lowered = [w.lower().strip(".,:;()\"'") for w in words]
        if any(w in _CLAUSE_VERBS for w in lowered):
            return False
        cap_count = sum(1 for w in words if w and w[0].isupper())
        if len(words) > 5 and cap_count < max(2, (len(words) + 1) // 2):
            return False
    return True


def _reflow_pdf_paragraphs(text: str) -> str:
    """Collapse hard line wraps inside prose paragraphs while keeping paragraph/heading breaks."""
    raw_lines = [line.strip() for line in text.splitlines()]
    blocks: list[list[str]] = []
    buf: list[str] = []

    def _flush() -> None:
        if buf:
            blocks.append(list(buf))
            buf.clear()

    def _next_nonempty(start_idx: int) -> str | None:
        for j in range(start_idx + 1, len(raw_lines)):
            if raw_lines[j]:
                return raw_lines[j]
        return None

    for idx, s in enumerate(raw_lines):
        if not s:
            _flush()
            continue
        if re.match(r"^\[page \d+\]$", s, re.IGNORECASE):
            _flush()
            blocks.append([s])
            continue
        is_bullet = bool(re.match(r"^(?:[-•*]|\d+[.)])\s+", s))
        prev_line = buf[-1] if buf else None
        next_line = _next_nonempty(idx)
        is_heading = not is_bullet and _is_reflow_heading(s, prev_line=prev_line, next_line=next_line)
        if is_heading and buf:
            _flush()
            blocks.append([s])
            continue
        if is_bullet and buf:
            _flush()
        buf.append(s)
        if is_heading:
            _flush()
    _flush()
    joined_blocks = [
        _HYPHEN_SPACE_COMPOUND_RE.sub(_repair_hyphen_space_compound, " ".join(block))
        for block in blocks
        if block
    ]
    return "\n\n".join(joined_blocks)


def apply_source_ingest_policy(text: str, source: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    policy = source.get("ingest_policy") or {}
    include_ranges = policy.get("include_page_ranges") or []
    exclude_ranges = policy.get("exclude_page_ranges") or []
    excluded_pages: list[int] = []
    included_pages: list[int] = []
    kept_blocks: list[str] = []
    blocks = re.split(r"(?=\n*\[page \d+\]\n)", text)
    for block in blocks:
        if not block.strip():
            continue
        match = re.match(r"\n*\[page (\d+)\]", block)
        page = int(match.group(1)) if match else None
        outside_allowlist = bool(
            page is not None
            and include_ranges
            and not any(int(start) <= page <= int(end) for start, end in include_ranges)
        )
        explicitly_excluded = bool(
            page is not None
            and any(int(start) <= page <= int(end) for start, end in exclude_ranges)
        )
        excluded = outside_allowlist or explicitly_excluded
        if excluded:
            excluded_pages.append(page)
        else:
            if page is not None:
                included_pages.append(page)
            kept_blocks.append(block)
    filtered = "".join(kept_blocks).strip()
    patterns = [re.compile(str(pattern)) for pattern in policy.get("exclude_line_patterns") or []]
    excluded_lines = 0
    if patterns:
        kept_lines: list[str] = []
        for line in filtered.splitlines():
            if any(pattern.search(line) for pattern in patterns):
                excluded_lines += 1
            else:
                kept_lines.append(line)
        filtered = "\n".join(kept_lines).strip()
    return filtered, {
        "included_pages": included_pages,
        "include_page_ranges": include_ranges,
        "excluded_pages": excluded_pages,
        "excluded_page_ranges": exclude_ranges,
        "excluded_line_patterns": [pattern.pattern for pattern in patterns],
        "excluded_lines": excluded_lines,
    }


def chunk_risk(source: dict[str, Any], chunk: str) -> tuple[list[str], str]:
    lowered = chunk.lower()
    tags: list[str] = []
    currency = source.get("currency") or {}
    regulatory = source.get("regulatory") or {}
    pesticide_language = bool(
        re.search(
            r"\b(herbicide|fungicide|insecticide|pesticide|product label|registered product|tank mix|rainfast|preharvest interval)\b",
            lowered,
        )
    )
    pesticide_action_specific = bool(
        pesticide_language
        and re.search(
            r"\b(product label|registered product|registration|tank mix|rainfast|preharvest interval|"
            r"restricted-entry interval|rate|rates|lb/ac|kg/ha|days? before harvest|application timing)\b",
            lowered,
        )
    )
    nutrient_rate_language = bool(
        re.search(r"\b(fertilizer|nitrogen|phosph(?:ate|orus)|potash|sulph(?:ate|ur))\b", lowered)
        and re.search(r"\b(lb/ac|kg/ha|rate|rates|recommendation|guideline)\b", lowered)
    )
    numeric_pest_threshold_language = bool(
        re.search(r"\b(?:economic|action|treatment) thresholds?\b", lowered)
        and re.search(
            r"\b(?:\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?|percent|per (?:plant|seedling|sweep|metre|meter))\b",
            lowered,
        )
    )
    regulatory_action_specific = bool(
        regulatory.get("require_live_authority")
        and re.search(
            r"\b(setbacks?|permits?|legal requirements?|regulations?|restricted[- ]entry|"
            r"preharvest|application (?:rate|timing)|days? before harvest)\b",
            lowered,
        )
    )
    if str(currency.get("status") or "").startswith("historical_"):
        tags.append("historical_source_requires_current_validation")
    if currency.get("volatile"):
        tags.append("volatile_source_requires_currency_check")
    if regulatory.get("require_live_authority"):
        tags.append("source_contains_live_authority_content")
    if regulatory_action_specific:
        tags.append("live_authority_required")
    if nutrient_rate_language:
        tags.append("numeric_fertility_guidance_requires_local_calibration")
    if pesticide_language:
        tags.append("pesticide_context_requires_current_pmra_check")
        if pesticide_action_specific:
            tags.append("pesticide_guidance_requires_current_pmra_label")
        if pesticide_action_specific:
            tags.append("live_authority_required")
    if numeric_pest_threshold_language:
        tags.append("numeric_pest_threshold_requires_current_local_authority")
        tags.append("live_authority_required")
    if "live_authority_required" in tags or "pesticide_guidance_requires_current_pmra_label" in tags:
        policy = "requires_live_authority"
    elif (
        "historical_source_requires_current_validation" in tags
        or "numeric_fertility_guidance_requires_local_calibration" in tags
        or "volatile_source_requires_currency_check" in tags
    ):
        policy = "context_only"
    else:
        policy = "standard"
    default_policy = str(source.get("default_retrieval_policy") or "")
    if default_policy == "context_only" and policy == "standard":
        policy = "context_only"
    return sorted(set(tags)), policy


def _is_short_heading_unit(unit: str) -> bool:
    s = unit.strip()
    if not (3 <= len(s) <= 85):
        return False
    if _CLEAN_CHUNK_END_RE.search(s) or s.endswith((",", ";")):
        return False
    if re.match(r"^(?:[-•*]|\d+[.)]\s|\[page \d+\])", s, re.IGNORECASE):
        return False
    words = s.split()
    if not (1 <= len(words) <= 10):
        return False
    if words[-1].lower() in _NON_HEADING_END_WORDS:
        return False
    return bool(s[0].isupper() or re.match(r"^\d+(?:\.\d+)*\.?\s+[A-Z]", s))


def _split_oversized_unit(unit: str, *, max_words: int, hard_max_words: int, overlap_words: int, min_words: int) -> list[str]:
    """Break a single oversized unpunctuated block on clause/line boundaries before word fallback."""
    for sep_re in (r"\n+", r"(?<=;)\s+", r"\s+(?=•\s)"):
        parts = [p.strip() for p in re.split(sep_re, unit) if p.strip()]
        if len(parts) > 1 and max(len(p.split()) for p in parts) <= hard_max_words:
            return parts
    words = unit.split()
    step = max(1, max_words - overlap_words)
    pieces: list[str] = []
    for i in range(0, len(words), step):
        piece = words[i : i + max_words]
        if len(piece) >= min_words or not pieces:
            pieces.append(" ".join(piece).strip())
        elif pieces:
            pieces[-1] = f"{pieces[-1]} {' '.join(piece)}".strip()
    return pieces


def _overlap_sentences(units: list[str], overlap_words: int) -> list[str]:
    if overlap_words <= 0 or not units:
        return []
    kept: list[str] = []
    word_count = 0
    for unit in reversed(units):
        words = unit.split()
        if kept and word_count + len(words) > overlap_words + 20:
            break
        kept.append(unit)
        word_count += len(words)
        if word_count >= overlap_words:
            break
    kept.reverse()
    # Avoid starting overlap with a lowercase continuation fragment when a
    # later complete sentence is already in the overlap buffer.
    while len(kept) > 1 and kept[0] and kept[0][0].islower():
        word_count -= len(kept[0].split())
        kept.pop(0)
    # Never slice a single long sentence in half for overlap; if even one unit
    # is way larger than the overlap budget, start the next chunk cleanly.
    if word_count > overlap_words + 35:
        return []
    return kept


def chunk_text(text: str, max_words: int, overlap_words: int, *, min_words: int = 50) -> list[str]:
    if type(min_words) is not int or not 20 <= min_words <= max_words:
        raise ValueError("min_chunk_words must be an integer between 20 and max_words")
    if not 0 <= overlap_words < max_words:
        raise ValueError("overlap_words must be nonnegative and smaller than max_words")
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    soft_min_words = max(min_words, int(max_words * 0.65))
    hard_max_words = max_words + min(30, max(10, max_words // 8))

    chunks: list[str] = []
    current: list[str] = []
    current_words = 0
    overlap_prefix_len = 0
    same_page_chunk_count = 0

    def _emit_current(*, carry_overlap: bool) -> None:
        nonlocal current, current_words, overlap_prefix_len, same_page_chunk_count
        if not current:
            return
        # If the final units are dangling short headings after complete sentences,
        # carry them to the next chunk instead of stranding them at chunk end.
        carried_headings: list[str] = []
        if carry_overlap:
            while len(current) > 1 and _is_short_heading_unit(current[-1]):
                candidate_body = current[:-1]
                if sum(len(u.split()) for u in candidate_body) >= min_words and _CLEAN_CHUNK_END_RE.search(candidate_body[-1]):
                    carried_headings.insert(0, current.pop())
                else:
                    break
        body = " ".join(current).strip()
        body_words = len(body.split())
        if body_words >= min_words:
            chunks.append(body)
            same_page_chunk_count += 1
        elif same_page_chunk_count > 0 and chunks:
            new_units = current[overlap_prefix_len:]
            new_text = " ".join(new_units).strip()
            if new_text and len(chunks[-1].split()) + len(new_text.split()) <= hard_max_words + 25:
                chunks[-1] = f"{chunks[-1]} {new_text}".strip()
        if carry_overlap:
            overlap = _overlap_sentences(current, overlap_words)
            overlap_prefix_len = len(overlap)
            current = [*overlap, *carried_headings]
            current_words = sum(len(u.split()) for u in current)
        else:
            current = []
            current_words = 0
            overlap_prefix_len = 0

    for paragraph in paragraphs:
        # PDF page markers are hard provenance boundaries. Carrying overlap
        # across them can attach a threshold or organism from the previous page
        # to the next page's crop heading.
        if re.match(r"^\[page \d+\]", paragraph, re.IGNORECASE):
            if current:
                _emit_current(carry_overlap=False)
            same_page_chunk_count = 0

        if _is_short_heading_unit(paragraph) and current and current_words >= soft_min_words and _CLEAN_CHUNK_END_RE.search(current[-1]):
            _emit_current(carry_overlap=True)

        units = _split_sentences(paragraph)
        for unit in units:
            u_words = len(unit.split())
            if u_words > hard_max_words:
                sub_units = _split_oversized_unit(
                    unit,
                    max_words=max_words,
                    hard_max_words=hard_max_words,
                    overlap_words=overlap_words,
                    min_words=min_words,
                )
                for sub in sub_units:
                    sub_words = len(sub.split())
                    if current and current_words + sub_words > max_words:
                        _emit_current(carry_overlap=True)
                    current.append(sub)
                    current_words += sub_words
                continue
            if current and current_words + u_words > max_words:
                if current_words >= soft_min_words:
                    _emit_current(carry_overlap=True)
                elif current_words + u_words <= hard_max_words:
                    current.append(unit)
                    current_words += u_words
                    continue
                else:
                    _emit_current(carry_overlap=True)
            current.append(unit)
            current_words += u_words
    if current:
        _emit_current(carry_overlap=False)
    return [chunk for chunk in chunks if len(chunk.split()) >= min_words]


def chunk_text_with_spans(
    text: str,
    *,
    max_words: int = 240,
    overlap_words: int = 35,
    min_words: int = 50,
) -> list[tuple[int, int, str]]:
    """Sentence/paragraph-aware chunking returning (char_start, char_end, chunk_text)."""
    cleaned = text.strip()
    if not cleaned:
        return []
    chunks = chunk_text(cleaned, max_words=max_words, overlap_words=overlap_words, min_words=min_words)
    if not chunks and len(cleaned.split()) >= 20:
        chunks = [cleaned]
    spans: list[tuple[int, int, str]] = []
    cursor = 0
    total_len = len(cleaned)
    for chunk in chunks:
        pos = -1
        for anchor_len in (48, 32, 20):
            anchor = chunk[:anchor_len].strip()
            if not anchor:
                continue
            pos = cleaned.find(anchor, max(0, cursor - 350))
            if pos >= 0:
                break
        if pos < 0:
            # Anchor may span a paragraph newline collapsed to a space; match via first 5 tokens.
            first_tokens = chunk.split()[:5]
            if first_tokens:
                pattern = r"\s+".join(re.escape(tok) for tok in first_tokens)
                match = re.search(pattern, cleaned[max(0, cursor - 350) :])
                if match:
                    pos = max(0, cursor - 350) + match.start()
        if pos < 0:
            pos = cursor if cursor < total_len else 0
        end = min(total_len, pos + max(1, len(chunk)))
        if end <= pos:
            pos = 0
            end = max(1, total_len)
        spans.append((pos, end, chunk))
        cursor = max(cursor, pos + max(1, len(chunk) // 2))
    return spans


def make_rows(
    source: dict[str, Any],
    text: str,
    extraction: dict[str, Any],
    max_words: int,
    overlap_words: int,
    *,
    raw_source_lineage: dict[str, Any] | None = None,
    manifest_sha256: str | None = None,
    ingested_at: str | None = None,
) -> list[dict[str, Any]]:
    filtered_text, filter_report = apply_source_ingest_policy(text, source)
    extraction = {**extraction, **filter_report}
    cleaned_text = clean_text(filtered_text)
    min_words = (source.get("ingest_policy") or {}).get("min_chunk_words", 50)
    chunks = chunk_text(cleaned_text, max_words=max_words, overlap_words=overlap_words, min_words=min_words)
    extraction = {**extraction, "min_chunk_words": min_words}
    rows: list[dict[str, Any]] = []
    source_url = source.get("url", "")
    runtime_source_type = str(source.get("runtime_source_type") or "applied_guidance")
    runtime_document_type = str(source.get("runtime_document_type") or "extension_document")
    license_record = source.get("license") if isinstance(source.get("license"), dict) else {}
    license_status = license_record.get("status") or source.get("license_status", "unknown")
    license_snapshot = _row_license_snapshot(source) if license_record else {
        "status": license_status,
        "identifier": license_status,
        "evidence_url": None,
        "reviewed_on": None,
        "attribution": source.get("publisher", ""),
        "permits_modification": None,
        "permits_commercial": None,
        "permits_redistribution": None,
    }
    raw_source_lineage = raw_source_lineage or {}
    extracted_text_sha256 = sha256_text(cleaned_text)
    ingested_at = ingested_at or utc_now()
    jurisdiction = source.get("jurisdiction") or source.get("region", [])
    language = source.get("language") or ["unspecified"]
    for index, chunk in enumerate(chunks, start=1):
        chunk_sha256 = sha256_text(chunk)
        risk_tags, retrieval_policy = chunk_risk(source, chunk)
        chunk_crops = list(extract_crop_entities(chunk))
        chunk_topics = list(extract_topic_entities(chunk))
        title_facets = [*chunk_crops[:3], *(topic.replace("_", " ") for topic in chunk_topics[:3])]
        title_suffix = f" :: {'; '.join(title_facets)}" if title_facets else ""
        rows.append(
            {
                "doc_id": f"{source['id']}_{index:04d}",
                "title": f"{source['title']}{title_suffix} :: chunk {index}",
                "text": chunk,
                "source": source_url,
                "source_id": source["id"],
                "download_url": source.get("download_url", source_url),
                "publisher": source.get("publisher", ""),
                "license": license_status,
                "license_snapshot": license_snapshot,
                "sft_status": source.get("sft_status", "unknown"),
                "source_type": runtime_source_type,
                "document_type": runtime_document_type,
                "format": source.get("format", "unknown"),
                "region": source.get("region", jurisdiction),
                "jurisdiction": jurisdiction,
                "language": language,
                "currency": source.get("currency") or {"status": "unspecified"},
                "regulatory": source.get("regulatory") or {
                    "regulated_advice": False,
                    "require_live_authority": False,
                },
                "content_risk_tags": risk_tags,
                "retrieval_policy": retrieval_policy,
                "crops": source.get("crops", []),
                "chunk_crops": chunk_crops,
                "chunk_topics": chunk_topics,
                "buckets": source.get("buckets", []),
                "tags": sorted(
                    set(source.get("buckets", []) + chunk_crops + chunk_topics + list(jurisdiction))
                ),
                "chunk_index": index,
                "extraction": extraction,
                "lineage": {
                    "source_id": source["id"],
                    "canonical_url": source_url,
                    "download_url": source.get("download_url", source_url),
                    "fetched_at": raw_source_lineage.get("fetched_at"),
                    "raw_sha256": raw_source_lineage.get("raw_sha256"),
                    "expected_raw_sha256": source_expected_raw_sha256(source),
                    "raw_bytes": raw_source_lineage.get("raw_bytes"),
                    "extracted_text_sha256": extracted_text_sha256,
                    "chunk_sha256": chunk_sha256,
                    "manifest_sha256": manifest_sha256,
                    "ingested_at": ingested_at,
                    "license_snapshot": license_snapshot,
                    "language": language,
                    "jurisdiction": jurisdiction,
                    "currency": source.get("currency") or {"status": "unspecified"},
                    "content_risk_tags": risk_tags,
                    "retrieval_policy": retrieval_policy,
                    "extractor": {
                        "name": "scripts/ingest_document_sources.py",
                        "schema_version": EXTRACTOR_SCHEMA_VERSION,
                        "format": source.get("format", "unknown"),
                        "max_words": max_words,
                        "overlap_words": overlap_words,
                    },
                },
            }
        )
    companion_rows = make_semantic_companion_rows(
        source,
        rows,
        raw_source_lineage=raw_source_lineage,
        manifest_sha256=manifest_sha256,
        ingested_at=ingested_at,
    )
    if (source.get("ingest_policy") or {}).get("emit_source_chunks", True) is False:
        for index, row in enumerate(companion_rows, start=1):
            row["chunk_index"] = index
        return companion_rows
    rows.extend(companion_rows)
    return rows


def make_semantic_companion_rows(
    source: dict[str, Any],
    source_rows: list[dict[str, Any]],
    *,
    raw_source_lineage: dict[str, Any],
    manifest_sha256: str | None,
    ingested_at: str,
) -> list[dict[str, Any]]:
    """Emit reviewed semantic records while preserving their exact source lineage."""

    companion_value = str((source.get("ingest_policy") or {}).get("semantic_companion_path") or "").strip()
    if not companion_value:
        return []
    companion_sha256 = semantic_companion_sha256(source)
    companion_path = Path(companion_value)
    if not companion_path.is_absolute():
        companion_path = ROOT / companion_path
    payload = json.loads(companion_path.read_text(encoding="utf-8"))
    if payload.get("source_id") != source.get("id"):
        raise ValueError(f"semantic companion source_id mismatch for {source.get('id')}")
    expected_raw_sha256 = str(payload.get("source_raw_sha256") or "")
    actual_raw_sha256 = str(raw_source_lineage.get("raw_sha256") or "")
    if expected_raw_sha256 and expected_raw_sha256 != actual_raw_sha256:
        raise ValueError(f"semantic companion raw SHA-256 mismatch for {source.get('id')}")
    if not source_rows:
        raise ValueError(f"semantic companion requires at least one extracted source row for {source.get('id')}")

    assert companion_sha256 is not None
    companion_display_path = (
        str(companion_path.relative_to(ROOT))
        if companion_path.is_relative_to(ROOT)
        else str(companion_path)
    )
    base = source_rows[0]
    records = payload.get("records") or []
    if not isinstance(records, list) or not records:
        raise ValueError(f"semantic companion contains no records for {source.get('id')}")
    companion_rows: list[dict[str, Any]] = []
    for index, record in enumerate(records, start=1):
        text = clean_text(str(record.get("text") or ""))
        if len(text.split()) < 40:
            raise ValueError(f"semantic companion record {index} is too short for {source.get('id')}")
        chunk_sha256 = sha256_text(text)
        risk_tags, retrieval_policy = chunk_risk(source, text)
        chunk_crops = list(extract_crop_entities(text))
        chunk_topics = list(extract_topic_entities(text))
        title = str(record.get("title") or f"{source['title']}: reviewed semantic companion {index}").strip()
        source_pages = [int(page) for page in record.get("source_pages") or payload.get("source_pages") or []]
        row = {
            **base,
            "doc_id": f"{source['id']}_semantic_{index:04d}",
            "title": title,
            "text": text,
            "content_risk_tags": risk_tags,
            "retrieval_policy": retrieval_policy,
            "chunk_crops": chunk_crops,
            "chunk_topics": chunk_topics,
            "tags": sorted(
                set(
                    source.get("buckets", [])
                    + chunk_crops
                    + chunk_topics
                    + list(base.get("jurisdiction") or [])
                    + list(record.get("tags") or [])
                )
            ),
            "chunk_index": len(source_rows) + index,
            "semantic_companion": {
                "schema_version": payload.get("schema_version"),
                "reviewed_on": payload.get("reviewed_on"),
                "review_method": payload.get("review_method"),
                "source_pages": source_pages,
                "companion_path": companion_display_path,
                "companion_sha256": companion_sha256,
            },
            "lineage": {
                **base["lineage"],
                "raw_sha256": actual_raw_sha256,
                "chunk_sha256": chunk_sha256,
                "manifest_sha256": manifest_sha256,
                "ingested_at": ingested_at,
                "content_risk_tags": risk_tags,
                "retrieval_policy": retrieval_policy,
                "semantic_companion": {
                    "schema_version": payload.get("schema_version"),
                    "reviewed_on": payload.get("reviewed_on"),
                    "review_method": payload.get("review_method"),
                    "source_pages": source_pages,
                    "path": companion_display_path,
                    "sha256": companion_sha256,
                    "parent_raw_sha256": actual_raw_sha256,
                },
                "extractor": {
                    **base["lineage"]["extractor"],
                    "schema_version": EXTRACTOR_SCHEMA_VERSION,
                    "transform": "reviewed_semantic_companion",
                },
            },
        }
        companion_rows.append(row)
    return companion_rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def combine_shards(shard_dir: Path, output: Path, source_ids: set[str] | None = None) -> int:
    rows: list[dict[str, Any]] = []
    for shard in sorted(shard_dir.glob("*.jsonl")):
        if source_ids is not None and shard.stem not in source_ids:
            continue
        rows.extend(read_jsonl(shard))
    write_jsonl(output, rows)
    return len(rows)


def canonical_json_bytes(value: Any) -> bytes:
    """Return a stable representation for source-shard release artifacts."""

    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def write_canonical_json(path: Path, value: Any) -> None:
    """Atomically write a canonical JSON receipt in the destination directory."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".part",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
        handle.write(canonical_json_bytes(value))
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_canonical_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    """Atomically write one source's rows as deterministic JSONL."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="wb",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".part",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
        for row in rows:
            handle.write(canonical_json_bytes(row))
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def canonical_json_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _row_license_snapshot(source: dict[str, Any]) -> dict[str, Any]:
    """Mirror the row-level licence snapshot for strict shard reuse checks."""

    license_record = source.get("license") if isinstance(source.get("license"), dict) else {}
    if license_record:
        return registry_source_license_snapshot(source)
    license_status = source.get("license_status", "unknown")
    return {
        "status": license_status,
        "identifier": license_status,
        "evidence_url": None,
        "reviewed_on": None,
        "attribution": source.get("publisher", ""),
        "permits_modification": None,
        "permits_commercial": None,
        "permits_redistribution": None,
    }


def source_artifact_stem(source_id: str) -> str:
    """Return a path-safe, stable source ID or fail before writing an artifact."""

    if not _SAFE_SOURCE_ARTIFACT_ID.fullmatch(source_id):
        raise ValueError(
            f"source-shard output requires a path-safe source ID, got {source_id!r}"
        )
    return source_id


def source_artifact_paths(
    source_id: str,
    *,
    shard_dir: Path,
    receipt_dir: Path,
) -> tuple[Path, Path]:
    stem = source_artifact_stem(source_id)
    return shard_dir / f"{stem}.jsonl", receipt_dir / f"{stem}.receipt.json"


def _source_shard_rows_are_valid(
    source: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    manifest_sha256: str,
    max_words: int,
    overlap_words: int,
) -> None:
    """Reject a stale or mixed source shard instead of silently reusing it."""

    if not rows:
        raise RuntimeError(f"source shard for {source['id']} is empty")
    expected_source_id = str(source["id"])
    expected_license = _row_license_snapshot(source)
    expected_raw_sha256 = source_expected_raw_sha256(source)
    document_ids: set[str] = set()
    raw_hashes: set[str] = set()
    extracted_hashes: set[str] = set()
    fetched_times: set[str] = set()
    raw_bytes: set[int] = set()
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise RuntimeError(f"source shard {expected_source_id} row {index} is not an object")
        if str(row.get("source_id") or "") != expected_source_id:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has a mixed source_id"
            )
        doc_id = str(row.get("doc_id") or "")
        if not doc_id or doc_id in document_ids:
            raise RuntimeError(
                f"source shard {expected_source_id} has a missing or duplicate document ID"
            )
        document_ids.add(doc_id)
        text = str(row.get("text") or "")
        if not text.strip():
            raise RuntimeError(f"source shard {expected_source_id} row {index} has no text")
        lineage = row.get("lineage")
        if not isinstance(lineage, dict):
            raise RuntimeError(f"source shard {expected_source_id} row {index} has no lineage")
        if str(lineage.get("source_id") or "") != expected_source_id:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} lineage source_id does not match"
            )
        if str(lineage.get("manifest_sha256") or "") != manifest_sha256:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} does not bind the current manifest"
            )
        if str(lineage.get("chunk_sha256") or "") != sha256_text(text):
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} chunk SHA-256 does not match text"
            )
        if row.get("license_snapshot") != expected_license:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} licence snapshot does not match registry"
            )
        if lineage.get("license_snapshot") != expected_license:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} lineage licence snapshot does not match registry"
            )
        if str(lineage.get("retrieval_policy") or "") != str(
            row.get("retrieval_policy") or ""
        ):
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} retrieval policy lineage does not match"
            )
        extractor = lineage.get("extractor")
        if not isinstance(extractor, dict):
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no extractor lineage"
            )
        if int(extractor.get("schema_version") or 0) != EXTRACTOR_SCHEMA_VERSION:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} extractor schema is stale"
            )
        if int(extractor.get("max_words") or 0) != max_words or int(
            extractor.get("overlap_words") or 0
        ) != overlap_words:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} chunking parameters are stale"
            )
        raw_sha256 = str(lineage.get("raw_sha256") or "")
        extracted_text_sha256 = str(lineage.get("extracted_text_sha256") or "")
        fetched_at = str(lineage.get("fetched_at") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", raw_sha256):
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no valid raw SHA-256"
            )
        if expected_raw_sha256 is not None and raw_sha256 != expected_raw_sha256:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} raw SHA-256 does not match "
                "the current source pin"
            )
        if not re.fullmatch(r"[0-9a-f]{64}", extracted_text_sha256):
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no valid extracted-text SHA-256"
            )
        if not fetched_at:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no raw fetch timestamp"
            )
        try:
            raw_byte_count = int(lineage.get("raw_bytes"))
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no valid raw byte count"
            ) from exc
        if raw_byte_count < 1:
            raise RuntimeError(
                f"source shard {expected_source_id} row {index} has no valid raw byte count"
            )
        raw_hashes.add(raw_sha256)
        extracted_hashes.add(extracted_text_sha256)
        fetched_times.add(fetched_at)
        raw_bytes.add(raw_byte_count)
    if len(raw_hashes) != 1 or len(extracted_hashes) != 1 or len(fetched_times) != 1 or len(raw_bytes) != 1:
        raise RuntimeError(
            f"source shard {expected_source_id} contains inconsistent source-level lineage"
        )


def source_shard_receipt(
    source: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    shard_path: Path,
    manifest_sha256: str,
    use_case: str,
    max_words: int,
    overlap_words: int,
) -> dict[str, Any]:
    """Build a deterministic provenance receipt for one complete source shard."""

    _source_shard_rows_are_valid(
        source,
        rows,
        manifest_sha256=manifest_sha256,
        max_words=max_words,
        overlap_words=overlap_words,
    )
    first_lineage = rows[0]["lineage"]
    retrieval_policy_counts = Counter(str(row["retrieval_policy"]) for row in rows)
    risk_tag_counts = Counter(
        str(tag) for row in rows for tag in row.get("content_risk_tags") or []
    )
    doc_ids = sorted(str(row["doc_id"]) for row in rows)
    source_use_policy = source.get("use_policy") or {}
    return {
        "schema_version": SOURCE_SHARD_RECEIPT_SCHEMA_VERSION,
        "source": {
            "id": str(source["id"]),
            "title": str(source.get("title") or ""),
            "publisher": str(source.get("publisher") or ""),
            "canonical_url": str(source.get("url") or ""),
            "download_url": str(source.get("download_url") or source.get("url") or ""),
            "source_record_sha256": canonical_json_sha256(source),
            "license_snapshot": _row_license_snapshot(source),
            "use_policy": {
                "download": source_use_policy.get("download") is True,
                "selected_use_case": use_case,
                "selected_use_case_allowed": source_use_policy.get(use_case) is True,
            },
        },
        "training_authorization": {
            "registry_training_allowed": source_use_policy.get("training") is True,
            "artifact_is_training_dataset": False,
            "boundary": (
                "This source-shard extraction is not a training dataset or training approval; "
                "a downstream training workflow must enforce its own authorization."
            ),
        },
        "ingestion": {
            "manifest_sha256": manifest_sha256,
            "use_case": use_case,
            "extractor": {
                "name": "scripts/ingest_document_sources.py",
                "schema_version": EXTRACTOR_SCHEMA_VERSION,
                "max_words": max_words,
                "overlap_words": overlap_words,
            },
        },
        "raw_lineage": {
            "fetched_at": first_lineage["fetched_at"],
            "raw_sha256": first_lineage["raw_sha256"],
            "expected_raw_sha256": source_expected_raw_sha256(source),
            "raw_bytes": first_lineage["raw_bytes"],
            "extracted_text_sha256": first_lineage["extracted_text_sha256"],
        },
        "shard": {
            "path": shard_path.name,
            "sha256": sha256_path(shard_path),
            "bytes": shard_path.stat().st_size,
            "rows": len(rows),
            "document_ids_sha256": sha256_text("\n".join(doc_ids)),
            "retrieval_policy_counts": dict(sorted(retrieval_policy_counts.items())),
            "content_risk_tag_counts": dict(sorted(risk_tag_counts.items())),
        },
    }


def source_shard_summary_row(
    source: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    receipt: dict[str, Any],
    receipt_path: Path,
) -> dict[str, Any]:
    """Make a stable summary row that does not vary between reuse and extraction."""

    return {
        "id": str(source["id"]),
        "title": str(source.get("title") or ""),
        "chunks": len(rows),
        "raw_sha256": receipt["raw_lineage"]["raw_sha256"],
        "extracted_text_sha256": receipt["raw_lineage"]["extracted_text_sha256"],
        "shard": {
            **receipt["shard"],
            "receipt_path": receipt_path.name,
            "receipt_sha256": sha256_path(receipt_path),
        },
    }


def validate_source_shard_mode(
    *,
    parser: argparse.ArgumentParser,
    manifest: dict[str, Any],
    sources: list[dict[str, Any]],
    requested_source_ids: set[str],
    eligible_source_ids: set[str],
    receipt_dir: Path,
    shard_dir: Path,
    summary_path: Path,
) -> None:
    """Fail before downloads when the governed source-shard contract is incomplete."""

    if manifest.get("schema_version") != CANADA_SOURCE_SCHEMA_VERSION:
        parser.error(
            "--output-mode source-shards requires a valid canada_agronomy_sources.json "
            "registry so download and use-policy gates are explicit"
        )
    unavailable_requested = sorted(requested_source_ids - eligible_source_ids)
    if unavailable_requested:
        parser.error(
            "source-shards refused requested source IDs that are ineligible or unsupported: "
            + ", ".join(unavailable_requested)
        )
    if not sources:
        parser.error("source-shards requires at least one eligible PDF or HTML source")

    seen_paths: set[Path] = set()
    for source in sources:
        try:
            shard_path, receipt_path = source_artifact_paths(
                str(source["id"]), shard_dir=shard_dir, receipt_dir=receipt_dir
            )
        except ValueError as exc:
            parser.error(str(exc))
        for path in (shard_path.resolve(), receipt_path.resolve()):
            if path in seen_paths:
                parser.error(f"source-shards has colliding output paths: {path}")
            seen_paths.add(path)
    index_path = receipt_dir / "source_shards_manifest.json"
    if summary_path.resolve() in seen_paths or summary_path.resolve() == index_path.resolve():
        parser.error("source-shards summary path collides with a source artifact or index")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download and chunk extension HTML/PDF sources into a derived RAG corpus."
    )
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help=(
            "Legacy combined JSONL path. Defaults to the historical corpus path when "
            "--output-mode=combined; forbidden for source-shards."
        ),
    )
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help=(
            "Ingest summary path. Defaults to the historical summary in combined mode, "
            "or to <receipt-dir>/ingest_summary.json in source-shards mode."
        ),
    )
    parser.add_argument("--shard-dir", type=Path, default=DEFAULT_SHARD_DIR)
    parser.add_argument(
        "--receipt-dir",
        type=Path,
        default=None,
        help=(
            "Directory for source-shard receipts. Only valid with --output-mode source-shards; "
            "defaults to <shard-dir>/receipts."
        ),
    )
    parser.add_argument(
        "--output-mode",
        choices=["combined", "source-shards"],
        default="combined",
        help=(
            "combined preserves the legacy monolithic corpus. source-shards emits only "
            "per-source canonical JSONL and hash-bound receipts."
        ),
    )
    parser.add_argument("--source-id", action="append", default=[])
    parser.add_argument("--bucket", action="append", default=[])
    parser.add_argument("--priority", action="append", default=[])
    parser.add_argument(
        "--use-case",
        choices=["local_rag", "distributable_bundle", "training"],
        default="local_rag",
        help="Enforce the source registry use policy before downloading or emitting chunks.",
    )
    parser.add_argument("--max-sources", type=int, default=0)
    parser.add_argument("--max-words", type=int, default=220)
    parser.add_argument("--overlap-words", type=int, default=35)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--download-timeout", type=int, default=180)
    parser.add_argument("--fail-on-source-error", action="store_true")
    parser.add_argument("--no-combine", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source_shard_mode = args.output_mode == "source-shards"
    if source_shard_mode:
        if args.output is not None:
            parser.error("--output is incompatible with --output-mode source-shards")
        if args.no_combine:
            parser.error("--no-combine is redundant and incompatible with --output-mode source-shards")
        receipt_dir = args.receipt_dir or args.shard_dir / "receipts"
        summary_path = args.summary or receipt_dir / "ingest_summary.json"
        output_path = None
    else:
        if args.receipt_dir is not None:
            parser.error("--receipt-dir requires --output-mode source-shards")
        receipt_dir = None
        summary_path = args.summary or DEFAULT_SUMMARY
        output_path = args.output or DEFAULT_OUTPUT

    manifest = load_manifest(args.manifest)
    manifest_hash = sha256_path(args.manifest)
    requested_source_ids = set(args.source_id)
    eligible_sources = selected_sources(
        manifest,
        requested_source_ids,
        set(args.bucket),
        set(args.priority),
        use_case=args.use_case,
    )
    eligible_sources = [
        source for source in eligible_sources if source.get("format") in {"pdf", "html"}
    ]
    eligible_source_ids = {str(source["id"]) for source in eligible_sources}
    if source_shard_mode:
        # A manifest's input order is not a release contract.  Source artifact
        # selection and receipt ordering must not change merely because the
        # registry is reformatted or new sources are appended elsewhere in it.
        eligible_sources.sort(key=lambda source: str(source["id"]))
    sources = list(eligible_sources)
    if args.max_sources:
        sources = sources[: args.max_sources]
    if source_shard_mode:
        assert receipt_dir is not None
        validate_source_shard_mode(
            parser=parser,
            manifest=manifest,
            sources=sources,
            requested_source_ids=requested_source_ids,
            eligible_source_ids=eligible_source_ids,
            receipt_dir=receipt_dir,
            shard_dir=args.shard_dir,
            summary_path=summary_path,
        )

    if args.dry_run:
        selected_ids = [source["id"] for source in sources]
        unavailable_requested = sorted(
            requested_source_ids
            - (eligible_source_ids if source_shard_mode else set(selected_ids))
        )
        dry_run = {
            "manifest": str(args.manifest),
            "manifest_sha256": manifest_hash,
            "use_case": args.use_case,
            "selected": selected_ids,
            "count": len(sources),
            "requested_but_ineligible_or_unsupported": unavailable_requested,
        }
        if source_shard_mode:
            dry_run.update(
                {
                    "output_mode": "source-shards",
                    "combined_corpus_created": False,
                    "shard_paths": [
                        source_artifact_paths(
                            str(source["id"]),
                            shard_dir=args.shard_dir,
                            receipt_dir=receipt_dir,
                        )[0].as_posix()
                        for source in sources
                    ],
                    "receipt_paths": [
                        source_artifact_paths(
                            str(source["id"]),
                            shard_dir=args.shard_dir,
                            receipt_dir=receipt_dir,
                        )[1].as_posix()
                        for source in sources
                    ],
                    "summary_path": summary_path.as_posix(),
                }
            )
        print(json.dumps(dry_run, indent=2, ensure_ascii=False))
        return 0

    all_rows: list[dict[str, Any]] = []
    if source_shard_mode:
        summary: dict[str, Any] = {
            "schema_version": SOURCE_SHARD_SUMMARY_SCHEMA_VERSION,
            "output_mode": "source-shards",
            "combined_corpus_created": False,
            "source_manifest": {
                "schema_version": manifest.get("schema_version"),
                "sha256": manifest_hash,
            },
            "use_case": args.use_case,
            "sources_attempted": len(sources),
            "selected_source_ids": [str(source["id"]) for source in sources],
            "sources": [],
            "chunks": 0,
            "failures": [],
        }
    else:
        summary = {
            "schema_version": "open_agronomy_agent.document_ingest_summary.v2",
            "generated_at": utc_now(),
            "manifest": str(args.manifest),
            "manifest_sha256": manifest_hash,
            "use_case": args.use_case,
            "sources_attempted": len(sources),
            "sources": [],
            "chunks": 0,
            "failures": [],
        }

    selected_ids = {source["id"] for source in sources}
    source_index_rows: list[dict[str, Any]] = []
    source_chunk_count = 0
    integrity_failures = False
    for source in sources:
        try:
            if source_shard_mode:
                assert receipt_dir is not None
                shard_path, receipt_path = source_artifact_paths(
                    str(source["id"]), shard_dir=args.shard_dir, receipt_dir=receipt_dir
                )
            else:
                shard_path = args.shard_dir / f"{source['id']}.jsonl"
                receipt_path = None
            if shard_path.exists() and not args.force:
                verify_existing_pinned_raw(source, args.raw_dir)
                rows = read_jsonl(shard_path)
                shard_manifest_hashes = {
                    str((row.get("lineage") or {}).get("manifest_sha256") or "")
                    for row in rows
                }
                shard_extractor_versions = {
                    int(
                        (((row.get("lineage") or {}).get("extractor") or {}).get(
                            "schema_version"
                        ) or 0)
                    )
                    for row in rows
                }
                shard_chunking = {
                    (
                        int(
                            (((row.get("lineage") or {}).get("extractor") or {}).get(
                                "max_words"
                            ) or 0)
                        ),
                        int(
                            (((row.get("lineage") or {}).get("extractor") or {}).get(
                                "overlap_words"
                            ) or 0)
                        ),
                    )
                    for row in rows
                }
                expected_companion_sha256 = semantic_companion_sha256(source)
                shard_companion_sha256 = {
                    str((row.get("semantic_companion") or {}).get("companion_sha256") or "")
                    for row in rows
                    if row.get("semantic_companion")
                }
                companion_is_current = (
                    shard_companion_sha256 == {expected_companion_sha256}
                    if expected_companion_sha256
                    else not shard_companion_sha256
                )
                if (
                    rows
                    and shard_manifest_hashes == {manifest_hash}
                    and shard_extractor_versions == {EXTRACTOR_SCHEMA_VERSION}
                    and shard_chunking == {(args.max_words, args.overlap_words)}
                    and companion_is_current
                ):
                    if source_shard_mode:
                        _source_shard_rows_are_valid(
                            source,
                            rows,
                            manifest_sha256=manifest_hash,
                            max_words=args.max_words,
                            overlap_words=args.overlap_words,
                        )
                        write_canonical_jsonl(shard_path, rows)
                        receipt = source_shard_receipt(
                            source,
                            rows,
                            shard_path=shard_path,
                            manifest_sha256=manifest_hash,
                            use_case=args.use_case,
                            max_words=args.max_words,
                            overlap_words=args.overlap_words,
                        )
                        assert receipt_path is not None
                        write_canonical_json(receipt_path, receipt)
                        summary["sources"].append(
                            source_shard_summary_row(
                                source,
                                rows,
                                receipt=receipt,
                                receipt_path=receipt_path,
                            )
                        )
                        source_index_rows.append(
                            {
                                "source_id": str(source["id"]),
                                "shard_path": receipt["shard"]["path"],
                                "shard_sha256": receipt["shard"]["sha256"],
                                "receipt_path": receipt_path.name,
                                "receipt_sha256": sha256_path(receipt_path),
                                "rows": len(rows),
                            }
                        )
                        source_chunk_count += len(rows)
                    else:
                        all_rows.extend(rows)
                        summary["sources"].append(
                            {
                                "id": source["id"],
                                "title": source["title"],
                                "raw_path": None,
                                "raw_sha256": (rows[0].get("lineage") or {}).get("raw_sha256"),
                                "extracted_text_sha256": (rows[0].get("lineage") or {}).get(
                                    "extracted_text_sha256"
                                ),
                                "chunks": len(rows),
                                "words": None,
                                "extraction": None,
                                "needs_ocr_review": False,
                                "status": "skipped_current_lineage_shard",
                            }
                        )
                    print(
                        f"{source['id']}: skipped current lineage shard ({len(rows)} chunks)",
                        file=sys.stderr,
                    )
                    continue
            raw_path = download_source(
                source, args.raw_dir, force=args.force, timeout=args.download_timeout
            )
            source_raw_lineage = raw_lineage(source, raw_path)
            if source.get("format") == "pdf" or raw_path.suffix.lower() == ".pdf":
                text, extraction = extract_pdf(raw_path)
            else:
                text, extraction = extract_html(raw_path)
            rows = make_rows(
                source,
                text,
                extraction,
                args.max_words,
                args.overlap_words,
                raw_source_lineage=source_raw_lineage,
                manifest_sha256=manifest_hash,
                # Source-shard rows are reproducible from the raw lineage.  The
                # legacy combined artifact intentionally retains its historical
                # run-time ingestion timestamp behavior.
                ingested_at=source_raw_lineage["fetched_at"] if source_shard_mode else None,
            )
            if not rows:
                raise RuntimeError(
                    f"source {source['id']} produced zero chunks from "
                    f"{len(clean_text(text).split())} extracted words"
                )
            if source_shard_mode:
                _source_shard_rows_are_valid(
                    source,
                    rows,
                    manifest_sha256=manifest_hash,
                    max_words=args.max_words,
                    overlap_words=args.overlap_words,
                )
                write_canonical_jsonl(shard_path, rows)
                receipt = source_shard_receipt(
                    source,
                    rows,
                    shard_path=shard_path,
                    manifest_sha256=manifest_hash,
                    use_case=args.use_case,
                    max_words=args.max_words,
                    overlap_words=args.overlap_words,
                )
                assert receipt_path is not None
                write_canonical_json(receipt_path, receipt)
                summary["sources"].append(
                    source_shard_summary_row(
                        source,
                        rows,
                        receipt=receipt,
                        receipt_path=receipt_path,
                    )
                )
                source_index_rows.append(
                    {
                        "source_id": str(source["id"]),
                        "shard_path": receipt["shard"]["path"],
                        "shard_sha256": receipt["shard"]["sha256"],
                        "receipt_path": receipt_path.name,
                        "receipt_sha256": sha256_path(receipt_path),
                        "rows": len(rows),
                    }
                )
                source_chunk_count += len(rows)
            else:
                effective_extraction = rows[0]["extraction"]
                retrieval_policy_counts = Counter(row["retrieval_policy"] for row in rows)
                risk_tag_counts = Counter(tag for row in rows for tag in row["content_risk_tags"])
                write_jsonl(shard_path, rows)
                all_rows.extend(rows)
                summary["sources"].append(
                    {
                        "id": source["id"],
                        "title": source["title"],
                        "raw_path": str(raw_path),
                        "raw_sha256": source_raw_lineage["raw_sha256"],
                        "extracted_text_sha256": rows[0]["lineage"]["extracted_text_sha256"],
                        "chunks": len(rows),
                        "words": len(clean_text(text).split()),
                        "extraction": effective_extraction,
                        "retrieval_policy_counts": dict(sorted(retrieval_policy_counts.items())),
                        "content_risk_tag_counts": dict(sorted(risk_tag_counts.items())),
                        "needs_ocr_review": effective_extraction.get("pages")
                        and effective_extraction.get("low_text_pages", 0)
                        / max(1, effective_extraction.get("pages", 1))
                        > 0.2,
                    }
                )
            print(f"{source['id']}: {len(rows)} chunks", file=sys.stderr)
        except (
            HTTPError,
            URLError,
            TimeoutError,
            RuntimeError,
            ValueError,
            OSError,
            subprocess.CalledProcessError,
        ) as exc:
            if isinstance(exc, RawSha256MismatchError):
                integrity_failures = True
            summary["failures"].append({"id": source["id"], "error": repr(exc)})
            print(f"{source['id']}: failed {exc!r}", file=sys.stderr)

    if source_shard_mode:
        assert receipt_dir is not None
        summary["chunks"] = source_chunk_count
        summary["sources"].sort(key=lambda row: str(row["id"]))
        source_index_rows.sort(key=lambda row: str(row["source_id"]))
        if not summary["failures"]:
            index_path = receipt_dir / "source_shards_manifest.json"
            source_index = {
                "schema_version": SOURCE_SHARD_INDEX_SCHEMA_VERSION,
                "output_mode": "source-shards",
                "source_manifest": {
                    "schema_version": manifest.get("schema_version"),
                    "sha256": manifest_hash,
                },
                "use_case": args.use_case,
                "extractor": {
                    "name": "scripts/ingest_document_sources.py",
                    "schema_version": EXTRACTOR_SCHEMA_VERSION,
                    "max_words": args.max_words,
                    "overlap_words": args.overlap_words,
                },
                "sources": source_index_rows,
                "totals": {"sources": len(source_index_rows), "rows": source_chunk_count},
            }
            write_canonical_json(index_path, source_index)
            summary["source_shard_index"] = {
                "path": index_path.name,
                "sha256": sha256_path(index_path),
            }
        write_canonical_json(summary_path, summary)
        print(json.dumps(summary, indent=2, ensure_ascii=False, sort_keys=True))
        # A partially emitted source set has no new complete index, so callers
        # cannot mistake it for a prepared store.  This is deliberately stricter
        # than the legacy combined-corpus mode.
        return 2 if summary["failures"] else 0

    assert output_path is not None
    write_jsonl(output_path, all_rows)
    summary["chunks"] = len(all_rows)
    if not args.no_combine:
        summary["combined_chunks"] = combine_shards(args.shard_dir, output_path, selected_ids)
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if summary["failures"] and (args.fail_on_source_error or integrity_failures):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

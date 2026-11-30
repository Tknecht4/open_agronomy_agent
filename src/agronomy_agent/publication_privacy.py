"""Detect personal filesystem locations without retaining their values.

Hardware, performance measurements and public source URLs remain valid evidence.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from html import unescape
import os
from pathlib import Path
import re
from urllib.parse import unquote

# Split literals keep policy definitions from looking like disclosure examples.
_PREFIX = "/"
_PERSONAL_PATH = re.compile(
    r"(?:[A-Za-z]:/+" + "Users" + r"/+[^\s/<>\[\]{}?#&\"']+|"
    + _PREFIX + r"(?:Users|home)/[^\s/<>\[\]{}?#&\"']+|"
    + _PREFIX + r"Volumes/[^\s/<>\[\]{}?#&\"']+)(?:/|(?=[\s\"'<&#?]|$))",
    re.IGNORECASE,
)
_WEB_URL = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_UNICODE_ESCAPE = re.compile(r"\\u(00[0-7][0-9a-fA-F])")
_HOME_URL_SEGMENT = re.compile(r"/home/[^/?#]+", re.IGNORECASE)
_HEX_BYTES = frozenset(b"0123456789abcdef")
_LETTER_HI_BYTES = frozenset(b"4567")


def _decode_unicode_escape(match: re.Match[str]) -> str:
    return chr(int(match[1], 16))


def _mask_source_url(match: re.Match[str]) -> str:
    value = match[0]
    end = min((i for i in (value.find("?"), value.find("#")) if i >= 0), default=len(value))
    # Only Linux-like source URL path segments are ambiguous. Never hide
    # a user profile or a filesystem path carried in a query/fragment.
    prefix = _HOME_URL_SEGMENT.sub(lambda m: " " * len(m[0]), value[:end])
    return prefix + value[end:]


def _line_has_personal_path(line: bytes) -> bool:
    text = line.decode("utf-8", errors="replace")
    if "\\u00" in text:
        text = _UNICODE_ESCAPE.sub(_decode_unicode_escape, text)
    if "&" in text:
        text = unescape(text)
    if "%" in text:
        text = unquote(text)
    if "\\" in text:
        text = text.replace("\\/", "/").replace("\\", "/")
    if _PERSONAL_PATH.search(text) is None:
        return False
    text = _WEB_URL.sub(_mask_source_url, text)
    return _PERSONAL_PATH.search(text) is not None


def personal_path_lines(content: bytes) -> list[int]:
    """Inspect text bytes, including JSON slash escapes, HTML and URL encoding."""
    if not content:
        return []
    # Use C-level bytes.find (fastsearch) to jump directly to lines containing
    # any literal keyword or encoded ASCII letter (0x40-0x7F / &#).
    lowered = content.lower()
    offsets: list[int] = []
    for needle in (b"users", b"volumes", b"home", b"&#"):
        pos = lowered.find(needle)
        while pos != -1:
            offsets.append(pos)
            pos = lowered.find(needle, pos + len(needle))
    n = len(lowered)
    pos = lowered.find(b"\\u00")
    while pos != -1:
        if pos + 5 < n and lowered[pos + 4] in _LETTER_HI_BYTES and lowered[pos + 5] in _HEX_BYTES:
            offsets.append(pos)
        pos = lowered.find(b"\\u00", pos + 4)
    pos = lowered.find(b"%")
    while pos != -1:
        if pos + 2 < n and lowered[pos + 1] in _LETTER_HI_BYTES and lowered[pos + 2] in _HEX_BYTES:
            offsets.append(pos)
        pos = lowered.find(b"%", pos + 1)
    if not offsets:
        return []
    offsets.sort()
    matches: list[int] = []
    seen_line_end = -1
    last_counted_pos = 0
    line_no = 1
    for pos in offsets:
        if pos <= seen_line_end:
            continue
        line_start = content.rfind(b"\n", 0, pos) + 1
        line_end = content.find(b"\n", pos)
        if line_end == -1:
            line_end = len(content)
        seen_line_end = line_end
        if _line_has_personal_path(content[line_start:line_end]):
            line_no += content.count(b"\n", last_counted_pos, line_start)
            last_counted_pos = line_start
            matches.append(line_no)
    return matches


def _check_single_public_path(path: Path, root: Path) -> str | None:
    lines = personal_path_lines(path.read_bytes())
    if lines:
        return f"personal_path:{path.relative_to(root).as_posix()}:{lines[0]}"
    return None


def require_public_paths(paths: list[Path], *, root: Path) -> None:
    """Check bytes selected for publication, including generated destination bytes."""
    if len(paths) <= 4:
        failures = [
            result
            for path in paths
            if (result := _check_single_public_path(path, root)) is not None
        ]
    else:
        workers = min(8, os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            failures = [
                result
                for result in pool.map(lambda p: _check_single_public_path(p, root), paths)
                if result is not None
            ]
    if failures:
        raise ValueError("personal filesystem paths must stay private: " + ", ".join(failures[:20]))

"""Isolated pypdf 6.14.2 boundary and private-API adapter.

All direct interactions with pypdf internals are isolated in this module so
version upgrades or upstream internal refactors only touch this file.

Private pypdf APIs used here (verified against pypdf==6.14.2):
- ``pypdf._codecs.charset_encoding``: Standard PDF 1.byte encoding tables
  (``/WinAnsiEncoding``, ``/MacRomanEncoding``, ``/StandardEncoding``,
  ``/PDFDocEncoding``).
- ``pypdf._codecs.adobe_glyphs``: Adobe Glyph List mapping ``/GlyphName`` to
  Unicode strings for ``/Encoding`` ``/Differences`` arrays.
- ``pypdf._codecs.core_font_metrics.CORE_FONT_METRICS``: Standard-14 PDF font
  widths when a simple Core-14 font omits ``/Widths``.

Public pypdf APIs used:
- ``PdfReader``, ``PageObject``, ``PageObject.extract_text(extraction_mode="plain")``
- ``pypdf.generic.ContentStream(obj, pdf, forced_encoding="bytes")``
- ``pypdf.generic`` object classes and ``is_null_or_none``
- ``pypdf.errors`` (``LimitReachedError``, ``PyPdfError``).
"""

from __future__ import annotations

from typing import Any

import pypdf
from pypdf import PageObject, PdfReader
from pypdf.errors import LimitReachedError, PyPdfError
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    ContentStream,
    DictionaryObject,
    EncodedStreamObject,
    FloatObject,
    NameObject,
    NumberObject,
    StreamObject,
    TextStringObject,
    is_null_or_none,
)

EXPECTED_PYPDF_VERSION = "6.14.2"


class MalformedContentStreamError(Exception):
    """Raised when pypdf fails to parse a page or Form XObject content stream."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


try:
    # Private pypdf 6.14.2 lookup tables; isolated here intentionally.
    from pypdf._codecs import adobe_glyphs as _PRIVATE_ADOBE_GLYPHS
    from pypdf._codecs import charset_encoding as _PRIVATE_CHARSET_ENCODING
    from pypdf._codecs.core_font_metrics import CORE_FONT_METRICS as _PRIVATE_CORE_FONT_METRICS
except ImportError as exc:  # pragma: no cover - defensive guard for pypdf upgrades
    _PRIVATE_ADOBE_GLYPHS = {}
    _PRIVATE_CHARSET_ENCODING = {}
    _PRIVATE_CORE_FONT_METRICS = {}
    _PRIVATE_CODECS_ERROR: str | None = str(exc)
else:
    _PRIVATE_CODECS_ERROR = None


def pypdf_version() -> str:
    return pypdf.__version__


def codecs_available() -> tuple[bool, str | None]:
    return _PRIVATE_CODECS_ERROR is None, _PRIVATE_CODECS_ERROR


def get_charset_encoding(name: str) -> list[str] | None:
    table = _PRIVATE_CHARSET_ENCODING.get(name)
    return list(table) if table is not None else None


def get_adobe_glyph(glyph_name: str) -> str | None:
    return _PRIVATE_ADOBE_GLYPHS.get(glyph_name)


def get_core_font_widths(base_font_name: str) -> dict[str, int] | None:
    metrics = _PRIVATE_CORE_FONT_METRICS.get(base_font_name)
    if metrics is None:
        return None
    return dict(metrics.character_widths)


def dereference(obj: Any) -> Any:
    return obj.get_object() if hasattr(obj, "get_object") else obj


def get_inherited_resources(page: PageObject) -> tuple[DictionaryObject, str | None]:
    try:
        resources = page.get_inherited(key="/Resources", default=DictionaryObject())
    except (PyPdfError, TypeError, ValueError) as exc:
        return DictionaryObject(), f"malformed_page_resources:{type(exc).__name__}"
    if is_null_or_none(resources):
        return DictionaryObject(), None
    resolved = dereference(resources)
    if not isinstance(resolved, DictionaryObject):
        return DictionaryObject(), "invalid_page_resources_type"
    return resolved, None


def parse_content_stream_bytes(obj: Any, pdf: Any) -> list[tuple[Any, bytes]] | None:
    """Parse a page or Form XObject content stream preserving raw byte strings."""
    if is_null_or_none(obj):
        return None
    try:
        resolved = dereference(obj)
        if not isinstance(resolved, (StreamObject, ArrayObject)):
            raise MalformedContentStreamError("invalid_content_stream_type")
        if isinstance(resolved, ContentStream) and resolved.forced_encoding == "bytes":
            cs = resolved
        else:
            cs = ContentStream(resolved, pdf, "bytes")
        return list(cs.operations)
    except MalformedContentStreamError:
        raise
    except (PyPdfError, LimitReachedError, AssertionError, ValueError, TypeError) as exc:
        raise MalformedContentStreamError(f"malformed_content_stream:{type(exc).__name__}") from exc


def extract_baseline_page_text(page: PageObject) -> tuple[str, bool]:
    """Invoke pypdf's baseline plain-mode extraction safely."""
    try:
        return page.extract_text(extraction_mode="plain"), True
    except (PyPdfError, LimitReachedError, AssertionError, ValueError, TypeError):
        return "", False


__all__ = [
    "ArrayObject",
    "ByteStringObject",
    "ContentStream",
    "DictionaryObject",
    "EXPECTED_PYPDF_VERSION",
    "EncodedStreamObject",
    "FloatObject",
    "LimitReachedError",
    "MalformedContentStreamError",
    "NameObject",
    "NumberObject",
    "PageObject",
    "PdfReader",
    "PyPdfError",
    "StreamObject",
    "TextStringObject",
    "codecs_available",
    "dereference",
    "extract_baseline_page_text",
    "get_adobe_glyph",
    "get_charset_encoding",
    "get_core_font_widths",
    "get_inherited_resources",
    "is_null_or_none",
    "parse_content_stream_bytes",
    "pypdf_version",
]

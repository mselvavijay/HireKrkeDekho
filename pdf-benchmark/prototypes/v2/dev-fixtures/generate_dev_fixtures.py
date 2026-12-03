from __future__ import annotations

import argparse
import hashlib
import io
import json
import math
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pypdf
import pymupdf as fitz
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DecodedStreamObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
)
from reportlab import Version as REPORTLAB_VERSION
from reportlab.pdfbase import pdfmetrics


ROOT = Path(__file__).resolve().parent
PDF_DIR = ROOT / "pdfs"
GOLD_DIR = ROOT / "gold"
SCHEMA_PATH = ROOT / "gold.schema.json"
MANIFEST_PATH = ROOT / "manifest.jsonl"
PAGE_WIDTH = 612
PAGE_HEIGHT = 792
START_X = 72
BASELINE_Y = 700
EXPECTED_VERSIONS = {
    "pypdf": "6.14.2",
    "reportlab": "5.0.1",
    "pymupdf": "1.28.2",
}
CORRECTED_DOCUMENT_IDS = {
    "dev-v2-02-large-internal-negative",
    "dev-v2-04-tracked-heading",
}


def _td_content(text: str, advances: list[float], font_size: int) -> bytes:
    parts = [
        "BT",
        f"/F1 {font_size} Tf",
        f"1 0 0 1 {START_X} {BASELINE_Y} Tm",
    ]
    for index, character in enumerate(text):
        parts.append(f"({character}) Tj")
        if index < len(advances):
            parts.append(f"{advances[index]:.3f} 0 Td")
    parts.append("ET")
    return " ".join(parts).encode("ascii")


TRACKED_ADVANCES = [19.368, 22.032, 22.032, 15.360, 10.032, 18.024, 20.688]

FIXTURES: dict[str, dict[str, Any]] = {
    "dev-v2-01-geometry-positive": {
        "font_size": 20,
        "content": (
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm "
            b"(TWO) Tj 52.22 0 Td (WORDS) Tj ET"
        ),
        "operators": ["BT", "Tf", "Tm", "Tj", "Td", "Tj", "ET"],
        "source_text": "TWOWORDS",
        "origins": [72, 84.22, 103.10, 124.22, 143.10, 158.66, 173.10, 187.54],
    },
    "dev-v2-02-large-internal-negative": {
        "font_size": 20,
        "content": (
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm "
            b"(INFOR) Tj 74.22 0 Td (MATION) Tj ET"
        ),
        "operators": ["BT", "Tf", "Tm", "Tj", "Td", "Tj", "ET"],
        "source_text": "INFORMATION",
        "origins": [
            72, 77.56, 92.00, 104.22, 119.78,
            146.22, 162.88, 176.22, 188.44, 194.00, 209.56,
        ],
    },
    "dev-v2-03-near-space-ambiguity": {
        "font_size": 20,
        "content": (
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm "
            b"(NOW) Tj 54.44 0 Td (HERE) Tj ET"
        ),
        "operators": ["BT", "Tf", "Tm", "Tj", "Td", "Tj", "ET"],
        "source_text": "NOWHERE",
        "origins": [72, 86.44, 102.00, 126.44, 140.88, 154.22, 168.66],
    },
    "dev-v2-04-tracked-heading": {
        "font_size": 24,
        "content": _td_content("POOJITHA", TRACKED_ADVANCES, 24),
        "operators": (
            ["BT", "Tf", "Tm"]
            + ["Tj", "Td"] * 7
            + ["Tj", "ET"]
        ),
        "source_text": "POOJITHA",
        "origins": [
            72.000, 91.368, 113.400, 135.432,
            150.792, 160.824, 178.848, 199.536,
        ],
    },
    "dev-v2-05-tj-signed-adjustments": {
        "font_size": 20,
        "content": (
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm "
            b"[(A) -278 (B C) 25 (D)] TJ ET"
        ),
        "operators": ["BT", "Tf", "Tm", "TJ", "ET"],
        "source_text": "AB CD",
        "origins": [72.00, 90.90, 104.24, 109.80, 123.74],
    },
}


def _space_annotation(source_index: int) -> dict[str, Any]:
    return {
        "block_id": "text-1",
        "source_code_index": source_index,
        "source_code_hex": "20",
        "unicode": "U+0020",
        "mapping_source": "ToUnicode",
        "mapping_status": "valid",
    }


DOCUMENTS: list[dict[str, Any]] = [
    {
        "document_id": "dev-v2-01-geometry-positive",
        "fixture_id": "dev-v2-01-geometry-positive",
        "filename": "dev-v2-01-geometry-positive.pdf",
        "visible_text": "TWO WORDS",
        "source_spaces": [],
        "boundaries": [
            {
                "left_text_index": 2,
                "right_text_index": 4,
                "is_word_boundary": True,
                "evidence": "geometry",
            }
        ],
        "notes": "The only boundary is geometry-inferred; the encoded Tj strings contain no spaces.",
    },
    {
        "document_id": "dev-v2-02-large-internal-negative",
        "fixture_id": "dev-v2-02-large-internal-negative",
        "filename": "dev-v2-02-large-internal-negative.pdf",
        "visible_text": "INFORMATION",
        "source_spaces": [],
        "boundaries": [
            {
                "left_text_index": 4,
                "right_text_index": 5,
                "is_word_boundary": False,
                "evidence": "within-word-gap",
            }
        ],
        "notes": (
            "Helvetica 20 advances INFOR by 62.22 pt; the 74.22 Td places "
            "MATION 12 pt beyond the end of INFOR."
        ),
    },
    {
        "document_id": "dev-v2-03-near-space-ambiguity-nowhere",
        "fixture_id": "dev-v2-03-near-space-ambiguity",
        "filename": "dev-v2-03-near-space-ambiguity-nowhere.pdf",
        "visible_text": "NOWHERE",
        "source_spaces": [],
        "boundaries": [
            {
                "left_text_index": 2,
                "right_text_index": 3,
                "is_word_boundary": False,
                "evidence": "intentionally-ambiguous",
            }
        ],
        "notes": (
            "This gold transcript intentionally differs from the paired "
            "byte-identical PDF record; geometry alone cannot decide the boundary."
        ),
    },
    {
        "document_id": "dev-v2-03-near-space-ambiguity-now-here",
        "fixture_id": "dev-v2-03-near-space-ambiguity",
        "filename": "dev-v2-03-near-space-ambiguity-now-here.pdf",
        "visible_text": "NOW HERE",
        "source_spaces": [],
        "boundaries": [
            {
                "left_text_index": 2,
                "right_text_index": 4,
                "is_word_boundary": True,
                "evidence": "intentionally-ambiguous",
            }
        ],
        "notes": (
            "This gold transcript intentionally differs from the paired "
            "byte-identical PDF record; geometry alone cannot decide the boundary."
        ),
    },
    {
        "document_id": "dev-v2-04-tracked-heading",
        "fixture_id": "dev-v2-04-tracked-heading",
        "filename": "dev-v2-04-tracked-heading.pdf",
        "visible_text": "POOJITHA",
        "source_spaces": [],
        "boundaries": [
            {
                "left_text_index": index,
                "right_text_index": index + 1,
                "is_word_boundary": False,
                "evidence": "approved-tracked-heading-offset",
            }
            for index in range(7)
        ],
        "notes": (
            "Each inter-glyph Td equals the preceding Helvetica 24 glyph "
            "advance plus 3.36 pt (0.14em) tracking."
        ),
    },
    {
        "document_id": "dev-v2-05-tj-signed-adjustments",
        "fixture_id": "dev-v2-05-tj-signed-adjustments",
        "filename": "dev-v2-05-tj-signed-adjustments.pdf",
        "visible_text": "A B CD",
        "source_spaces": [_space_annotation(2)],
        "boundaries": [
            {
                "left_text_index": 0,
                "right_text_index": 2,
                "is_word_boundary": True,
                "evidence": "negative-TJ-adjustment",
            },
            {
                "left_text_index": 2,
                "right_text_index": 4,
                "is_word_boundary": True,
                "evidence": "explicit-U+0020",
            },
            {
                "left_text_index": 4,
                "right_text_index": 5,
                "is_word_boundary": False,
                "evidence": "positive-TJ-adjustment",
            },
        ],
        "notes": (
            "The source-decoded sequence is AB CD; its U+0020 has source-code "
            "index 2. Semantic boundary labels are stored separately."
        ),
    },
]


def _check_versions() -> None:
    actual = {
        "pypdf": pypdf.__version__,
        "reportlab": REPORTLAB_VERSION,
        "pymupdf": fitz.VersionBind,
    }
    if actual != EXPECTED_VERSIONS:
        raise RuntimeError(f"Expected library versions {EXPECTED_VERSIONS}, got {actual}")


def _font_widths() -> list[int]:
    return [
        int(round(pdfmetrics.stringWidth(chr(code), "Helvetica", 1000)))
        for code in range(32, 127)
    ]


def _to_unicode_cmap() -> bytes:
    mappings = [
        f"<{code:02X}><{code:04X}>"
        for code in range(32, 127)
    ]
    body = "\n".join(
        [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin",
            "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /DevFixture-UCS def",
            "/CMapType 2 def",
            "1 begincodespacerange",
            "<00> <FF>",
            "endcodespacerange",
            f"{len(mappings)} beginbfchar",
            *mappings,
            "endbfchar",
            "endcmap",
            "CMapName currentdict /CMap defineresource pop",
            "end",
            "end",
        ]
    )
    return body.encode("ascii")


def _pdf_bytes(content: bytes) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)

    cmap = DecodedStreamObject()
    cmap.set_data(_to_unicode_cmap())
    cmap_ref = writer._add_object(cmap)

    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
            NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
            NameObject("/FirstChar"): NumberObject(32),
            NameObject("/LastChar"): NumberObject(126),
            NameObject("/Widths"): ArrayObject(
                [NumberObject(width) for width in _font_widths()]
            ),
            NameObject("/ToUnicode"): cmap_ref,
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): font_ref}
            )
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(content + b"\n")
    page[NameObject("/Contents")] = writer._add_object(stream)

    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pdf_font_widths(page: Any) -> dict[int, float]:
    font_dict = page["/Resources"].get_object()["/Font"].get_object()["/F1"].get_object()
    first_code = int(font_dict["/FirstChar"])
    return {
        first_code + index: float(width)
        for index, width in enumerate(font_dict["/Widths"])
    }


def _string_bytes(value: Any) -> bytes:
    if isinstance(value, ByteStringObject):
        return bytes(value)
    if isinstance(value, bytes):
        return value
    return str(value).encode("latin-1")


def _simulate_text(page: Any) -> list[dict[str, Any]]:
    widths = _pdf_font_widths(page)
    content = page.get_contents()
    operations = content.operations if content is not None else []
    x = y = line_x = line_y = 0.0
    font_size = 0.0
    glyphs: list[dict[str, Any]] = []

    def show_string(raw: bytes) -> None:
        nonlocal x
        for code in raw:
            if code not in widths:
                raise AssertionError(f"Source code {code:02X} has no font width")
            glyphs.append(
                {
                    "character": chr(code),
                    "source_code": code,
                    "origin": [x, y],
                    "advance": widths[code] * font_size / 1000,
                }
            )
            x += widths[code] * font_size / 1000

    for operands, operator in operations:
        if operator == b"BT":
            x = y = line_x = line_y = 0.0
        elif operator == b"Tf":
            font_size = float(operands[1])
        elif operator == b"Tm":
            line_x, line_y = float(operands[4]), float(operands[5])
            x, y = line_x, line_y
        elif operator == b"Tj":
            show_string(_string_bytes(operands[0]))
        elif operator == b"Td":
            line_x += float(operands[0])
            line_y += float(operands[1])
            x, y = line_x, line_y
        elif operator == b"TJ":
            for item in operands[0]:
                if isinstance(item, (str, ByteStringObject, bytes)):
                    show_string(_string_bytes(item))
                else:
                    # PDF TJ positive values move left; negative values move right.
                    x -= float(item) * font_size / 1000
        elif operator in (b"ET",):
            continue
        else:
            raise AssertionError(f"Unsupported fixture text operator: {operator!r}")
    return glyphs


def _round_point(value: float) -> float:
    return round(value, 3)


def _block_record(document: dict[str, Any], fixture: dict[str, Any], page: Any) -> dict[str, Any]:
    glyphs = _simulate_text(page)
    font_size = fixture["font_size"]
    ascent = float(pdfmetrics.getFont("Helvetica").face.ascent) * font_size / 1000
    descent = float(pdfmetrics.getFont("Helvetica").face.descent) * font_size / 1000
    min_x = min(glyph["origin"][0] for glyph in glyphs)
    max_x = max(glyph["origin"][0] + glyph["advance"] for glyph in glyphs)
    baseline = glyphs[0]["origin"][1]

    return {
        "block_id": "text-1",
        "reading_order": 1,
        "column": None,
        "bbox_pt": [
            _round_point(min_x),
            _round_point(baseline + descent),
            _round_point(max_x),
            _round_point(baseline + ascent),
        ],
        "text": document["visible_text"],
        "source_glyph_origins_pt": [
            {
                "source_index": index,
                "character": glyph["character"],
                "source_code_hex": f"{glyph['source_code']:02X}",
                "origin_pt": [
                    _round_point(glyph["origin"][0]),
                    _round_point(glyph["origin"][1]),
                ],
            }
            for index, glyph in enumerate(glyphs)
        ],
        "semantic_boundary_labels": document["boundaries"],
    }


def _gold_record(
    document: dict[str, Any],
    fixture: dict[str, Any],
    pdf_data: bytes,
) -> dict[str, Any]:
    reader = PdfReader(io.BytesIO(pdf_data), strict=True)
    page = reader.pages[0]
    media_box = [float(value) for value in page.mediabox]
    crop_box = [float(value) for value in page.cropbox]
    return {
        "schema_version": 1,
        "document_id": document["document_id"],
        "fixture_id": document["fixture_id"],
        "pdf_sha256": _sha256(pdf_data),
        "pages": [
            {
                "page_number": 1,
                "rotation_degrees": int(page.get("/Rotate", 0)),
                "media_box_pt": media_box,
                "crop_box_pt": crop_box,
                "blocks": [_block_record(document, fixture, page)],
            }
        ],
        "source_space_annotations": document["source_spaces"],
        "verification": {
            "status": "synthetic_spec",
            "method": "Authored fixture contract and PDF text-state calculation; no extraction output used.",
            "notes": document["notes"],
        },
    }


def _manifest_record(document: dict[str, Any], pdf_data: bytes) -> dict[str, Any]:
    return {
        "record_type": "development_fixture",
        "fixture_id": document["fixture_id"],
        "document_id": document["document_id"],
        "pdf": f"pdfs/{document['filename']}",
        "pdf_sha256": _sha256(pdf_data),
        "gold": f"gold/{document['document_id']}.json",
    }


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def _manifest_bytes(records: list[dict[str, Any]]) -> bytes:
    return "".join(
        json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        for record in records
    ).encode("utf-8")


def _content_and_pdf_data() -> dict[str, bytes]:
    output: dict[str, bytes] = {}
    for fixture_id, fixture in FIXTURES.items():
        first = _pdf_bytes(fixture["content"])
        second = _pdf_bytes(fixture["content"])
        if first != second:
            raise AssertionError(f"PDF serialization is not deterministic: {fixture_id}")
        output[fixture_id] = first
    return output


def _verify_pdf(
    document: dict[str, Any],
    fixture: dict[str, Any],
    pdf_data: bytes,
    render_dir: Path | None,
) -> None:
    reader = PdfReader(io.BytesIO(pdf_data), strict=True)
    page = reader.pages[0]
    content = page.get_contents()
    if content is None:
        raise AssertionError(f"{document['document_id']} has no content stream")
    expected_content = fixture["content"] + b"\n"
    if content.get_data() != expected_content:
        raise AssertionError(f"Content stream differs for {document['document_id']}")

    operator_names = [
        operator.decode("ascii")
        for _, operator in content.operations
    ]
    if operator_names != fixture["operators"]:
        raise AssertionError(
            f"Operator sequence differs for {document['document_id']}: {operator_names}"
        )

    font = page["/Resources"].get_object()["/Font"].get_object()["/F1"].get_object()
    if str(font["/Encoding"]) != "/WinAnsiEncoding":
        raise AssertionError(f"Unexpected font encoding for {document['document_id']}")
    cmap = font["/ToUnicode"].get_object().get_data()
    if b"<20><0020>" not in cmap:
        raise AssertionError(f"U+0020 ToUnicode mapping is absent for {document['document_id']}")

    glyphs = _simulate_text(page)
    source_text = "".join(glyph["character"] for glyph in glyphs)
    if source_text != fixture["source_text"]:
        raise AssertionError(
            f"Decoded source text differs for {document['document_id']}: {source_text!r}"
        )
    for annotation in document["source_spaces"]:
        source_index = annotation["source_code_index"]
        if (
            glyphs[source_index]["source_code"] != 0x20
            or glyphs[source_index]["character"] != " "
            or annotation["unicode"] != "U+0020"
        ):
            raise AssertionError(
                f"Explicit-space annotation does not match the PDF source in "
                f"{document['document_id']}"
            )
    actual_origins = [glyph["origin"][0] for glyph in glyphs]
    if len(actual_origins) != len(fixture["origins"]):
        raise AssertionError(f"Glyph count differs for {document['document_id']}")
    for index, (actual, expected) in enumerate(zip(actual_origins, fixture["origins"])):
        if not math.isclose(actual, expected, abs_tol=0.001):
            raise AssertionError(
                f"Glyph {index} x-origin differs for {document['document_id']}: "
                f"{actual} != {expected}"
            )
    if document["fixture_id"] == "dev-v2-04-tracked-heading":
        tracking = 0.14 * fixture["font_size"]
        for index in range(len(glyphs) - 1):
            actual_tracking = (
                glyphs[index + 1]["origin"][0]
                - glyphs[index]["origin"][0]
                - glyphs[index]["advance"]
            )
            if not math.isclose(actual_tracking, tracking, abs_tol=0.001):
                raise AssertionError(
                    f"Heading tracking after glyph {index} is {actual_tracking}, "
                    f"not {tracking} pt"
                )
    if document["fixture_id"] == "dev-v2-02-large-internal-negative":
        infor_end = glyphs[0]["origin"][0] + sum(
            glyph["advance"] for glyph in glyphs[:5]
        )
        internal_gap = glyphs[5]["origin"][0] - infor_end
        if not math.isclose(internal_gap, 12.0, abs_tol=0.001):
            raise AssertionError(f"INFORMATION internal gap is {internal_gap}, not 12 pt")
    if document["fixture_id"] == "dev-v2-05-tj-signed-adjustments":
        negative_tj_delta = (
            glyphs[1]["origin"][0]
            - glyphs[0]["origin"][0]
            - glyphs[0]["advance"]
        )
        positive_tj_delta = (
            glyphs[4]["origin"][0]
            - glyphs[3]["origin"][0]
            - glyphs[3]["advance"]
        )
        if not math.isclose(negative_tj_delta, 5.56, abs_tol=0.001):
            raise AssertionError(f"-278 TJ displacement is {negative_tj_delta}, not +5.56 pt")
        if not math.isclose(positive_tj_delta, -0.50, abs_tol=0.001):
            raise AssertionError(f"+25 TJ displacement is {positive_tj_delta}, not -0.50 pt")

    with fitz.open(stream=pdf_data, filetype="pdf") as rendered:
        if len(rendered) != 1:
            raise AssertionError(f"{document['document_id']} is not one page")
        rendered_page = rendered[0]
        pixmap = rendered_page.get_pixmap(alpha=False)
        if not any(sample < 250 for sample in pixmap.samples):
            raise AssertionError(f"Rendered page is blank: {document['document_id']}")
        raw = rendered_page.get_text("rawdict")
        rendered_chars = [
            character
            for block in raw["blocks"]
            if "lines" in block
            for line in block["lines"]
            for span in line["spans"]
            for character in span["chars"]
            if character["c"] != " "
        ]
        expected_visible_chars = [glyph for glyph in glyphs if glyph["character"] != " "]
        actual_chars = [character["c"] for character in rendered_chars]
        expected_chars = [glyph["character"] for glyph in expected_visible_chars]
        if actual_chars != expected_chars:
            raise AssertionError(
                f"Rendered glyph sequence differs for {document['document_id']}: "
                f"{actual_chars!r} != {expected_chars!r}"
            )
        for index, (actual, expected) in enumerate(zip(rendered_chars, expected_visible_chars)):
            expected_x = expected["origin"][0]
            expected_y_from_top = PAGE_HEIGHT - expected["origin"][1]
            if not math.isclose(actual["origin"][0], expected_x, abs_tol=0.03):
                raise AssertionError(
                    f"Rendered glyph {index} x-origin differs for {document['document_id']}"
                )
            if not math.isclose(actual["origin"][1], expected_y_from_top, abs_tol=0.03):
                raise AssertionError(
                    f"Rendered glyph {index} y-origin differs for {document['document_id']}"
                )
        if render_dir is not None:
            render_dir.mkdir(parents=True, exist_ok=True)
            pixmap.save(str(render_dir / f"{document['document_id']}.png"))


def _expected_outputs() -> tuple[dict[str, bytes], dict[str, bytes], bytes]:
    pdfs_by_fixture = _content_and_pdf_data()
    pdf_files: dict[str, bytes] = {}
    gold_files: dict[str, bytes] = {}
    records: list[dict[str, Any]] = []
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    for document in DOCUMENTS:
        fixture = FIXTURES[document["fixture_id"]]
        pdf_data = pdfs_by_fixture[document["fixture_id"]]
        _verify_pdf(document, fixture, pdf_data, None)
        gold = _gold_record(document, fixture, pdf_data)
        jsonschema.validate(gold, schema)
        pdf_files[document["filename"]] = pdf_data
        gold_files[f"{document['document_id']}.json"] = _json_bytes(gold)
        records.append(_manifest_record(document, pdf_data))

    ambiguous = [
        document
        for document in DOCUMENTS
        if document["fixture_id"] == "dev-v2-03-near-space-ambiguity"
    ]
    if len(ambiguous) != 2:
        raise AssertionError("Expected exactly two ambiguity-pair records")
    left = pdfs_by_fixture[ambiguous[0]["fixture_id"]]
    right = pdfs_by_fixture[ambiguous[1]["fixture_id"]]
    if left != right or _sha256(left) != _sha256(right):
        raise AssertionError("The ambiguity PDFs must be byte-identical")
    left_gold = json.loads(gold_files[f"{ambiguous[0]['document_id']}.json"])
    right_gold = json.loads(gold_files[f"{ambiguous[1]['document_id']}.json"])
    if left_gold["pages"][0]["blocks"][0]["text"] == right_gold["pages"][0]["blocks"][0]["text"]:
        raise AssertionError("Ambiguity gold texts must intentionally differ")

    return pdf_files, gold_files, _manifest_bytes(records)


def _write_or_refuse(
    path: Path,
    expected: bytes,
    *,
    replace: bool = False,
    require_existing: bool = False,
) -> None:
    if path.exists():
        if path.read_bytes() != expected:
            if not replace:
                raise FileExistsError(f"Refusing to overwrite differing file: {path}")
        else:
            return
    elif require_existing:
        raise FileNotFoundError(f"Expected existing, unaffected file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(expected)


def generate(*, regenerate_corrected: bool = False) -> None:
    pdf_files, gold_files, manifest = _expected_outputs()
    documents_by_filename = {document["filename"]: document for document in DOCUMENTS}
    document_ids_by_gold = {
        f"{document['document_id']}.json": document["document_id"]
        for document in DOCUMENTS
    }

    for name, data in pdf_files.items():
        document = documents_by_filename[name]
        affected = document["document_id"] in CORRECTED_DOCUMENT_IDS
        _write_or_refuse(
            PDF_DIR / name,
            data,
            replace=regenerate_corrected and affected,
            require_existing=regenerate_corrected and not affected,
        )
    for name, data in gold_files.items():
        affected = document_ids_by_gold[name] in CORRECTED_DOCUMENT_IDS
        _write_or_refuse(
            GOLD_DIR / name,
            data,
            replace=regenerate_corrected and affected,
            require_existing=regenerate_corrected and not affected,
        )

    if regenerate_corrected and MANIFEST_PATH.is_file():
        existing_records = {
            record["document_id"]: record
            for record in map(
                json.loads,
                MANIFEST_PATH.read_text(encoding="utf-8").splitlines(),
            )
        }
        expected_records = {
            record["document_id"]: record
            for record in map(json.loads, manifest.decode("utf-8").splitlines())
        }
        if existing_records.keys() != expected_records.keys():
            raise AssertionError("Refusing to regenerate: development manifest entries changed")
        for document_id, expected_record in expected_records.items():
            existing_record = existing_records[document_id]
            if document_id in CORRECTED_DOCUMENT_IDS:
                existing_record = dict(existing_record)
                expected_record = dict(expected_record)
                existing_record.pop("pdf_sha256", None)
                expected_record.pop("pdf_sha256", None)
            if existing_record != expected_record:
                raise AssertionError(
                    f"Refusing to regenerate unrelated manifest entry: {document_id}"
                )
        _write_or_refuse(MANIFEST_PATH, manifest, replace=True, require_existing=True)
    else:
        _write_or_refuse(MANIFEST_PATH, manifest)
    print(f"Generated {len(pdf_files)} PDFs and {len(gold_files)} gold records.")


def check(render_dir: Path | None) -> None:
    pdf_files, gold_files, manifest = _expected_outputs()
    for name, expected in pdf_files.items():
        path = PDF_DIR / name
        if not path.is_file() or path.read_bytes() != expected:
            raise AssertionError(f"PDF missing or differs from deterministic output: {path}")
    for name, expected in gold_files.items():
        path = GOLD_DIR / name
        if not path.is_file() or path.read_bytes() != expected:
            raise AssertionError(f"Gold missing or differs from fixture contract: {path}")
    if not MANIFEST_PATH.is_file() or MANIFEST_PATH.read_bytes() != manifest:
        raise AssertionError(f"Development manifest missing or differs: {MANIFEST_PATH}")

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    for document in DOCUMENTS:
        fixture = FIXTURES[document["fixture_id"]]
        pdf_data = (PDF_DIR / document["filename"]).read_bytes()
        gold_path = GOLD_DIR / f"{document['document_id']}.json"
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        jsonschema.validate(gold, schema)
        if gold["pdf_sha256"] != _sha256(pdf_data):
            raise AssertionError(f"Gold hash mismatch for {document['document_id']}")
        _verify_pdf(document, fixture, pdf_data, render_dir)
    print("All development PDFs, gold records, hashes, operators, positions, and renders verified.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate/check isolated V2 development fixtures.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify existing output without changing it.",
    )
    parser.add_argument(
        "--regenerate-corrected",
        action="store_true",
        help="Update only the two reviewed development fixtures and their gold records.",
    )
    parser.add_argument(
        "--render-dir",
        type=Path,
        help="Also save page renders here for manual inspection.",
    )
    args = parser.parse_args()
    if args.check and args.regenerate_corrected:
        parser.error("--check and --regenerate-corrected cannot be used together")

    try:
        _check_versions()
        if args.check:
            check(args.render_dir)
        else:
            if args.render_dir is not None:
                parser.error("--render-dir is available only with --check")
            generate(regenerate_corrected=args.regenerate_corrected)
    except (AssertionError, FileExistsError, RuntimeError, jsonschema.ValidationError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

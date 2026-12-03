from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any

import pypdf
import reportlab
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas


ROOT = Path(__file__).resolve().parent
PDF_DIR = ROOT / "pdfs" / "synthetic" / "v1"
GOLD_DIR = ROOT / "gold"
MANIFEST_PATH = ROOT / "manifest.jsonl"
EXPECTED_PYPDF = "6.14.2"
EXPECTED_REPORTLAB = "5.0.1"
PAGE_WIDTH, PAGE_HEIGHT = letter
PAGE_BOX = [0.0, 0.0, float(PAGE_WIDTH), float(PAGE_HEIGHT)]

VALID_CMAP = b"""\
/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Adobe-Identity-UCS def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
1 beginbfrange
<20> <7E> <0020>
endbfrange
endcmap
CMapName currentdict /CMap defineresource pop
end
end
"""


def _round_box(box: tuple[float, float, float, float]) -> list[float]:
    return [round(value, 3) for value in box]


def _line_box(
    text: str,
    x: float,
    y: float,
    font: str = "Helvetica",
    size: float = 18,
    extra_width: float = 0,
    horizontal_scale: float = 1,
) -> list[float]:
    ascent, descent = pdfmetrics.getAscentDescent(font, size)
    width = (
        pdfmetrics.stringWidth(text, font, size) + extra_width
    ) * horizontal_scale
    return _round_box((x, y + descent, x + width, y + ascent))


def _mixed_line_box(
    segments: list[tuple[str, str, float]], x: float, y: float
) -> list[float]:
    width = 0.0
    ascents = []
    descents = []
    for text, font, size in segments:
        width += pdfmetrics.stringWidth(text, font, size)
        ascent, descent = pdfmetrics.getAscentDescent(font, size)
        ascents.append(ascent)
        descents.append(descent)
    return _round_box((x, y + min(descents), x + width, y + max(ascents)))


def _transform_box(
    box: list[float], matrix: tuple[float, float, float, float, float, float]
) -> list[float]:
    a, b, c, d, e, f = matrix
    x0, y0, x1, y1 = box
    points = [
        (a * x + c * y + e, b * x + d * y + f)
        for x, y in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))
    ]
    xs, ys = zip(*points)
    return _round_box((min(xs), min(ys), max(xs), max(ys)))


def _block(
    block_id: str,
    order: int,
    column: str | None,
    text: str,
    bbox: list[float],
    separator_after: str = "end",
) -> dict[str, Any]:
    return {
        "block_id": block_id,
        "reading_order": order,
        "column": column,
        "bbox_pt": bbox,
        "text": text,
        "separator_after": separator_after,
    }


def _space_annotation(
    annotation_id: str,
    block_id: str,
    index: int,
    mapping_source: str = "WinAnsiEncoding",
    mapping_status: str = "valid",
) -> dict[str, Any]:
    return {
        "annotation_id": annotation_id,
        "block_id": block_id,
        "codepoint_index": index,
        "source_code_hex": "20",
        "unicode": "U+0020",
        "mapping_source": mapping_source,
        "mapping_status": mapping_status,
    }


def _explicit_space_annotations(
    blocks: list[dict[str, Any]],
    mapping_source: str = "WinAnsiEncoding",
    mapping_status: str = "valid",
) -> list[dict[str, Any]]:
    annotations = []
    for block in blocks:
        ordinal = 0
        for index, character in enumerate(block["text"]):
            if character == " ":
                ordinal += 1
                annotations.append(_space_annotation(
                    f"{block['block_id']}-space-{ordinal}",
                    block["block_id"],
                    index,
                    mapping_source,
                    mapping_status,
                ))
    return annotations


ROTATION = (math.cos(math.radians(18)), math.sin(math.radians(18)),
            -math.sin(math.radians(18)), math.cos(math.radians(18)), 290, 420)
SCALE = (1.5, 0, 0, 1.5, 70, 60)
SHEAR = (1, 0.2, 0.35, 1, 90, 300)


def fixture_specs() -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []

    def add(
        case_number: int,
        suffix: str,
        title: str,
        blocks: list[dict[str, Any]],
        *,
        variant: str | None = None,
        annotations: list[dict[str, Any]] | None = None,
        rotation: int = 0,
        to_unicode: str | None = None,
    ) -> None:
        document_id = f"synthetic-v1-{case_number:02d}-{suffix}"
        specs.append({
            "document_id": document_id,
            "case_number": case_number,
            "case_name": title,
            "variant": variant,
            "filename": f"{document_id}.pdf",
            "blocks": blocks,
            "source_annotations": annotations or [],
            "rotation_degrees": rotation,
            "to_unicode": to_unicode,
        })

    ordinary_blocks = [
        _block("b1", 1, "single", "Ordinary words have normal spacing.",
               _line_box("Ordinary words have normal spacing.", 60, 700))
    ]
    add(1, "ordinary-text", "ordinary text", ordinary_blocks,
        annotations=_explicit_space_annotations(ordinary_blocks))
    heading = "POOJITHA"
    track = 0.14 * 24
    add(2, "tracked-heading", "uniformly tracked heading", [
        _block("b1", 1, "single", heading,
               _line_box(heading, 60, 700, size=24,
                         extra_width=track * (len(heading) - 1)))
    ])
    explicit_blocks = [
        _block("b1", 1, "single", "CANVA TEXT",
               _line_box("CANVA TEXT", 60, 700))
    ]
    add(3, "explicit-unicode-space", "explicit Unicode spaces", explicit_blocks,
        annotations=_explicit_space_annotations(explicit_blocks))
    add(4, "geometry-word-boundary", "geometry-only true word boundary", [
        _block("b1", 1, "single", "TWO WORDS",
               _line_box("TWO WORDS", 60, 700, size=20))
    ])
    large_gap = 0.60 * 20
    add(5, "large-within-word-gap", "large within-word gap", [
        _block("b1", 1, "single", "INFORMATION",
               _line_box("INFORMATION", 60, 700, size=20,
                         extra_width=large_gap))
    ])
    font_change_blocks = [
        _block(
            "b1", 1, "single", "FONT CHANGES",
            _mixed_line_box([("FONT ", "Helvetica", 20),
                             ("CHANGES", "Times-Roman", 20)], 60, 700),
        )
    ]
    add(6, "font-changes", "font changes", font_change_blocks,
        annotations=_explicit_space_annotations(font_change_blocks))
    font_size_blocks = [
        _block("b1", 1, "single", "FONT SIZE",
               _mixed_line_box([("FONT ", "Helvetica", 18),
                                ("SIZE", "Helvetica", 26)], 60, 700))
    ]
    add(7, "font-size-changes", "font-size changes", font_size_blocks,
        annotations=_explicit_space_annotations(font_size_blocks))
    split = "SPLIT"
    add(8, "separate-tj-td", "separate Tj and Td operations", [
        _block("b1", 1, "single", split,
               _line_box(split, 60, 700, size=20,
                         extra_width=(0.12 * 20) * (len(split) - 1)))
    ])
    nested_blocks = [
        _block("b1", 1, "single", "NESTED FORM",
               _line_box("NESTED FORM", 60, 700))
    ]
    add(9, "nested-forms", "nested Form XObjects", nested_blocks,
        annotations=_explicit_space_annotations(nested_blocks))
    scaled_box = _transform_box(
        _line_box("SCALED TEXT", 35, 280), SCALE
    )
    scaled_blocks = [
        _block("b1", 1, "single", "SCALED TEXT", scaled_box)
    ]
    add(10, "scaling", "scaled text", scaled_blocks,
        annotations=_explicit_space_annotations(scaled_blocks))
    rotated_box = _transform_box(_line_box("ROTATED TEXT", 0, 0), ROTATION)
    rotated_blocks = [
        _block("b1", 1, "single", "ROTATED TEXT", rotated_box)
    ]
    add(11, "rotation", "rotated text and page", rotated_blocks, rotation=90,
        annotations=_explicit_space_annotations(rotated_blocks))
    sheared_box = _transform_box(_line_box("SHEARED TEXT", 20, 40), SHEAR)
    sheared_blocks = [
        _block("b1", 1, "single", "SHEARED TEXT", sheared_box)
    ]
    add(12, "shear", "sheared text", sheared_blocks,
        annotations=_explicit_space_annotations(sheared_blocks))
    column_blocks = [
        _block("b1", 1, "left", "LEFT COLUMN",
               _line_box("LEFT COLUMN", 60, 700), "column"),
        _block("b2", 2, "right", "RIGHT COLUMN",
               _line_box("RIGHT COLUMN", 330, 700))
    ]
    add(13, "multiple-columns", "multiple columns", column_blocks,
        annotations=_explicit_space_annotations(column_blocks))
    line_blocks = [
        _block("b1", 1, "single", "FIRST LINE",
               _line_box("FIRST LINE", 60, 700), "line"),
        _block("b2", 2, "single", "SECOND LINE",
               _line_box("SECOND LINE", 60, 670))
    ]
    add(14, "line-breaks", "line breaks", line_blocks,
        annotations=_explicit_space_annotations(line_blocks))
    char_space = 1.25
    char_space_blocks = [
        _block("b1", 1, "single", "CHAR SPACE",
               _line_box("CHAR SPACE", 60, 700,
                         extra_width=char_space * (len("CHAR SPACE") - 1)))
    ]
    add(15, "character-spacing", "character spacing Tc", char_space_blocks,
        annotations=_explicit_space_annotations(char_space_blocks))
    word_space = 4
    word_space_blocks = [
        _block("b1", 1, "single", "WORD SPACE",
               _line_box("WORD SPACE", 60, 700, extra_width=word_space))
    ]
    add(16, "word-spacing", "word spacing Tw", word_space_blocks,
        annotations=_explicit_space_annotations(word_space_blocks))
    horizontal_blocks = [
        _block("b1", 1, "single", "HORIZONTAL SCALE",
               _line_box("HORIZONTAL SCALE", 60, 700,
                         horizontal_scale=0.8))
    ]
    add(17, "horizontal-scaling", "horizontal scaling Tz", horizontal_blocks,
        annotations=_explicit_space_annotations(horizontal_blocks))
    for suffix, variant, status in (
        ("tounicode-valid", "valid", "valid"),
        ("tounicode-missing", "missing", "missing"),
        ("tounicode-malformed", "malformed", "malformed"),
    ):
        unicode_blocks = [
            _block("b1", 1, "single", "MAP A A",
                   _line_box("MAP A A", 60, 700))
        ]
        add(18, suffix, "ToUnicode map variants", unicode_blocks,
            variant=variant, to_unicode=variant,
            annotations=_explicit_space_annotations(
                unicode_blocks,
                "ToUnicode" if variant == "valid" else "WinAnsiEncoding",
                status,
            ))
    return specs


def _draw_positioned(
    c: canvas.Canvas,
    text: str,
    x: float,
    y: float,
    *,
    font: str = "Helvetica",
    size: float = 20,
    gap_after: dict[int, float] | None = None,
) -> None:
    gap_after = gap_after or {}
    obj = c.beginText(x, y)
    obj.setFont(font, size)
    for index, character in enumerate(text):
        obj.textOut(character)
        if index < len(text) - 1:
            advance = pdfmetrics.stringWidth(character, font, size)
            obj.moveCursor(advance + gap_after.get(index, 0), 0)
    c.drawText(obj)


def _draw_fixture(c: canvas.Canvas, spec: dict[str, Any]) -> None:
    key = spec["document_id"]
    if key.endswith("01-ordinary-text"):
        c.setFont("Helvetica", 18)
        c.drawString(60, 700, "Ordinary words have normal spacing.")
    elif key.endswith("02-tracked-heading"):
        _draw_positioned(c, "POOJITHA", 60, 700, size=24,
                         gap_after={i: 0.14 * 24 for i in range(7)})
    elif key.endswith("03-explicit-unicode-space"):
        c.setFont("Helvetica", 18)
        c.drawString(60, 700, "CANVA TEXT")
    elif key.endswith("04-geometry-word-boundary"):
        space_width = pdfmetrics.stringWidth(" ", "Helvetica", 20)
        _draw_positioned(c, "TWOWORDS", 60, 700, size=20,
                         gap_after={2: space_width})
    elif key.endswith("05-large-within-word-gap"):
        _draw_positioned(c, "INFORMATION", 60, 700, size=20,
                         gap_after={4: 0.60 * 20})
    elif key.endswith("06-font-changes"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 20)
        obj.textOut("FONT ")
        obj.setFont("Times-Roman", 20)
        obj.textOut("CHANGES")
        c.drawText(obj)
    elif key.endswith("07-font-size-changes"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 18)
        obj.textOut("FONT ")
        obj.setFont("Helvetica", 26)
        obj.textOut("SIZE")
        c.drawText(obj)
    elif key.endswith("08-separate-tj-td"):
        _draw_positioned(c, "SPLIT", 60, 700, size=20,
                         gap_after={i: 0.12 * 20 for i in range(4)})
    elif key.endswith("09-nested-forms"):
        c.beginForm("inner", 0, 0, PAGE_WIDTH, PAGE_HEIGHT)
        c.setFont("Helvetica", 18)
        c.drawString(60, 700, "NESTED FORM")
        c.endForm()
        c.beginForm("outer", 0, 0, PAGE_WIDTH, PAGE_HEIGHT)
        c.doForm("inner")
        c.endForm()
        c.doForm("outer")
    elif key.endswith("10-scaling"):
        c.saveState()
        c.transform(*SCALE)
        c.setFont("Helvetica", 18)
        c.drawString(35, 280, "SCALED TEXT")
        c.restoreState()
    elif key.endswith("11-rotation"):
        c.setPageRotation(90)
        c.saveState()
        c.transform(*ROTATION)
        c.setFont("Helvetica", 18)
        c.drawString(0, 0, "ROTATED TEXT")
        c.restoreState()
    elif key.endswith("12-shear"):
        c.saveState()
        c.transform(*SHEAR)
        c.setFont("Helvetica", 18)
        c.drawString(20, 40, "SHEARED TEXT")
        c.restoreState()
    elif key.endswith("13-multiple-columns"):
        c.setFont("Helvetica", 18)
        c.drawString(60, 700, "LEFT COLUMN")
        c.drawString(330, 700, "RIGHT COLUMN")
    elif key.endswith("14-line-breaks"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 18, leading=30)
        obj.textLine("FIRST LINE")
        obj.textLine("SECOND LINE")
        c.drawText(obj)
    elif key.endswith("15-character-spacing"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 18)
        obj.setCharSpace(1.25)
        obj.textOut("CHAR SPACE")
        c.drawText(obj)
    elif key.endswith("16-word-spacing"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 18)
        obj.setWordSpace(4)
        obj.textOut("WORD SPACE")
        c.drawText(obj)
    elif key.endswith("17-horizontal-scaling"):
        obj = c.beginText(60, 700)
        obj.setFont("Helvetica", 18)
        obj.setHorizScale(80)
        obj.textOut("HORIZONTAL SCALE")
        c.drawText(obj)
    elif key.endswith("18-tounicode-valid") or key.endswith("18-tounicode-missing") or key.endswith("18-tounicode-malformed"):
        c.setFont("Helvetica", 18)
        c.drawString(60, 700, "MAP A A")
    else:
        raise ValueError(f"No drawing implementation for {key}")


def _render_pdf(path: Path, spec: dict[str, Any]) -> None:
    c = canvas.Canvas(
        str(path),
        pagesize=letter,
        invariant=1,
        pageCompression=0,
        verbosity=0,
    )
    c.setTitle(spec["document_id"])
    c.setAuthor("PDF benchmark synthetic fixture")
    c.setSubject(spec["case_name"])
    _draw_fixture(c, spec)
    c.showPage()
    c.save()
    if spec["to_unicode"] in ("valid", "malformed"):
        _add_to_unicode(path, spec["to_unicode"])


def _add_to_unicode(path: Path, mode: str) -> None:
    reader = PdfReader(str(path))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    font_refs = writer.pages[0]["/Resources"].get_object()["/Font"].get_object()
    targets = [
        reference.get_object()
        for reference in font_refs.values()
        if str(reference.get_object().get("/BaseFont", "")).endswith("Helvetica")
    ]
    if len(targets) != 1:
        raise RuntimeError(f"Expected one Helvetica font resource in {path.name}")
    stream = DecodedStreamObject()
    stream.set_data(VALID_CMAP if mode == "valid" else b"not a valid ToUnicode CMap")
    targets[0][NameObject("/ToUnicode")] = writer._add_object(stream)
    with tempfile.TemporaryDirectory(prefix="pdf-map-", dir=path.parent) as temp_dir:
        output = Path(temp_dir) / path.name
        with output.open("wb") as file:
            writer.write(file)
        os.replace(output, path)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _gold_record(spec: dict[str, Any], digest: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "document_id": spec["document_id"],
        "pdf_sha256": digest,
        "pages": [{
            "page_number": 1,
            "rotation_degrees": spec["rotation_degrees"],
            "user_unit": 1,
            "media_box_pt": PAGE_BOX,
            "crop_box_pt": PAGE_BOX,
            "blocks": spec["blocks"],
        }],
        "source_annotations": spec["source_annotations"],
        "verification": {
            "status": "synthetic_spec",
            "method": "static fixture text authored independently of PDF extraction",
            "reviewers": [],
            "notes": "Render and visually inspect before using for accuracy claims."
        },
    }


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def _manifest_record(spec: dict[str, Any], digest: str) -> dict[str, Any]:
    return {
        "record_type": "fixture",
        "document_id": spec["document_id"],
        "case_number": spec["case_number"],
        "case_name": spec["case_name"],
        "variant": spec["variant"],
        "status": "generated",
        "pdf": f"pdfs/synthetic/v1/{spec['filename']}",
        "pdf_sha256": digest,
        "gold": f"gold/{spec['document_id']}.json",
    }


def _read_manifest() -> dict[str, dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    if not MANIFEST_PATH.exists():
        return records
    for line_number, line in enumerate(MANIFEST_PATH.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        record = json.loads(line)
        if record.get("record_type") == "unsupported":
            records[record["document_id"]] = record
            continue
        records[record["document_id"]] = record
    return records


def _write_fixture(spec: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    GOLD_DIR.mkdir(parents=True, exist_ok=True)
    pdf_path = PDF_DIR / spec["filename"]
    _render_pdf(pdf_path, spec)
    digest = _sha256(pdf_path)
    gold_path = GOLD_DIR / f"{spec['document_id']}.json"
    gold_path.write_bytes(_json_bytes(_gold_record(spec, digest)))
    return digest, _manifest_record(spec, digest)


def _write_manifest(records: list[dict[str, Any]]) -> None:
    MANIFEST_PATH.write_text(
        "".join(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
                for record in records),
        encoding="utf-8",
        newline="\n",
    )


def generate() -> None:
    records = []
    for spec in fixture_specs():
        digest, record = _write_fixture(spec)
        records.append(record)
        print(f"generated {spec['document_id']} {digest}")
    _write_manifest(records)
    print(f"wrote {len(records)} fixture PDFs and gold records")


def check() -> None:
    records = _read_manifest()
    specs = fixture_specs()
    expected_ids = {spec["document_id"] for spec in specs}
    if set(records) != expected_ids:
        missing = sorted(expected_ids - set(records))
        extra = sorted(set(records) - expected_ids)
        raise RuntimeError(f"Manifest IDs differ; missing={missing}, extra={extra}")
    with tempfile.TemporaryDirectory(prefix="pdf-benchmark-check-") as temp_dir:
        temp_root = Path(temp_dir)
        for spec in specs:
            temp_pdf = temp_root / spec["filename"]
            _render_pdf(temp_pdf, spec)
            digest = _sha256(temp_pdf)
            manifest = records[spec["document_id"]]
            if digest != manifest.get("pdf_sha256"):
                raise RuntimeError(
                    f"PDF hash mismatch for {spec['document_id']}: "
                    f"{digest} != {manifest.get('pdf_sha256')}"
                )
            gold_path = GOLD_DIR / f"{spec['document_id']}.json"
            expected_gold = _gold_record(spec, digest)
            if not gold_path.exists() or json.loads(gold_path.read_text(encoding="utf-8")) != expected_gold:
                raise RuntimeError(f"Gold record mismatch for {spec['document_id']}")
            if manifest != _manifest_record(spec, digest):
                raise RuntimeError(f"Manifest record mismatch for {spec['document_id']}")
    print(f"verified {len(specs)} deterministic fixture PDFs, gold records, and manifest rows")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="regenerate in temporary storage and verify existing hashes")
    args = parser.parse_args()
    if reportlab.Version != EXPECTED_REPORTLAB or pypdf.__version__ != EXPECTED_PYPDF:
        raise SystemExit(
            f"Expected ReportLab {EXPECTED_REPORTLAB} and pypdf {EXPECTED_PYPDF}; "
            f"found ReportLab {reportlab.Version} and pypdf {pypdf.__version__}."
        )
    check() if args.check else generate()


if __name__ == "__main__":
    main()

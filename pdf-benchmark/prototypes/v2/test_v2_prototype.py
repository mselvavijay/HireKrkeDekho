"""Isolated tests for Stage 1B.2D Geometry Reconstruction Prototype V2."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)
from reportlab.pdfbase import pdfmetrics

V2_DIR = Path(__file__).resolve().parent
BENCHMARK_PROTOTYPES_PARENT = V2_DIR.parent.parent
if str(BENCHMARK_PROTOTYPES_PARENT) not in sys.path:
    sys.path.insert(0, str(BENCHMARK_PROTOTYPES_PARENT))

from prototypes.v2 import (  # noqa: E402
    load_calibration,
    reconstruct_page,
    reconstruct_pdf,
)
from prototypes.v2._pypdf_adapter import (  # noqa: E402
    EXPECTED_PYPDF_VERSION,
    codecs_available,
    pypdf_version,
)
from prototypes.v2.cmap_fonts import parse_tounicode_cmap  # noqa: E402

DEV_FIXTURES_DIR = V2_DIR / "dev-fixtures"
DEV_PDFS_DIR = DEV_FIXTURES_DIR / "pdfs"
DEV_GOLD_DIR = DEV_FIXTURES_DIR / "gold"


def _helvetica_widths() -> list[int]:
    return [int(round(pdfmetrics.stringWidth(chr(code), "Helvetica", 1000))) for code in range(32, 127)]


def _basic_tounicode() -> bytes:
    mappings = [f"<{c:02X}><{c:04X}>" for c in range(32, 127)]
    return (
        "/CIDInit /ProcSet findresource begin\n"
        "12 dict begin\nbegincmap\n"
        "/CMapType 2 def\n"
        "1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
        f"{len(mappings)} beginbfchar\n"
        + "\n".join(mappings)
        + "\nendbfchar\nendcmap\nend\nend\n"
    ).encode("ascii")


def _make_simple_pdf(
    content: bytes | list[bytes],
    *,
    tounicode_data: bytes | None = None,
    include_tounicode: bool = True,
    include_widths: bool = True,
    encoding: Any = None,
    extra_resources: dict[str, Any] | None = None,
    with_contents: bool = True,
    base_font: str = "/Helvetica",
    subtype: str = "/Type1",
) -> PdfReader:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject(subtype),
            NameObject("/BaseFont"): NameObject(base_font),
            NameObject("/Encoding"): encoding if encoding is not None else NameObject("/WinAnsiEncoding"),
        }
    )
    if include_widths:
        font_dict[NameObject("/FirstChar")] = NumberObject(32)
        font_dict[NameObject("/LastChar")] = NumberObject(126)
        font_dict[NameObject("/Widths")] = ArrayObject([NumberObject(w) for w in _helvetica_widths()])
    if include_tounicode:
        cmap = DecodedStreamObject()
        cmap.set_data(tounicode_data if tounicode_data is not None else _basic_tounicode())
        font_dict[NameObject("/ToUnicode")] = writer._add_object(cmap)

    resources = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font_dict)})
        }
    )
    if extra_resources:
        for key, val in extra_resources.items():
            resources[NameObject(key)] = val
    page[NameObject("/Resources")] = resources

    if with_contents:
        if isinstance(content, list):
            refs = []
            for chunk in content:
                s = DecodedStreamObject()
                s.set_data(chunk)
                refs.append(writer._add_object(s))
            page[NameObject("/Contents")] = ArrayObject(refs)
        else:
            stream = DecodedStreamObject()
            stream.set_data(content)
            page[NameObject("/Contents")] = writer._add_object(stream)

    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf, strict=True)


def _make_type0_pdf(
    content: bytes,
    *,
    cmap_bytes: bytes | None = None,
    include_tounicode: bool = True,
    encoding_name: str = "/Identity-H",
    w_array: list[Any] | None = None,
    dw: int = 500,
) -> PdfReader:
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)

    cid_font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/CIDFontType2"),
            NameObject("/BaseFont"): NameObject("/TestCID"),
            NameObject("/DW"): NumberObject(dw),
            NameObject("/W"): ArrayObject(
                w_array
                if w_array is not None
                else [
                    NumberObject(1),
                    ArrayObject([NumberObject(667), NumberObject(667), NumberObject(278)]),
                    NumberObject(4),
                    NumberObject(4),
                    NumberObject(722),
                ]
            ),
        }
    )
    type0 = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type0"),
            NameObject("/BaseFont"): NameObject("/TestCID"),
            NameObject("/Encoding"): NameObject(encoding_name),
            NameObject("/DescendantFonts"): ArrayObject([writer._add_object(cid_font)]),
        }
    )
    if include_tounicode:
        cmap = DecodedStreamObject()
        cmap.set_data(
            cmap_bytes
            if cmap_bytes is not None
            else (
                b"/CIDInit /ProcSet findresource begin\nbegincmap\n"
                b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
                b"4 beginbfchar\n<0001><0041>\n<0002><0042>\n<0003><0020>\n<0004><0043>\nendbfchar\n"
                b"endcmap\nend\n"
            )
        )
        type0[NameObject("/ToUnicode")] = writer._add_object(cmap)

    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(type0)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)

    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf, strict=True)


class DevFixtureTests(unittest.TestCase):
    def test_adapter_pypdf_version_and_codecs(self) -> None:
        self.assertEqual(pypdf_version(), EXPECTED_PYPDF_VERSION)
        ok, err = codecs_available()
        self.assertTrue(ok, msg=f"Private pypdf codecs failed to load: {err}")

    def test_all_six_dev_fixtures(self) -> None:
        cases = [
            ("dev-v2-01-geometry-positive", "TWO WORDS", "TWO WORDS", "ambiguous_fallback", "ambiguous_near_space_gap", 0, 0),
            ("dev-v2-02-large-internal-negative", "INFOR MATION", "INFORMATION", "reconstructed", None, 0, 0),
            ("dev-v2-03-near-space-ambiguity-nowhere", "NOW HERE", "NOW HERE", "ambiguous_fallback", "ambiguous_near_space_gap", 0, 0),
            ("dev-v2-03-near-space-ambiguity-now-here", "NOW HERE", "NOW HERE", "ambiguous_fallback", "ambiguous_near_space_gap", 0, 0),
            ("dev-v2-04-tracked-heading", "P O O J I T H A", "POOJITHA", "reconstructed", None, 0, 0),
            ("dev-v2-05-tj-signed-adjustments", "A B CD", "A B CD", "reconstructed", None, 1, 1),
        ]
        for doc_id, exp_base, exp_proto, exp_dec, exp_reason, exp_explicit, exp_geom in cases:
            with self.subTest(doc_id=doc_id):
                pdf_path = DEV_PDFS_DIR / f"{doc_id}.pdf"
                gold = json.loads((DEV_GOLD_DIR / f"{doc_id}.json").read_text(encoding="utf-8"))
                res = reconstruct_pdf(pdf_path)
                page = res.pages[0]
                self.assertEqual(res.baseline_text, exp_base)
                self.assertEqual(res.text, exp_proto)
                self.assertEqual(page.decision, exp_dec)
                self.assertEqual(page.fallback_reason, exp_reason)
                self.assertEqual(page.explicit_spaces_preserved, exp_explicit)
                self.assertEqual(page.geometry_spaces_inserted, exp_geom)

                gold_origins = gold["pages"][0]["blocks"][0]["source_glyph_origins_pt"]
                self.assertEqual(len(page.glyphs), len(gold_origins))
                for glyph, expected in zip(page.glyphs, gold_origins):
                    self.assertEqual(glyph.unicode_text, expected["character"])
                    self.assertEqual(f"{glyph.source_code:02X}", expected["source_code_hex"])
                    self.assertAlmostEqual(glyph.origin_pt[0], expected["origin_pt"][0], places=3)
                    self.assertAlmostEqual(glyph.origin_pt[1], expected["origin_pt"][1], places=3)

    def test_ambiguity_pair_produces_identical_outputs_and_decisions(self) -> None:
        nowhere_pdf = DEV_PDFS_DIR / "dev-v2-03-near-space-ambiguity-nowhere.pdf"
        now_here_pdf = DEV_PDFS_DIR / "dev-v2-03-near-space-ambiguity-now-here.pdf"
        self.assertEqual(nowhere_pdf.read_bytes(), now_here_pdf.read_bytes())

        res_a = reconstruct_pdf(nowhere_pdf)
        res_b = reconstruct_pdf(now_here_pdf)
        self.assertEqual(res_a.text, res_b.text)
        self.assertEqual(res_a.pages[0].decision, res_b.pages[0].decision)
        self.assertEqual(res_a.pages[0].fallback_reason, res_b.pages[0].fallback_reason)
        self.assertEqual(res_a.pages[0].boundary_decisions, res_b.pages[0].boundary_decisions)
        self.assertEqual(res_a.pages[0].decision, "ambiguous_fallback")


class DecisionTaxonomyTests(unittest.TestCase):
    def test_unchanged_for_blank_and_ordinary_pages(self) -> None:
        r_blank = _make_simple_pdf(b"", with_contents=False)
        p_blank = reconstruct_page(r_blank.pages[0], r_blank)
        self.assertEqual(p_blank.decision, "unchanged")
        self.assertEqual(p_blank.text, "")
        self.assertIsNone(p_blank.fallback_reason)

        r_plain = _make_simple_pdf(b"BT /F1 12 Tf 1 0 0 1 72 700 Tm (HELLO WORLD) Tj ET")
        p_plain = reconstruct_pdf(r_plain).pages[0]
        self.assertEqual(p_plain.decision, "unchanged")
        self.assertEqual(p_plain.text, p_plain.baseline_text)
        self.assertEqual(p_plain.text, "HELLO WORLD")

    def test_no_calibration_returns_baseline_without_claiming_reconstruction(self) -> None:
        reader = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (INFOR) Tj 74.22 0 Td (MATION) Tj ET"
        )
        res = reconstruct_pdf(reader, calibration=None)
        page = res.pages[0]
        self.assertEqual(page.decision, "no_calibration")
        self.assertEqual(page.fallback_reason, "missing_calibration")
        self.assertEqual(page.text, page.baseline_text)
        self.assertEqual(page.geometry_spaces_inserted, 0)

        with tempfile.TemporaryDirectory() as tmpdir:
            cal, err = load_calibration(Path(tmpdir) / "nonexistent.json")
            self.assertIsNone(cal)
            self.assertEqual(err, "missing_calibration_config")

            bad_cfg = Path(tmpdir) / "bad.json"
            bad_cfg.write_text('{"calibration_id": "bad"}', encoding="utf-8")
            cal2, err2 = load_calibration(bad_cfg)
            self.assertIsNone(cal2)
            self.assertEqual(err2, "invalid_calibration_config")

    def test_conservative_ambiguous_fallback_never_leaks_partial_reconstruction(self) -> None:
        # Line 1: tracked heading POOJITHA; Line 2: ambiguous NOW + 5.56pt Td + HERE.
        # Conservative page-level fallback must return complete baseline_text, never partial edits.
        reader = _make_simple_pdf(
            b"BT /F1 24 Tf 1 0 0 1 72 700 Tm "
            b"(P) Tj 19.368 0 Td (O) Tj 22.032 0 Td (O) Tj 22.032 0 Td (J) Tj "
            b"15.360 0 Td (I) Tj 10.032 0 Td (T) Tj 18.024 0 Td (H) Tj 20.688 0 Td (A) Tj ET "
            b"BT /F1 20 Tf 1 0 0 1 72 660 Tm (NOW) Tj 54.44 0 Td (HERE) Tj ET"
        )
        res = reconstruct_pdf(reader)
        page = res.pages[0]
        self.assertEqual(page.decision, "ambiguous_fallback")
        self.assertEqual(page.fallback_reason, "ambiguous_near_space_gap")
        self.assertEqual(page.text, page.baseline_text)
        self.assertEqual(page.geometry_spaces_inserted, 0)


class Fix1MalformedStreamSafetyTests(unittest.TestCase):
    def test_malformed_tc_and_tm_operands_fallback_safely(self) -> None:
        r_tc = _make_simple_pdf(b"BT /F1 20 Tf Tc (AB) Tj ET")
        p_tc = reconstruct_pdf(r_tc).pages[0]
        self.assertEqual(p_tc.decision, "unsupported_fallback")
        self.assertEqual(p_tc.fallback_reason, "malformed_tc_operands")
        self.assertEqual(p_tc.text, p_tc.baseline_text)
        self.assertEqual(p_tc.text, "AB")

        r_tm = _make_simple_pdf(b"BT /F1 20 Tf 1 0 0 1 /bad 700 Tm (AB) Tj ET")
        p_tm = reconstruct_pdf(r_tm).pages[0]
        self.assertEqual(p_tm.decision, "unsupported_fallback")
        self.assertEqual(p_tm.fallback_reason, "malformed_tm_operands")
        self.assertEqual(p_tm.text, p_tm.baseline_text)
        self.assertEqual(p_tm.text, "AB")

    def test_extra_operands_non_numeric_td_and_invalid_resources_fallback(self) -> None:
        r_extra = _make_simple_pdf(b"q BT /F1 20 Tf (AB) Tj ET 1 Q")
        p_extra = reconstruct_pdf(r_extra).pages[0]
        self.assertEqual(p_extra.decision, "unsupported_fallback")
        self.assertEqual(p_extra.fallback_reason, "malformed_q_restore_operands")
        self.assertEqual(p_extra.text, p_extra.baseline_text)

        r_td = _make_simple_pdf(b"BT /F1 20 Tf (A) Tj /x 0 Td (B) Tj ET")
        p_td = reconstruct_pdf(r_td).pages[0]
        self.assertEqual(p_td.decision, "unsupported_fallback")
        self.assertEqual(p_td.fallback_reason, "malformed_td_operands")

        # Invalid /Font resource entry (not a dictionary)
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): NumberObject(42)})
        s = DecodedStreamObject()
        s.set_data(b"BT /F1 20 Tf (AB) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(s)
        buf = io.BytesIO()
        writer.write(buf)
        buf.seek(0)
        p_res = reconstruct_pdf(PdfReader(buf, strict=True)).pages[0]
        self.assertEqual(p_res.decision, "unsupported_fallback")
        self.assertEqual(p_res.fallback_reason, "invalid_font_resource_dictionary")

    def test_truncated_and_corrupt_content_stream_parse_failures(self) -> None:
        r_trunc = _make_simple_pdf(b"BT /F1 20 Tf (AB")
        p_trunc = reconstruct_pdf(r_trunc).pages[0]
        self.assertEqual(p_trunc.decision, "unsupported_fallback")
        self.assertTrue(p_trunc.fallback_reason is not None and p_trunc.fallback_reason.startswith("malformed_content_stream:"))
        self.assertFalse(p_trunc.baseline_available)
        self.assertEqual(p_trunc.text, "")

        r_arr = _make_simple_pdf(b"BT /F1 20 Tf [(A) -278 TJ ET")
        p_arr = reconstruct_pdf(r_arr).pages[0]
        self.assertEqual(p_arr.decision, "unsupported_fallback")
        self.assertTrue(p_arr.fallback_reason is not None and p_arr.fallback_reason.startswith("malformed_content_stream:"))
        self.assertFalse(p_arr.baseline_available)
        self.assertEqual(p_arr.text, "")


class Fix2TwHandlingTests(unittest.TestCase):
    def test_simple_font_tw_does_not_inflate_tj_reference_space(self) -> None:
        # Audit example: 20 Tw must NOT inflate reference space denominator for TJ -278.
        reader = _make_simple_pdf(
            b"BT /F1 20 Tf 20 Tw 1 0 0 1 72 700 Tm [(A) -278 (B)] TJ ET"
        )
        res = reconstruct_pdf(reader)
        page = res.pages[0]
        self.assertEqual(res.text, "A B")
        self.assertEqual(page.decision, "reconstructed")
        self.assertEqual(page.geometry_spaces_inserted, 1)
        self.assertEqual(page.boundary_decisions[0].reason, "tj_space_adjustment")

    def test_simple_font_tw_does_not_affect_td_tracked_or_ambiguous_classification(self) -> None:
        # With 20 Tw, a 3.36 pt tracked Td gap remains subspace (0.5036 * 6.672) -> POOJITHA-style no space
        r_tracked = _make_simple_pdf(
            b"BT /F1 24 Tf 20 Tw 1 0 0 1 72 700 Tm (P) Tj 19.368 0 Td (O) Tj ET"
        )
        p_tracked = reconstruct_pdf(r_tracked).pages[0]
        self.assertEqual(p_tracked.text, "PO")
        self.assertEqual(p_tracked.decision, "reconstructed")
        self.assertEqual(p_tracked.boundary_decisions[0].reason, "tracked_or_subspace_gap")

        # With 20 Tw, a 5.56 pt near-space Td gap remains ambiguous_fallback
        r_amb = _make_simple_pdf(
            b"BT /F1 20 Tf 20 Tw 1 0 0 1 72 700 Tm (NOW) Tj 54.44 0 Td (HERE) Tj ET"
        )
        p_amb = reconstruct_pdf(r_amb).pages[0]
        self.assertEqual(p_amb.decision, "ambiguous_fallback")
        self.assertEqual(p_amb.text, p_amb.baseline_text)

    def test_simple_font_explicit_0x20_applies_tw_to_glyph_advance(self) -> None:
        reader_tw = _make_simple_pdf(b"BT /F1 20 Tf 5 Tw 1 0 0 1 72 700 Tm (A B) Tj ET")
        res_tw = reconstruct_pdf(reader_tw)
        self.assertEqual(res_tw.text, "A B")
        self.assertEqual(res_tw.pages[0].explicit_spaces_preserved, 1)
        # B origin = 72 + 13.34 (A) + 5.56 (space) + 5.0 (Tw) = 95.90
        self.assertAlmostEqual(res_tw.pages[0].glyphs[2].origin_pt[0], 95.90, places=2)

    def test_type0_positive_and_negative_tw_ignored_for_glyphs_and_tj(self) -> None:
        # Type0 font with 20 Tw: <0003> maps to U+0020 (and even CID 0x0020 would be composite),
        # so Tw MUST NOT apply to <0003> advance AND MUST NOT inflate TJ -278 denominator.
        r_pos = _make_type0_pdf(
            b"BT /F1 20 Tf 20 Tw 1 0 0 1 72 700 Tm [<0001> -278 <000200030004>] TJ ET"
        )
        p_pos = reconstruct_pdf(r_pos).pages[0]
        self.assertEqual(p_pos.text, "A B C")
        self.assertEqual(p_pos.decision, "reconstructed")
        self.assertEqual(p_pos.geometry_spaces_inserted, 1)
        self.assertEqual(p_pos.explicit_spaces_preserved, 1)
        # C origin = 72 + 13.34 (A) + 5.56 (-278) + 13.34 (B) + 5.56 (<0003>, no +20 Tw) = 109.80
        self.assertAlmostEqual(p_pos.glyphs[3].origin_pt[0], 109.80, places=2)

        # Negative Tw on Type0 must not corrupt space_pt or trigger non_positive_effective_space_width
        r_neg = _make_type0_pdf(
            b"BT /F1 20 Tf -20 Tw 1 0 0 1 72 700 Tm [<0001> -278 <000200030004>] TJ ET"
        )
        p_neg = reconstruct_pdf(r_neg).pages[0]
        self.assertEqual(p_neg.text, "A B C")
        self.assertEqual(p_neg.decision, "reconstructed")
        self.assertAlmostEqual(p_neg.glyphs[3].origin_pt[0], 109.80, places=2)


class GeometryAndCoverageTests(unittest.TestCase):
    def test_tj_signed_adjustments_and_tc_tz_tracking(self) -> None:
        r_pos = _make_simple_pdf(b"BT /F1 20 Tf 1 0 0 1 72 700 Tm [(AB) 278 (CD)] TJ ET")
        self.assertEqual(reconstruct_pdf(r_pos).text, "ABCD")

        r_large = _make_simple_pdf(b"BT /F1 20 Tf 1 0 0 1 72 700 Tm [(INFOR) -600 (MATION)] TJ ET")
        p_large = reconstruct_pdf(r_large).pages[0]
        self.assertEqual(p_large.text, "INFORMATION")
        self.assertEqual(p_large.boundary_decisions[0].reason, "disabled_large_tj_gap")

        r_tc = _make_simple_pdf(b"BT /F1 20 Tf 3 Tc 1 0 0 1 72 700 Tm (AB) Tj 36.04 0 Td (C) Tj ET")
        p_tc = reconstruct_pdf(r_tc).pages[0]
        self.assertEqual(p_tc.text, "ABC")
        self.assertAlmostEqual(p_tc.glyphs[2].origin_pt[0], 108.04, places=2)

        r_tz = _make_simple_pdf(b"BT /F1 20 Tf 50 Tz 1 0 0 1 72 700 Tm (A) Tj 12.67 0 Td (B) Tj ET")
        self.assertEqual(reconstruct_pdf(r_tz).text, "AB")

    def test_non_commuting_ctm_form_matrix_and_tm_composition(self) -> None:
        # CTM = [2, 0, 0, 2, 100, 50]; Form /Matrix = [1, 0, 0, 1, 10, 20]; Tm = [1, 0, 0, 1, 5, 0].
        # Row-vector composition: Tm * (FormMatrix * CTM) -> translation (5*2 + 10*2 + 100, 20*2 + 50) = (130, 90).
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)
        cmap = DecodedStreamObject()
        cmap.set_data(_basic_tounicode())
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
                NameObject("/FirstChar"): NumberObject(32),
                NameObject("/LastChar"): NumberObject(126),
                NameObject("/Widths"): ArrayObject([NumberObject(w) for w in _helvetica_widths()]),
                NameObject("/ToUnicode"): writer._add_object(cmap),
            }
        )
        font_ref = writer._add_object(font_dict)

        form = DecodedStreamObject()
        form[NameObject("/Type")] = NameObject("/XObject")
        form[NameObject("/Subtype")] = NameObject("/Form")
        form[NameObject("/BBox")] = ArrayObject([NumberObject(0), NumberObject(0), NumberObject(200), NumberObject(100)])
        form[NameObject("/Matrix")] = ArrayObject(
            [NumberObject(1), NumberObject(0), NumberObject(0), NumberObject(1), NumberObject(10), NumberObject(20)]
        )
        form.set_data(b"BT /F1 10 Tf 1 0 0 1 5 0 Tm (A) Tj ET")
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
                NameObject("/XObject"): DictionaryObject({NameObject("/Fm1"): writer._add_object(form)}),
            }
        )
        stream = DecodedStreamObject()
        stream.set_data(b"q 2 0 0 2 100 50 cm /Fm1 Do Q")
        page[NameObject("/Contents")] = writer._add_object(stream)

        buf = io.BytesIO()
        writer.write(buf)
        buf.seek(0)
        res = reconstruct_pdf(PdfReader(buf, strict=True))
        g = res.pages[0].glyphs[0]
        self.assertEqual(res.text, "A")
        self.assertAlmostEqual(g.origin_pt[0], 130.0, places=3)
        self.assertAlmostEqual(g.origin_pt[1], 90.0, places=3)
        self.assertAlmostEqual(g.font_size_pt, 20.0, places=3)

    def test_q_and_cap_q_restore_ctm_and_text_state(self) -> None:
        # Inside q...Q: scale CTM by 2, change Tc=5, Tw=10, Tz=50, Tf=10.
        # After Q: CTM=I, Tc=0, Tw=0, Tz=100, Tf=20 must all be restored.
        reader = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (A) Tj ET "
            b"q 2 0 0 2 0 0 cm 5 Tc 10 Tw 50 Tz /F1 10 Tf "
            b"BT 1 0 0 1 36 330 Tm (B) Tj ET Q "
            b"BT 1 0 0 1 72 620 Tm (C D) Tj ET"
        )
        res = reconstruct_pdf(reader)
        self.assertEqual(res.text, "A\nB\nC D")
        glyphs = res.pages[0].glyphs
        # 'C' at (72, 620) with restored font_size 20 -> ' ' at 72 + 14.44 = 86.44, 'D' at 86.44 + 5.56 = 92.00
        c_glyph, sp_glyph, d_glyph = glyphs[2], glyphs[3], glyphs[4]
        self.assertEqual((c_glyph.unicode_text, sp_glyph.unicode_text, d_glyph.unicode_text), ("C", " ", "D"))
        self.assertAlmostEqual(c_glyph.font_size_pt, 20.0, places=3)
        self.assertAlmostEqual(d_glyph.origin_pt[0], 92.00, places=2)

    def test_form_xobject_resource_override_and_inheritance(self) -> None:
        writer = PdfWriter()
        page = writer.add_blank_page(width=612, height=792)

        cmap_outer = DecodedStreamObject()
        cmap_outer.set_data(_basic_tounicode())
        font_outer = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
                NameObject("/FirstChar"): NumberObject(32),
                NameObject("/LastChar"): NumberObject(126),
                NameObject("/Widths"): ArrayObject([NumberObject(w) for w in _helvetica_widths()]),
                NameObject("/ToUnicode"): writer._add_object(cmap_outer),
            }
        )
        cmap_inner = DecodedStreamObject()
        cmap_inner.set_data(
            b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            b"2 beginbfchar\n<20><0020>\n<41><0058>\nendbfchar\nendcmap\n"
        )
        font_inner = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
                NameObject("/Encoding"): NameObject("/WinAnsiEncoding"),
                NameObject("/FirstChar"): NumberObject(32),
                NameObject("/LastChar"): NumberObject(126),
                NameObject("/Widths"): ArrayObject([NumberObject(w) for w in _helvetica_widths()]),
                NameObject("/ToUnicode"): writer._add_object(cmap_inner),
            }
        )
        outer_ref = writer._add_object(font_outer)
        inner_ref = writer._add_object(font_inner)

        # Form 1 overrides /F1 to map 0x41 -> 'X'
        form_override = DecodedStreamObject()
        form_override[NameObject("/Type")] = NameObject("/XObject")
        form_override[NameObject("/Subtype")] = NameObject("/Form")
        form_override[NameObject("/BBox")] = ArrayObject([NumberObject(0), NumberObject(0), NumberObject(100), NumberObject(100)])
        form_override[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): inner_ref})}
        )
        form_override.set_data(b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (A) Tj ET")

        # Form 2 omits /Resources and inherits page /Resources (0x41 -> 'A')
        form_inherit = DecodedStreamObject()
        form_inherit[NameObject("/Type")] = NameObject("/XObject")
        form_inherit[NameObject("/Subtype")] = NameObject("/Form")
        form_inherit[NameObject("/BBox")] = ArrayObject([NumberObject(0), NumberObject(0), NumberObject(100), NumberObject(100)])
        form_inherit.set_data(b"BT /F1 20 Tf 1 0 0 1 72 680 Tm (A) Tj ET")

        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): outer_ref}),
                NameObject("/XObject"): DictionaryObject(
                    {
                        NameObject("/FmOverride"): writer._add_object(form_override),
                        NameObject("/FmInherit"): writer._add_object(form_inherit),
                    }
                ),
            }
        )
        s = DecodedStreamObject()
        s.set_data(b"/FmOverride Do /FmInherit Do")
        page[NameObject("/Contents")] = writer._add_object(s)

        buf = io.BytesIO()
        writer.write(buf)
        buf.seek(0)
        res = reconstruct_pdf(PdfReader(buf, strict=True))
        self.assertEqual(res.text, "X\nA")

    def test_multiple_page_content_streams(self) -> None:
        reader = _make_simple_pdf(
            [
                b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (INFOR) Tj ",
                b"74.22 0 Td (MATION) Tj ET",
            ]
        )
        res = reconstruct_pdf(reader)
        self.assertEqual(res.text, "INFORMATION")
        self.assertEqual(res.pages[0].decision, "reconstructed")

    def test_text_rise_ts_and_backwards_jump_after_explicit_space(self) -> None:
        # Ts=5 shifts y origin by +5.0 pt without triggering vertical offset fallback or line break.
        r_ts = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (X) Tj 5 Ts (2) Tj ET"
        )
        res_ts = reconstruct_pdf(r_ts)
        self.assertEqual(res_ts.text, "X2")
        self.assertAlmostEqual(res_ts.pages[0].glyphs[0].origin_pt[1], 700.0, places=3)
        self.assertAlmostEqual(res_ts.pages[0].glyphs[1].origin_pt[1], 705.0, places=3)

        # Backwards jump after explicit space must still trigger unsupported_fallback.
        r_back = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (A ) Tj -50 0 Td (B) Tj ET"
        )
        p_back = reconstruct_pdf(r_back).pages[0]
        self.assertEqual(p_back.decision, "unsupported_fallback")
        self.assertEqual(p_back.fallback_reason, "backwards_horizontal_jump")
        self.assertEqual(p_back.text, p_back.baseline_text)

    def test_operator_order_multi_char_tj_and_line_breaks(self) -> None:
        reader = _make_simple_pdf(
            b"BT /F1 12 Tf 1 0 0 1 72 700 Tm (ONE) Tj 0 -14 TD (TWO) Tj T* (THREE) Tj (FOUR) ' 0 0 (FIVE) \" ET "
            b"BT /F1 12 Tf 1 0 0 1 72 750 Tm (NOWHERE  HERE) Tj ET"
        )
        res = reconstruct_pdf(reader)
        self.assertEqual(res.text, "ONE\nTWO\nTHREE\nFOUR\nFIVE\nNOWHERE  HERE")
        self.assertEqual(res.pages[0].explicit_spaces_preserved, 2)


class CMapFontAndFallbackTests(unittest.TestCase):
    def test_end_to_end_type0_bfrange_and_dw_fallback(self) -> None:
        # <0001>..<0002> -> A, B via bfrange; <0003> -> ' ' via bfchar; <0005> uses /DW=500.
        cmap = (
            b"/CIDInit /ProcSet findresource begin\nbegincmap\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfchar\n<0003><0020>\nendbfchar\n"
            b"1 beginbfrange\n<0001><0002><0041>\nendbfrange\n"
            b"1 beginbfchar\n<0005><0045>\nendbfchar\n"
            b"endcmap\nend\n"
        )
        r = _make_type0_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm <0001000200030005> Tj ET",
            cmap_bytes=cmap,
            dw=500,
        )
        res = reconstruct_pdf(r)
        self.assertEqual(res.text, "AB E")
        # 72 + 13.34 (A) + 13.34 (B) + 5.56 (space) = 104.24; then E advances DW=500 -> 10.00 pt
        e_glyph = res.pages[0].glyphs[3]
        self.assertAlmostEqual(e_glyph.origin_pt[0], 104.24, places=2)
        self.assertAlmostEqual(e_glyph.advance_pt, 10.00, places=2)

    def test_end_to_end_multi_codepoint_ligature_tounicode(self) -> None:
        cmap = (
            b"begincmap\n1 begincodespacerange\n<00> <FF>\nendcodespacerange\n"
            b"3 beginbfchar\n<01> <00660069>\n<20> <0020>\n<6E> <006E>\nendbfchar\nendcmap\n"
        )
        r = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (\x01n) Tj ET",
            tounicode_data=cmap,
        )
        res = reconstruct_pdf(r)
        self.assertEqual(res.text, "fin")

    def test_core14_font_without_widths(self) -> None:
        r = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (INFOR) Tj 74.22 0 Td (MATION) Tj ET",
            include_widths=False,
            include_tounicode=False,
            base_font="/Helvetica",
        )
        res = reconstruct_pdf(r)
        self.assertEqual(res.text, "INFORMATION")
        self.assertEqual(res.pages[0].decision, "reconstructed")

    def test_malformed_and_unmapped_cmap_entries_fallback(self) -> None:
        parsed = parse_tounicode_cmap(
            b"begincmap\n1 beginbfchar\n<01><00660069>\nendbfchar\n"
            b"1 beginbfrange\n<50><51> [\n<0050><0051>\n]\nendbfrange\nendcmap"
        )
        self.assertEqual(parsed.status, "valid")
        self.assertEqual(parsed.mapping[b"\x01"], "fi")
        self.assertEqual(parsed.mapping[b"\x51"], "Q")

        # Unmapped code 0x5A ('Z') when ToUnicode only maps 0x20 and 0x41
        r_unmapped = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (AZ) Tj ET",
            tounicode_data=b"begincmap\n1 beginbfchar\n<20><0020>\n<41><0041>\nendbfchar\nendcmap\n",
        )
        p_unmapped = reconstruct_pdf(r_unmapped).pages[0]
        self.assertEqual(p_unmapped.decision, "unsupported_fallback")
        self.assertEqual(p_unmapped.fallback_reason, "unmapped_tounicode_code")
        self.assertEqual(p_unmapped.text, p_unmapped.baseline_text)

        # Malformed ToUnicode hex
        r_mal = _make_simple_pdf(
            b"BT /F1 20 Tf 1 0 0 1 72 700 Tm (AB) Tj ET",
            tounicode_data=b"begincmap\nbeginbfchar\n<41> <ZZZZ>\nendbfchar\nendcmap",
        )
        p_mal = reconstruct_pdf(r_mal).pages[0]
        self.assertEqual(p_mal.decision, "unsupported_fallback")
        self.assertEqual(p_mal.fallback_reason, "invalid_cmap_hex")
        self.assertEqual(p_mal.text, p_mal.baseline_text)

    def test_unsupported_features_and_malformed_state_fallbacks(self) -> None:
        cases = [
            (
                "shear",
                _make_simple_pdf(b"1 0.5 0 1 0 0 cm BT /F1 20 Tf (AB) Tj ET"),
                "unsupported_sheared_transform",
            ),
            (
                "non_uniform",
                _make_simple_pdf(b"2 0 0 1 0 0 cm BT /F1 20 Tf (AB) Tj ET"),
                "unsupported_non_uniform_scaling",
            ),
            (
                "rotated",
                _make_simple_pdf(b"0.7071 0.7071 -0.7071 0.7071 0 0 cm BT /F1 20 Tf (AB) Tj ET"),
                "unsupported_rotated_transform",
            ),
            (
                "unbalanced_Q",
                _make_simple_pdf(b"Q BT /F1 20 Tf (AB) Tj ET"),
                "unbalanced_q_restore",
            ),
            (
                "unclosed_q",
                _make_simple_pdf(b"q BT /F1 20 Tf (AB) Tj ET"),
                "unclosed_q_graphics_state",
            ),
            (
                "nested_bt",
                _make_simple_pdf(b"BT /F1 20 Tf BT (AB) Tj ET ET"),
                "nested_bt_text_object",
            ),
            (
                "unclosed_bt",
                _make_simple_pdf(b"BT /F1 20 Tf (AB) Tj"),
                "unclosed_bt_text_object",
            ),
            (
                "unsupported_operator",
                _make_simple_pdf(b"BT /F1 20 Tf (AB) Tj ET 1 zz"),
                "unsupported_operator:zz",
            ),
            (
                "type0_identity_v",
                _make_type0_pdf(b"BT /F1 20 Tf <0001> Tj ET", encoding_name="/Identity-V"),
                "unsupported_vertical_writing_mode",
            ),
            (
                "type0_missing_tounicode",
                _make_type0_pdf(b"BT /F1 20 Tf <0001> Tj ET", include_tounicode=False),
                "missing_type0_tounicode",
            ),
            (
                "type3_font",
                _make_simple_pdf(b"BT /F1 20 Tf (A) Tj ET", subtype="/Type3"),
                "unsupported_font_subtype:/Type3",
            ),
        ]
        for name, reader, expected_reason in cases:
            with self.subTest(case=name):
                page = reconstruct_pdf(reader).pages[0]
                self.assertEqual(page.decision, "unsupported_fallback")
                self.assertEqual(page.fallback_reason, expected_reason)
                self.assertEqual(page.text, page.baseline_text)
                self.assertEqual(page.geometry_spaces_inserted, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

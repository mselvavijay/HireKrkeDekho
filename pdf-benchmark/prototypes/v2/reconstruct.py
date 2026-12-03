"""Stage 1B.2D isolated PDF geometry reconstruction prototype V2."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from ._pypdf_adapter import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    MalformedContentStreamError,
    NameObject,
    PageObject,
    PdfReader,
    StreamObject,
    dereference,
    extract_baseline_page_text,
    get_inherited_resources,
    is_null_or_none,
    parse_content_stream_bytes,
)
from .cmap_fonts import ResolvedFont, resolve_font_resource

IDENTITY_MATRIX: tuple[float, float, float, float, float, float] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
MAX_XOBJECT_DEPTH = 16
MAX_GRAPHICS_STACK_DEPTH = 64
DEFAULT_CONFIG_PATH = Path(__file__).resolve().with_name("config.json")
_UNSET = object()

DecisionState = Literal[
    "reconstructed",
    "unchanged",
    "ambiguous_fallback",
    "unsupported_fallback",
    "no_calibration",
]

# Operators that do not mutate text positioning, fonts, or CTM and are safe to skip.
IGNORABLE_OPERATORS = frozenset(
    {
        b"w", b"J", b"j", b"M", b"d", b"ri", b"i", b"m", b"l", b"c", b"v", b"y", b"h",
        b"re", b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"n", b"W", b"W*",
        b"CS", b"cs", b"SC", b"SCN", b"sc", b"scn", b"G", b"g", b"RG", b"rg", b"K", b"k",
        b"sh", b"BMC", b"BDC", b"EMC", b"MP", b"DP", b"BX", b"EX", b"d0", b"d1",
        b"INLINE IMAGE",
    }
)


@dataclass(frozen=True)
class GeometryCalibration:
    calibration_id: str
    tj_space_min_ratio: float
    tj_space_max_ratio: float
    td_tracked_max_ratio: float
    td_ambiguous_max_ratio: float
    td_large_gap_max_em: float
    line_break_min_em: float
    vertical_jitter_tol_pt: float
    backwards_jump_min_em: float


def load_calibration(config_path: Path = DEFAULT_CONFIG_PATH) -> tuple[GeometryCalibration | None, str | None]:
    """Load and validate V2 geometry thresholds from config.json."""
    if not config_path.is_file():
        return None, "missing_calibration_config"
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None, "invalid_calibration_config"
        cal = GeometryCalibration(
            calibration_id=str(raw["calibration_id"]),
            tj_space_min_ratio=float(raw["tj_space_min_ratio"]),
            tj_space_max_ratio=float(raw["tj_space_max_ratio"]),
            td_tracked_max_ratio=float(raw["td_tracked_max_ratio"]),
            td_ambiguous_max_ratio=float(raw["td_ambiguous_max_ratio"]),
            td_large_gap_max_em=float(raw["td_large_gap_max_em"]),
            line_break_min_em=float(raw["line_break_min_em"]),
            vertical_jitter_tol_pt=float(raw["vertical_jitter_tol_pt"]),
            backwards_jump_min_em=float(raw["backwards_jump_min_em"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None, "invalid_calibration_config"

    values = (
        cal.tj_space_min_ratio,
        cal.tj_space_max_ratio,
        cal.td_tracked_max_ratio,
        cal.td_ambiguous_max_ratio,
        cal.td_large_gap_max_em,
        cal.line_break_min_em,
        cal.vertical_jitter_tol_pt,
        cal.backwards_jump_min_em,
    )
    if not all(math.isfinite(v) and v > 0.0 for v in values):
        return None, "invalid_calibration_config"
    if cal.tj_space_min_ratio > cal.tj_space_max_ratio:
        return None, "invalid_calibration_config"
    if cal.td_tracked_max_ratio > cal.td_ambiguous_max_ratio:
        return None, "invalid_calibration_config"
    return cal, None


@dataclass(frozen=True)
class GlyphRecord:
    source_code: int
    source_code_bytes: bytes
    unicode_text: str
    origin_pt: tuple[float, float]
    advance_pt: float
    font_name: str
    font_size_pt: float
    is_explicit_space: bool


@dataclass(frozen=True)
class BoundaryDecision:
    gap_source: Literal["td_or_tm", "tj_adjustment", "line_break"]
    gap_pt: float
    dy_pt: float
    space_pt: float | None
    ratio: float | None
    action: Literal["no_space", "insert_space", "insert_newline", "fallback_space"]
    reason: str


@dataclass(frozen=True)
class PageReconstructionResult:
    page_number: int
    text: str
    baseline_text: str
    decision: DecisionState
    fallback_reason: str | None
    boundary_decisions: tuple[BoundaryDecision, ...]
    glyphs: tuple[GlyphRecord, ...]
    explicit_spaces_preserved: int
    geometry_spaces_inserted: int
    baseline_available: bool = True


@dataclass(frozen=True)
class DocumentReconstructionResult:
    text: str
    baseline_text: str
    pages: tuple[PageReconstructionResult, ...]


def _mat_mult(
    m: tuple[float, float, float, float, float, float],
    n: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


def _verify_text_render_transform(
    tm: tuple[float, float, float, float, float, float],
    ctm: tuple[float, float, float, float, float, float],
) -> tuple[tuple[float, float, float, float, float, float], float, str | None]:
    """Compose Tm * CTM and verify it is an unrotated, unsheared, uniform-scale affine matrix."""
    m = _mat_mult(tm, ctm)
    a, b, c, d, _, _ = m
    sx = math.hypot(a, b)
    sy = math.hypot(c, d)
    if sx <= 1e-6 or sy <= 1e-6:
        return m, 0.0, "singular_transform"
    dot = a * c + b * d
    if abs(dot) > 1e-4 * sx * sy:
        return m, 0.0, "unsupported_sheared_transform"
    if abs(sx - sy) > 1e-3 * max(sx, sy):
        return m, 0.0, "unsupported_non_uniform_scaling"
    if abs(b) > 1e-5 * sx or abs(c) > 1e-5 * sy:
        return m, 0.0, "unsupported_rotated_transform"
    if a <= 0 or d <= 0:
        return m, 0.0, "unsupported_reflected_or_inverted_transform"
    return m, sx, None


@dataclass
class _GraphicsState:
    ctm: tuple[float, float, float, float, float, float] = IDENTITY_MATRIX
    tc: float = 0.0
    tw: float = 0.0
    tz: float = 100.0
    tl: float = 0.0
    font_name: str | None = None
    font_size: float = 0.0
    ts: float = 0.0
    tr: int = 0

    def clone(self) -> _GraphicsState:
        return _GraphicsState(
            ctm=self.ctm,
            tc=self.tc,
            tw=self.tw,
            tz=self.tz,
            tl=self.tl,
            font_name=self.font_name,
            font_size=self.font_size,
            ts=self.ts,
            tr=self.tr,
        )


class _UnsupportedRunError(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _require_arity(operands: list[Any], expected: int, reason: str) -> None:
    if len(operands) != expected:
        raise _UnsupportedRunError(reason)


def _as_finite_float(val: Any, reason: str) -> float:
    obj = dereference(val)
    if isinstance(obj, bool) or not isinstance(obj, (int, float)):
        raise _UnsupportedRunError(reason)
    num = float(obj)
    if not math.isfinite(num):
        raise _UnsupportedRunError(reason)
    return num


def _as_int_in_range(val: Any, lo: int, hi: int, reason: str) -> int:
    obj = dereference(val)
    if isinstance(obj, bool) or not isinstance(obj, int):
        raise _UnsupportedRunError(reason)
    num = int(obj)
    if num < lo or num > hi:
        raise _UnsupportedRunError(reason)
    return num


def _as_name(val: Any, reason: str) -> str:
    obj = dereference(val)
    if isinstance(obj, NameObject):
        return str(obj)
    if isinstance(obj, str) and obj.startswith("/"):
        return obj
    raise _UnsupportedRunError(reason)


def _as_bytes_operand(val: Any, reason: str) -> bytes:
    obj = dereference(val)
    if isinstance(obj, (bytes, ByteStringObject)):
        return bytes(obj)
    raise _UnsupportedRunError(reason)


def _as_matrix_6(seq: Any, reason: str) -> tuple[float, float, float, float, float, float]:
    if not isinstance(seq, (ArrayObject, list, tuple)) or len(seq) != 6:
        raise _UnsupportedRunError(reason)
    return (
        _as_finite_float(seq[0], reason),
        _as_finite_float(seq[1], reason),
        _as_finite_float(seq[2], reason),
        _as_finite_float(seq[3], reason),
        _as_finite_float(seq[4], reason),
        _as_finite_float(seq[5], reason),
    )


@dataclass
class _InterpreterState:
    pdf: Any
    calibration: GeometryCalibration
    gstate: _GraphicsState = field(default_factory=_GraphicsState)
    gstack: list[_GraphicsState] = field(default_factory=list)
    in_text_object: bool = False
    tm: tuple[float, float, float, float, float, float] = IDENTITY_MATRIX
    tlm: tuple[float, float, float, float, float, float] = IDENTITY_MATRIX

    output_parts: list[str] = field(default_factory=list)
    glyphs: list[GlyphRecord] = field(default_factory=list)
    boundary_decisions: list[BoundaryDecision] = field(default_factory=list)
    explicit_spaces_preserved: int = 0
    geometry_spaces_inserted: int = 0

    has_rendered_glyph: bool = False
    prev_baseline_pt: tuple[float, float] = (0.0, 0.0)
    prev_space_pt: float | None = None
    prev_font_size_pt: float = 0.0
    prev_last_char_was_space: bool = False
    gap_source: Literal["td_or_tm", "tj_adjustment"] | None = None
    seen_xobject_ids: set[int] = field(default_factory=set)

    def _resolve_fonts(self, resources: DictionaryObject) -> dict[str, ResolvedFont]:
        fonts: dict[str, ResolvedFont] = {}
        if "/Font" not in resources or is_null_or_none(resources["/Font"]):
            return fonts
        font_dict = dereference(resources["/Font"])
        if not isinstance(font_dict, DictionaryObject):
            raise _UnsupportedRunError("invalid_font_resource_dictionary")
        for name, ref in font_dict.items():
            fonts[str(name)] = resolve_font_resource(str(name), ref)
        return fonts

    def _check_extgstate(self, resources: DictionaryObject, gs_name: str) -> None:
        if "/ExtGState" not in resources or is_null_or_none(resources["/ExtGState"]):
            raise _UnsupportedRunError("missing_extgstate_resource")
        ext_dict = dereference(resources["/ExtGState"])
        if not isinstance(ext_dict, DictionaryObject) or gs_name not in ext_dict:
            raise _UnsupportedRunError("missing_extgstate_resource")
        gs_obj = dereference(ext_dict[gs_name])
        if not isinstance(gs_obj, DictionaryObject):
            raise _UnsupportedRunError("invalid_extgstate_dictionary")
        if "/Font" in gs_obj:
            raise _UnsupportedRunError("unsupported_extgstate_font")

    def _last_emitted_char(self) -> str:
        for part in reversed(self.output_parts):
            if part:
                return part[-1]
        return ""

    def _handle_boundary_before_glyph(
        self,
        next_baseline_pt: tuple[float, float],
        curr_eff_font_size_pt: float,
    ) -> None:
        if not self.has_rendered_glyph:
            return
        dx = next_baseline_pt[0] - self.prev_baseline_pt[0]
        dy = next_baseline_pt[1] - self.prev_baseline_pt[1]
        cal = self.calibration

        ref_font_size = min(self.prev_font_size_pt, curr_eff_font_size_pt)
        if abs(dy) > cal.line_break_min_em * ref_font_size:
            if self._last_emitted_char() != "\n":
                self.output_parts.append("\n")
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="line_break",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=self.prev_space_pt,
                        ratio=None,
                        action="insert_newline",
                        reason="vertical_line_break",
                    )
                )
            self.prev_last_char_was_space = False
            self.gap_source = None
            return

        if abs(dy) > cal.vertical_jitter_tol_pt:
            raise _UnsupportedRunError("ambiguous_vertical_offset")

        if self.gap_source is None:
            return

        if dx < -cal.backwards_jump_min_em * ref_font_size:
            raise _UnsupportedRunError("backwards_horizontal_jump")

        if self.prev_last_char_was_space:
            self.boundary_decisions.append(
                BoundaryDecision(
                    gap_source=self.gap_source,
                    gap_pt=dx,
                    dy_pt=dy,
                    space_pt=self.prev_space_pt,
                    ratio=None,
                    action="no_space",
                    reason="preceded_by_explicit_space",
                )
            )
            self.gap_source = None
            return

        space_pt = self.prev_space_pt
        if space_pt is None or space_pt <= 0:
            raise _UnsupportedRunError("missing_or_zero_space_width")

        if dx <= 0.0:
            self.boundary_decisions.append(
                BoundaryDecision(
                    gap_source=self.gap_source,
                    gap_pt=dx,
                    dy_pt=dy,
                    space_pt=space_pt,
                    ratio=dx / space_pt,
                    action="no_space",
                    reason="non_positive_horizontal_displacement",
                )
            )
            self.gap_source = None
            return

        ratio = dx / space_pt
        if self.gap_source == "tj_adjustment":
            if ratio < cal.tj_space_min_ratio:
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="tj_adjustment",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="no_space",
                        reason="tj_subspace_kerning",
                    )
                )
            elif ratio <= cal.tj_space_max_ratio:
                self.output_parts.append(" ")
                self.geometry_spaces_inserted += 1
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="tj_adjustment",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="insert_space",
                        reason="tj_space_adjustment",
                    )
                )
            else:
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="tj_adjustment",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="no_space",
                        reason="disabled_large_tj_gap",
                    )
                )
        else:
            if ratio < cal.td_tracked_max_ratio:
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="td_or_tm",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="no_space",
                        reason="tracked_or_subspace_gap",
                    )
                )
            elif ratio <= cal.td_ambiguous_max_ratio:
                self.output_parts.append(" ")
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="td_or_tm",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="fallback_space",
                        reason="ambiguous_near_space_gap",
                    )
                )
            elif dx < cal.td_large_gap_max_em * ref_font_size:
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="td_or_tm",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="no_space",
                        reason="disabled_large_td_gap",
                    )
                )
            else:
                self.output_parts.append(" ")
                self.boundary_decisions.append(
                    BoundaryDecision(
                        gap_source="td_or_tm",
                        gap_pt=dx,
                        dy_pt=dy,
                        space_pt=space_pt,
                        ratio=ratio,
                        action="fallback_space",
                        reason="wide_column_td_gap_fallback",
                    )
                )
        self.gap_source = None

    def _show_bytes(self, raw: bytes, fonts: dict[str, ResolvedFont]) -> None:
        if not self.in_text_object:
            raise _UnsupportedRunError("text_operator_outside_bt_et")
        if self.gstate.font_name is None or self.gstate.font_name not in fonts:
            raise _UnsupportedRunError("missing_font_resource")
        if self.gstate.font_size <= 0.0:
            raise _UnsupportedRunError("non_positive_font_size")
        if self.gstate.tz <= 0.0:
            raise _UnsupportedRunError("non_positive_horizontal_scaling")

        font = fonts[self.gstate.font_name]
        decoded, err = font.decode_string_bytes(raw)
        if err is not None:
            raise _UnsupportedRunError(err)
        if not decoded:
            return

        if font.space_width_units is None or font.space_width_units <= 0:
            raise _UnsupportedRunError("missing_or_zero_space_width")

        m_start, sx, mat_err = _verify_text_render_transform(self.tm, self.gstate.ctm)
        if mat_err is not None:
            raise _UnsupportedRunError(mat_err)

        tfs = self.gstate.font_size
        tz_scale = self.gstate.tz / 100.0
        eff_font_size_pt = abs(tfs) * sx
        # Reference space width for TJ/Td boundary classification excludes Tw
        # because PDF Tw applies solely to explicit single-byte 0x20 glyphs.
        eff_space_text = ((font.space_width_units / 1000.0) * tfs + self.gstate.tc) * tz_scale
        eff_space_pt = eff_space_text * sx
        if eff_space_pt <= 0:
            raise _UnsupportedRunError("non_positive_effective_space_width")

        self._handle_boundary_before_glyph((m_start[4], m_start[5]), eff_font_size_pt)

        for glyph in decoded:
            m_glyph, g_sx, g_err = _verify_text_render_transform(self.tm, self.gstate.ctm)
            if g_err is not None:
                raise _UnsupportedRunError(g_err)
            # PDF 1.7 §9.3.3 / §9.4.4: Tw applies only to single-byte source code 0x20.
            tw_apply = self.gstate.tw if (not font.is_composite and glyph.source_code == 0x20) else 0.0
            tx_text = ((glyph.width_units / 1000.0) * tfs + self.gstate.tc + tw_apply) * tz_scale
            advance_pt = tx_text * g_sx
            origin_y = m_glyph[5] + self.gstate.ts * m_glyph[3]
            self.glyphs.append(
                GlyphRecord(
                    source_code=glyph.source_code,
                    source_code_bytes=glyph.source_code_bytes,
                    unicode_text=glyph.unicode_text,
                    origin_pt=(m_glyph[4], origin_y),
                    advance_pt=advance_pt,
                    font_name=font.resource_name,
                    font_size_pt=eff_font_size_pt,
                    is_explicit_space=glyph.is_explicit_space,
                )
            )
            if glyph.unicode_text:
                self.output_parts.append(glyph.unicode_text)
                self.prev_last_char_was_space = glyph.unicode_text.endswith(" ")
            if glyph.is_explicit_space:
                self.explicit_spaces_preserved += 1
            self.tm = _mat_mult((1.0, 0.0, 0.0, 1.0, tx_text, 0.0), self.tm)

        m_end, end_sx, end_err = _verify_text_render_transform(self.tm, self.gstate.ctm)
        if end_err is not None:
            raise _UnsupportedRunError(end_err)
        self.has_rendered_glyph = True
        self.prev_baseline_pt = (m_end[4], m_end[5])
        self.prev_space_pt = eff_space_pt
        self.prev_font_size_pt = abs(tfs) * end_sx
        self.gap_source = None

    def _apply_td(self, tx: float, ty: float) -> None:
        self.tlm = _mat_mult((1.0, 0.0, 0.0, 1.0, tx, ty), self.tlm)
        self.tm = self.tlm
        if self.has_rendered_glyph:
            self.gap_source = "td_or_tm"

    def run_stream(self, stream_obj: Any, resources: DictionaryObject, depth: int = 0) -> None:
        if depth > MAX_XOBJECT_DEPTH:
            raise _UnsupportedRunError("xobject_depth_limit_exceeded")
        operations = parse_content_stream_bytes(stream_obj, self.pdf)
        if operations is None:
            return
        fonts = self._resolve_fonts(resources)

        for operands, operator in operations:
            if operator == b"BT":
                _require_arity(operands, 0, "malformed_bt_operands")
                if self.in_text_object:
                    raise _UnsupportedRunError("nested_bt_text_object")
                self.in_text_object = True
                self.tm = IDENTITY_MATRIX
                self.tlm = IDENTITY_MATRIX
                if self.has_rendered_glyph:
                    self.gap_source = "td_or_tm"
            elif operator == b"ET":
                _require_arity(operands, 0, "malformed_et_operands")
                if not self.in_text_object:
                    raise _UnsupportedRunError("et_without_bt")
                self.in_text_object = False
            elif operator == b"q":
                _require_arity(operands, 0, "malformed_q_operands")
                if len(self.gstack) >= MAX_GRAPHICS_STACK_DEPTH:
                    raise _UnsupportedRunError("graphics_stack_overflow")
                self.gstack.append(self.gstate.clone())
            elif operator == b"Q":
                _require_arity(operands, 0, "malformed_q_restore_operands")
                if not self.gstack:
                    raise _UnsupportedRunError("unbalanced_q_restore")
                self.gstate = self.gstack.pop()
            elif operator == b"cm":
                mat = _as_matrix_6(operands, "malformed_cm_operands")
                self.gstate.ctm = _mat_mult(mat, self.gstate.ctm)
                if self.has_rendered_glyph and self.gap_source is None:
                    self.gap_source = "td_or_tm"
            elif operator == b"Tc":
                _require_arity(operands, 1, "malformed_tc_operands")
                self.gstate.tc = _as_finite_float(operands[0], "malformed_tc_operands")
            elif operator == b"Tw":
                _require_arity(operands, 1, "malformed_tw_operands")
                self.gstate.tw = _as_finite_float(operands[0], "malformed_tw_operands")
            elif operator == b"Tz":
                _require_arity(operands, 1, "malformed_tz_operands")
                self.gstate.tz = _as_finite_float(operands[0], "malformed_tz_operands")
            elif operator == b"TL":
                _require_arity(operands, 1, "malformed_tl_operands")
                self.gstate.tl = _as_finite_float(operands[0], "malformed_tl_operands")
            elif operator == b"Ts":
                _require_arity(operands, 1, "malformed_ts_operands")
                self.gstate.ts = _as_finite_float(operands[0], "malformed_ts_operands")
            elif operator == b"Tr":
                _require_arity(operands, 1, "malformed_tr_operands")
                self.gstate.tr = _as_int_in_range(operands[0], 0, 7, "malformed_tr_operands")
            elif operator == b"Tf":
                _require_arity(operands, 2, "malformed_tf_operands")
                self.gstate.font_name = _as_name(operands[0], "malformed_tf_operands")
                self.gstate.font_size = _as_finite_float(operands[1], "malformed_tf_operands")
            elif operator == b"Tm":
                mat = _as_matrix_6(operands, "malformed_tm_operands")
                self.tlm = mat
                self.tm = mat
                if self.has_rendered_glyph:
                    self.gap_source = "td_or_tm"
            elif operator == b"Td":
                _require_arity(operands, 2, "malformed_td_operands")
                tx = _as_finite_float(operands[0], "malformed_td_operands")
                ty = _as_finite_float(operands[1], "malformed_td_operands")
                self._apply_td(tx, ty)
            elif operator == b"TD":
                _require_arity(operands, 2, "malformed_td_cap_operands")
                tx = _as_finite_float(operands[0], "malformed_td_cap_operands")
                ty = _as_finite_float(operands[1], "malformed_td_cap_operands")
                self.gstate.tl = -ty
                self._apply_td(tx, ty)
            elif operator == b"T*":
                _require_arity(operands, 0, "malformed_t_star_operands")
                self._apply_td(0.0, -self.gstate.tl)
            elif operator == b"Tj":
                _require_arity(operands, 1, "malformed_tj_operands")
                self._show_bytes(_as_bytes_operand(operands[0], "malformed_tj_operands"), fonts)
            elif operator == b"'":
                _require_arity(operands, 1, "malformed_quote_operands")
                raw = _as_bytes_operand(operands[0], "malformed_quote_operands")
                self._apply_td(0.0, -self.gstate.tl)
                self._show_bytes(raw, fonts)
            elif operator == b'"':
                _require_arity(operands, 3, "malformed_dquote_operands")
                tw = _as_finite_float(operands[0], "malformed_dquote_operands")
                tc = _as_finite_float(operands[1], "malformed_dquote_operands")
                raw = _as_bytes_operand(operands[2], "malformed_dquote_operands")
                self.gstate.tw = tw
                self.gstate.tc = tc
                self._apply_td(0.0, -self.gstate.tl)
                self._show_bytes(raw, fonts)
            elif operator == b"TJ":
                _require_arity(operands, 1, "malformed_tj_array_operands")
                arr = dereference(operands[0])
                if not isinstance(arr, (ArrayObject, list)):
                    raise _UnsupportedRunError("malformed_tj_array_operands")
                for item in arr:
                    item_obj = dereference(item)
                    if isinstance(item_obj, (bytes, ByteStringObject)):
                        self._show_bytes(bytes(item_obj), fonts)
                    elif not isinstance(item_obj, bool) and isinstance(item_obj, (int, float)):
                        adj = float(item_obj)
                        if not math.isfinite(adj):
                            raise _UnsupportedRunError("malformed_tj_array_operands")
                        if not self.in_text_object:
                            raise _UnsupportedRunError("text_operator_outside_bt_et")
                        if self.gstate.tz <= 0.0:
                            raise _UnsupportedRunError("non_positive_horizontal_scaling")
                        dx_text = (-adj / 1000.0) * self.gstate.font_size * (self.gstate.tz / 100.0)
                        self.tm = _mat_mult((1.0, 0.0, 0.0, 1.0, dx_text, 0.0), self.tm)
                        if self.has_rendered_glyph and self.gap_source is None:
                            self.gap_source = "tj_adjustment"
                    else:
                        raise _UnsupportedRunError("unsupported_tj_array_element")
            elif operator == b"Do":
                if self.in_text_object:
                    raise _UnsupportedRunError("do_inside_text_object")
                _require_arity(operands, 1, "malformed_do_operands")
                xobj_name = _as_name(operands[0], "malformed_do_operands")
                if "/XObject" not in resources or is_null_or_none(resources["/XObject"]):
                    raise _UnsupportedRunError("missing_xobject_resource")
                xobj_dict = dereference(resources["/XObject"])
                if not isinstance(xobj_dict, DictionaryObject) or xobj_name not in xobj_dict:
                    raise _UnsupportedRunError("missing_xobject_resource")
                xobj = dereference(xobj_dict[xobj_name])
                if not isinstance(xobj, StreamObject):
                    raise _UnsupportedRunError("invalid_xobject_stream")
                subtype = str(xobj.get("/Subtype", ""))
                if subtype == "/Image":
                    continue
                if subtype != "/Form":
                    raise _UnsupportedRunError(f"unsupported_xobject_subtype:{subtype}")
                xobj_id = id(xobj)
                if xobj_id in self.seen_xobject_ids:
                    raise _UnsupportedRunError("cyclic_form_xobject")
                form_resources = resources
                if "/Resources" in xobj and not is_null_or_none(xobj["/Resources"]):
                    candidate_res = dereference(xobj["/Resources"])
                    if not isinstance(candidate_res, DictionaryObject):
                        raise _UnsupportedRunError("invalid_form_xobject_resources")
                    form_resources = candidate_res
                saved_gstate = self.gstate.clone()
                saved_stack_len = len(self.gstack)
                if "/Matrix" in xobj and not is_null_or_none(xobj["/Matrix"]):
                    f_mat = dereference(xobj["/Matrix"])
                    mat = _as_matrix_6(f_mat, "malformed_form_xobject_matrix")
                    self.gstate.ctm = _mat_mult(mat, self.gstate.ctm)
                self.seen_xobject_ids.add(xobj_id)
                try:
                    self.run_stream(xobj, form_resources, depth + 1)
                    if len(self.gstack) != saved_stack_len:
                        raise _UnsupportedRunError("unbalanced_form_xobject_graphics_state")
                    if self.in_text_object:
                        raise _UnsupportedRunError("unclosed_form_xobject_text_object")
                finally:
                    self.seen_xobject_ids.discard(xobj_id)
                    self.gstate = saved_gstate
                if self.has_rendered_glyph and self.gap_source is None:
                    self.gap_source = "td_or_tm"
            elif operator == b"gs":
                _require_arity(operands, 1, "malformed_gs_operands")
                self._check_extgstate(resources, _as_name(operands[0], "malformed_gs_operands"))
            elif operator in IGNORABLE_OPERATORS:
                continue
            else:
                raise _UnsupportedRunError(f"unsupported_operator:{operator.decode('latin-1', 'replace')}")


_GEOMETRY_EDIT_REASONS = frozenset(
    {
        "tracked_or_subspace_gap",
        "disabled_large_td_gap",
        "tj_subspace_kerning",
        "tj_space_adjustment",
        "disabled_large_tj_gap",
    }
)


def reconstruct_page(
    page: PageObject,
    pdf: Any = None,
    *,
    page_number: int = 1,
    calibration: Any = _UNSET,
) -> PageReconstructionResult:
    """Reconstruct text on a single PDF page with explicit conservative fallback."""
    baseline_text, baseline_available = extract_baseline_page_text(page)

    if calibration is _UNSET:
        resolved_cal, cal_err = load_calibration(DEFAULT_CONFIG_PATH)
    elif calibration is None:
        resolved_cal, cal_err = None, "missing_calibration"
    elif isinstance(calibration, GeometryCalibration):
        resolved_cal, cal_err = calibration, None
    else:
        resolved_cal, cal_err = None, "invalid_calibration_config"

    if resolved_cal is None:
        return PageReconstructionResult(
            page_number=page_number,
            text=baseline_text,
            baseline_text=baseline_text,
            decision="no_calibration",
            fallback_reason=cal_err or "missing_calibration",
            boundary_decisions=(),
            glyphs=(),
            explicit_spaces_preserved=0,
            geometry_spaces_inserted=0,
            baseline_available=baseline_available,
        )

    if "/Contents" not in page or is_null_or_none(page["/Contents"]):
        return PageReconstructionResult(
            page_number=page_number,
            text="",
            baseline_text=baseline_text,
            decision="unchanged",
            fallback_reason=None,
            boundary_decisions=(),
            glyphs=(),
            explicit_spaces_preserved=0,
            geometry_spaces_inserted=0,
            baseline_available=baseline_available,
        )

    resources, res_err = get_inherited_resources(page)
    if res_err is not None:
        return PageReconstructionResult(
            page_number=page_number,
            text=baseline_text,
            baseline_text=baseline_text,
            decision="unsupported_fallback",
            fallback_reason=res_err,
            boundary_decisions=(),
            glyphs=(),
            explicit_spaces_preserved=0,
            geometry_spaces_inserted=0,
            baseline_available=baseline_available,
        )

    interp = _InterpreterState(pdf=pdf if pdf is not None else page.pdf, calibration=resolved_cal)
    try:
        interp.run_stream(page["/Contents"], resources, depth=0)
        if interp.gstack:
            raise _UnsupportedRunError("unclosed_q_graphics_state")
        if interp.in_text_object:
            raise _UnsupportedRunError("unclosed_bt_text_object")
    except (_UnsupportedRunError, MalformedContentStreamError) as exc:
        return PageReconstructionResult(
            page_number=page_number,
            text=baseline_text,
            baseline_text=baseline_text,
            decision="unsupported_fallback",
            fallback_reason=exc.reason,
            boundary_decisions=tuple(interp.boundary_decisions),
            glyphs=tuple(interp.glyphs),
            explicit_spaces_preserved=interp.explicit_spaces_preserved,
            geometry_spaces_inserted=0,
            baseline_available=baseline_available,
        )

    reconstructed_text = "".join(interp.output_parts)
    ambiguous_decisions = [d for d in interp.boundary_decisions if d.action == "fallback_space"]
    if ambiguous_decisions:
        return PageReconstructionResult(
            page_number=page_number,
            text=baseline_text,
            baseline_text=baseline_text,
            decision="ambiguous_fallback",
            fallback_reason=ambiguous_decisions[0].reason,
            boundary_decisions=tuple(interp.boundary_decisions),
            glyphs=tuple(interp.glyphs),
            explicit_spaces_preserved=interp.explicit_spaces_preserved,
            geometry_spaces_inserted=0,
            baseline_available=baseline_available,
        )

    has_geometry_corrections = (
        reconstructed_text != baseline_text
        or interp.geometry_spaces_inserted > 0
        or any(d.reason in _GEOMETRY_EDIT_REASONS for d in interp.boundary_decisions)
    )
    return PageReconstructionResult(
        page_number=page_number,
        text=reconstructed_text,
        baseline_text=baseline_text,
        decision="reconstructed" if has_geometry_corrections else "unchanged",
        fallback_reason=None,
        boundary_decisions=tuple(interp.boundary_decisions),
        glyphs=tuple(interp.glyphs),
        explicit_spaces_preserved=interp.explicit_spaces_preserved,
        geometry_spaces_inserted=interp.geometry_spaces_inserted,
        baseline_available=baseline_available,
    )


def reconstruct_pdf(
    source: str | Path | Any,
    *,
    calibration: Any = _UNSET,
) -> DocumentReconstructionResult:
    """Reconstruct text across all pages of a PDF path, file-like object, or PdfReader."""
    reader = source if isinstance(source, PdfReader) else PdfReader(source, strict=True)
    pages = tuple(
        reconstruct_page(page, pdf=reader, page_number=index + 1, calibration=calibration)
        for index, page in enumerate(reader.pages)
    )
    return DocumentReconstructionResult(
        text="\n".join(page.text for page in pages),
        baseline_text="\n".join(page.baseline_text for page in pages),
        pages=pages,
    )

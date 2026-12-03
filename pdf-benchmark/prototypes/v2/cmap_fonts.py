"""Bounded ToUnicode CMap parser and PDF font metric/encoding resolver."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ._pypdf_adapter import (
    ArrayObject,
    DictionaryObject,
    LimitReachedError,
    PyPdfError,
    StreamObject,
    codecs_available,
    dereference,
    get_adobe_glyph,
    get_charset_encoding,
    get_core_font_widths,
    is_null_or_none,
)

MAX_CMAP_ENTRIES = 100_000
SIMPLE_ENCODINGS = {
    "/WinAnsiEncoding",
    "/MacRomanEncoding",
    "/StandardEncoding",
    "/PDFDocEncoding",
}


@dataclass(frozen=True)
class ToUnicodeCMap:
    codespace_ranges: tuple[tuple[int, int, int], ...]
    mapping: dict[bytes, str]
    status: str  # "valid" | "malformed"
    error: str | None = None


@dataclass(frozen=True)
class DecodedGlyphCode:
    source_code: int
    source_code_bytes: bytes
    unicode_text: str
    width_units: float
    is_explicit_space: bool


@dataclass
class ResolvedFont:
    resource_name: str
    subtype: str
    base_font: str
    is_composite: bool
    code_byte_length: int
    tounicode: ToUnicodeCMap | None
    simple_encoding: dict[int, str] | None
    widths_by_code: dict[int, float]
    default_width: float | None
    space_width_units: float | None
    unsupported_reason: str | None = None
    _core_widths_by_char: dict[str, int] = field(default_factory=dict)

    def decode_string_bytes(self, raw: bytes) -> tuple[list[DecodedGlyphCode], str | None]:
        if self.unsupported_reason is not None:
            return [], self.unsupported_reason

        step = self.code_byte_length
        if step <= 0 or len(raw) % step != 0:
            return [], "malformed_character_code_stream"

        glyphs: list[DecodedGlyphCode] = []
        for idx in range(0, len(raw), step):
            code_bytes = raw[idx : idx + step]
            code_int = int.from_bytes(code_bytes, "big")

            if self.tounicode is not None:
                if self.tounicode.status != "valid":
                    return [], self.tounicode.error or "malformed_tounicode"
                unicode_text = self.tounicode.mapping.get(code_bytes)
                if unicode_text is None:
                    return [], "unmapped_tounicode_code"
            elif self.simple_encoding is not None:
                unicode_text = self.simple_encoding.get(code_int)
                if not unicode_text:
                    return [], "unmapped_encoding_code"
            else:
                return [], "missing_character_mapping"

            width_units = self._lookup_width(code_int, unicode_text)
            if width_units is None:
                return [], "missing_glyph_width"

            is_explicit_space = unicode_text == " "
            glyphs.append(
                DecodedGlyphCode(
                    source_code=code_int,
                    source_code_bytes=code_bytes,
                    unicode_text=unicode_text,
                    width_units=width_units,
                    is_explicit_space=is_explicit_space,
                )
            )
        return glyphs, None

    def _lookup_width(self, code_int: int, unicode_text: str) -> float | None:
        if code_int in self.widths_by_code:
            return self.widths_by_code[code_int]
        if self._core_widths_by_char:
            if self.simple_encoding and code_int in self.simple_encoding:
                enc_char = self.simple_encoding[code_int]
                if enc_char in self._core_widths_by_char:
                    return float(self._core_widths_by_char[enc_char])
            elif unicode_text in self._core_widths_by_char:
                return float(self._core_widths_by_char[unicode_text])
        return self.default_width


def _tokenize_cmap(data: bytes) -> tuple[list[tuple[str, str]], str | None]:
    tokens: list[tuple[str, str]] = []
    n = len(data)
    i = 0
    while i < n:
        ch = data[i]
        if ch in b" \t\r\n\x00\x0c":
            i += 1
            continue
        if ch == 37:  # '%'
            while i < n and data[i] not in b"\r\n":
                i += 1
            continue
        if ch == 40:  # '('
            depth = 1
            i += 1
            while i < n and depth > 0:
                if data[i] == 92:  # '\\'
                    i += 2
                    continue
                if data[i] == 40:
                    depth += 1
                elif data[i] == 41:
                    depth -= 1
                i += 1
            if depth != 0:
                return [], "malformed_tounicode_string"
            continue
        if ch == 60:  # '<'
            if i + 1 < n and data[i + 1] == 60:
                tokens.append(("DICT", "<<"))
                i += 2
                continue
            end = data.find(b">", i + 1)
            if end == -1:
                return [], "unterminated_cmap_hex"
            hex_raw = data[i + 1 : end]
            hex_clean = b"".join(hex_raw.split())
            try:
                hex_str = hex_clean.decode("ascii")
            except UnicodeDecodeError:
                return [], "non_ascii_cmap_hex"
            if any(c not in "0123456789abcdefABCDEF" for c in hex_str):
                return [], "invalid_cmap_hex"
            tokens.append(("HEX", hex_str))
            i = end + 1
            continue
        if ch == 62:  # '>'
            if i + 1 < n and data[i + 1] == 62:
                tokens.append(("DICT", ">>"))
                i += 2
                continue
            return [], "unexpected_cmap_gt"
        if ch in (91, 93):  # '[' or ']'
            tokens.append(("BRACKET", chr(ch)))
            i += 1
            continue
        start = i
        while i < n and data[i] not in b" \t\r\n\x00\x0c<>[]()/%":
            i += 1
        if i == start:
            # Handle leading '/' or unexpected delimiter as WORD token
            i += 1
            while i < n and data[i] not in b" \t\r\n\x00\x0c<>[]()/%":
                i += 1
        try:
            word = data[start:i].decode("latin-1")
        except UnicodeDecodeError:
            return [], "invalid_cmap_token"
        tokens.append(("WORD", word))
    return tokens, None


def _decode_cmap_dst_hex(hex_str: str) -> tuple[str | None, str | None]:
    if hex_str == "":
        return "", None
    if len(hex_str) % 2 != 0:
        return None, "odd_length_cmap_dst_hex"
    raw = bytes.fromhex(hex_str)
    if len(raw) == 1:
        return chr(raw[0]), None
    if len(raw) % 2 != 0:
        return None, "invalid_utf16be_dst_hex"
    try:
        return raw.decode("utf-16-be", "strict"), None
    except UnicodeDecodeError:
        return None, "invalid_utf16be_dst_sequence"


def parse_tounicode_cmap(data: bytes) -> ToUnicodeCMap:
    """Parse a PDF ToUnicode CMap stream into explicit source->Unicode mappings."""
    tokens, tok_err = _tokenize_cmap(data)
    if tok_err is not None:
        return ToUnicodeCMap((), {}, "malformed", tok_err)

    codespace_ranges: list[tuple[int, int, int]] = []
    mapping: dict[bytes, str] = {}
    idx = 0
    total = len(tokens)

    while idx < total:
        kind, val = tokens[idx]
        if kind != "WORD":
            idx += 1
            continue

        if val == "begincodespacerange":
            idx += 1
            closed = False
            while idx < total:
                if tokens[idx] == ("WORD", "endcodespacerange"):
                    closed = True
                    idx += 1
                    break
                if idx + 1 >= total or tokens[idx][0] != "HEX" or tokens[idx + 1][0] != "HEX":
                    return ToUnicodeCMap((), {}, "malformed", "malformed_codespacerange")
                lo_hex = tokens[idx][1]
                hi_hex = tokens[idx + 1][1]
                idx += 2
                if len(lo_hex) != len(hi_hex) or len(lo_hex) == 0 or len(lo_hex) % 2 != 0:
                    return ToUnicodeCMap((), {}, "malformed", "invalid_codespace_length")
                byte_len = len(lo_hex) // 2
                if byte_len > 4:
                    return ToUnicodeCMap((), {}, "malformed", "unsupported_codespace_width")
                lo_int = int(lo_hex, 16)
                hi_int = int(hi_hex, 16)
                if lo_int > hi_int:
                    return ToUnicodeCMap((), {}, "malformed", "inverted_codespace_range")
                codespace_ranges.append((byte_len, lo_int, hi_int))
            if not closed:
                return ToUnicodeCMap((), {}, "malformed", "unclosed_codespacerange")

        elif val == "beginbfchar":
            idx += 1
            closed = False
            while idx < total:
                if tokens[idx] == ("WORD", "endbfchar"):
                    closed = True
                    idx += 1
                    break
                if idx + 1 >= total or tokens[idx][0] != "HEX" or tokens[idx + 1][0] != "HEX":
                    return ToUnicodeCMap((), {}, "malformed", "malformed_bfchar")
                src_hex = tokens[idx][1]
                dst_hex = tokens[idx + 1][1]
                idx += 2
                if len(src_hex) == 0 or len(src_hex) % 2 != 0:
                    return ToUnicodeCMap((), {}, "malformed", "invalid_bfchar_src_hex")
                dst_text, dst_err = _decode_cmap_dst_hex(dst_hex)
                if dst_err is not None or dst_text is None:
                    return ToUnicodeCMap((), {}, "malformed", dst_err or "invalid_bfchar_dst")
                if len(mapping) + 1 > MAX_CMAP_ENTRIES:
                    return ToUnicodeCMap((), {}, "malformed", "cmap_entry_limit_exceeded")
                mapping[bytes.fromhex(src_hex)] = dst_text
            if not closed:
                return ToUnicodeCMap((), {}, "malformed", "unclosed_bfchar")

        elif val == "beginbfrange":
            idx += 1
            closed = False
            while idx < total:
                if tokens[idx] == ("WORD", "endbfrange"):
                    closed = True
                    idx += 1
                    break
                if idx + 2 >= total or tokens[idx][0] != "HEX" or tokens[idx + 1][0] != "HEX":
                    return ToUnicodeCMap((), {}, "malformed", "malformed_bfrange")
                lo_hex = tokens[idx][1]
                hi_hex = tokens[idx + 1][1]
                idx += 2
                if len(lo_hex) != len(hi_hex) or len(lo_hex) == 0 or len(lo_hex) % 2 != 0:
                    return ToUnicodeCMap((), {}, "malformed", "invalid_bfrange_bounds")
                byte_len = len(lo_hex) // 2
                lo_int = int(lo_hex, 16)
                hi_int = int(hi_hex, 16)
                if lo_int > hi_int:
                    return ToUnicodeCMap((), {}, "malformed", "inverted_bfrange")
                count = hi_int - lo_int + 1
                if len(mapping) + count > MAX_CMAP_ENTRIES:
                    return ToUnicodeCMap((), {}, "malformed", "cmap_entry_limit_exceeded")

                next_kind, next_val = tokens[idx]
                if next_kind == "HEX":
                    idx += 1
                    if next_val == "" or len(next_val) % 2 != 0:
                        return ToUnicodeCMap((), {}, "malformed", "invalid_bfrange_dst_hex")
                    dst_base = int(next_val, 16)
                    dst_byte_len = len(next_val) // 2
                    for offset in range(count):
                        src_bytes = (lo_int + offset).to_bytes(byte_len, "big")
                        dst_val = dst_base + offset
                        if dst_byte_len <= 2:
                            if dst_val > 0xFFFF or (0xD800 <= dst_val <= 0xDFFF):
                                return ToUnicodeCMap((), {}, "malformed", "invalid_bfrange_unicode_scalar")
                            dst_text = chr(dst_val)
                        else:
                            dst_bytes = dst_val.to_bytes(dst_byte_len, "big")
                            try:
                                dst_text = dst_bytes.decode("utf-16-be", "strict")
                            except UnicodeDecodeError:
                                return ToUnicodeCMap((), {}, "malformed", "invalid_bfrange_utf16be")
                        mapping[src_bytes] = dst_text
                elif (next_kind, next_val) == ("BRACKET", "["):
                    idx += 1
                    arr_offset = 0
                    array_closed = False
                    while idx < total:
                        if tokens[idx] == ("BRACKET", "]"):
                            array_closed = True
                            idx += 1
                            break
                        if tokens[idx][0] != "HEX":
                            return ToUnicodeCMap((), {}, "malformed", "malformed_bfrange_array")
                        if arr_offset >= count:
                            return ToUnicodeCMap((), {}, "malformed", "bfrange_array_overflow")
                        dst_text, dst_err = _decode_cmap_dst_hex(tokens[idx][1])
                        if dst_err is not None or dst_text is None:
                            return ToUnicodeCMap((), {}, "malformed", dst_err or "invalid_bfrange_array_dst")
                        src_bytes = (lo_int + arr_offset).to_bytes(byte_len, "big")
                        mapping[src_bytes] = dst_text
                        arr_offset += 1
                        idx += 1
                    if not array_closed:
                        return ToUnicodeCMap((), {}, "malformed", "unclosed_bfrange_array")
                else:
                    return ToUnicodeCMap((), {}, "malformed", "malformed_bfrange_target")
            if not closed:
                return ToUnicodeCMap((), {}, "malformed", "unclosed_bfrange")
        else:
            idx += 1

    if not mapping:
        return ToUnicodeCMap(tuple(codespace_ranges), {}, "malformed", "empty_tounicode_cmap")

    return ToUnicodeCMap(tuple(codespace_ranges), mapping, "valid", None)


_WINANSI_UNDEFINED_CODES = frozenset({*range(0, 32), 0x7F, 0x81, 0x8D, 0x8F, 0x90, 0x9D})


def _table_to_encoding_map(name: str, table: list[str]) -> dict[int, str]:
    mapping = dict(enumerate(table))
    if name == "/WinAnsiEncoding":
        for undefined_code in _WINANSI_UNDEFINED_CODES:
            mapping.pop(undefined_code, None)
    return mapping


def _resolve_simple_encoding(font_dict: DictionaryObject) -> tuple[dict[int, str] | None, str | None]:
    ok, err = codecs_available()
    if not ok:
        return None, f"pypdf_codecs_unavailable:{err}"

    if "/Encoding" not in font_dict:
        return None, "missing_font_encoding"

    enc = dereference(font_dict["/Encoding"])
    if isinstance(enc, str):
        if enc not in SIMPLE_ENCODINGS:
            return None, f"unsupported_font_encoding:{enc}"
        table = get_charset_encoding(enc)
        if table is None:
            return None, f"missing_charset_table:{enc}"
        return _table_to_encoding_map(enc, table), None

    if isinstance(enc, DictionaryObject):
        base_name = str(enc.get("/BaseEncoding", "/StandardEncoding"))
        if base_name not in SIMPLE_ENCODINGS:
            return None, f"unsupported_base_encoding:{base_name}"
        table = get_charset_encoding(base_name)
        if table is None:
            return None, f"missing_charset_table:{base_name}"
        mapping = _table_to_encoding_map(base_name, table)
        if "/Differences" in enc:
            diffs = dereference(enc["/Differences"])
            if not isinstance(diffs, ArrayObject):
                return None, "malformed_encoding_differences"
            code = 0
            for item in diffs:
                item_obj = dereference(item)
                if isinstance(item_obj, int) and not isinstance(item_obj, bool):
                    code = int(item_obj)
                else:
                    glyph_name = str(item_obj)
                    unicode_char = get_adobe_glyph(glyph_name)
                    if unicode_char is None:
                        return None, f"unknown_difference_glyph:{glyph_name}"
                    if 0 <= code <= 255:
                        mapping[code] = unicode_char
                    code += 1
        return mapping, None

    return None, "unsupported_encoding_object"


def _parse_cid_widths(cid_font: DictionaryObject) -> tuple[dict[int, float], float, str | None]:
    widths: dict[int, float] = {}
    dw_obj = dereference(cid_font.get("/DW", 1000))
    if isinstance(dw_obj, bool) or not isinstance(dw_obj, (int, float)):
        return {}, 1000.0, "malformed_cid_default_width"
    default_width = float(dw_obj)
    if "/W" not in cid_font:
        return widths, default_width, None
    w_arr = dereference(cid_font["/W"])
    if not isinstance(w_arr, ArrayObject):
        return {}, default_width, "malformed_cid_widths"
    i = 0
    n = len(w_arr)
    while i < n:
        first_obj = dereference(w_arr[i])
        if isinstance(first_obj, bool) or not isinstance(first_obj, int):
            return {}, default_width, "malformed_cid_widths"
        c_first = int(first_obj)
        if i + 1 >= n:
            return {}, default_width, "malformed_cid_widths"
        second_obj = dereference(w_arr[i + 1])
        if isinstance(second_obj, ArrayObject):
            for offset, w_item in enumerate(second_obj):
                w_num = dereference(w_item)
                if isinstance(w_num, bool) or not isinstance(w_num, (int, float)):
                    return {}, default_width, "malformed_cid_widths"
                widths[c_first + offset] = float(w_num)
            i += 2
        elif not isinstance(second_obj, bool) and isinstance(second_obj, int) and i + 2 < n:
            c_last = int(second_obj)
            w_num = dereference(w_arr[i + 2])
            if isinstance(w_num, bool) or not isinstance(w_num, (int, float)):
                return {}, default_width, "malformed_cid_widths"
            w_val = float(w_num)
            if c_last < c_first or (c_last - c_first) > MAX_CMAP_ENTRIES:
                return {}, default_width, "invalid_cid_width_range"
            for cid in range(c_first, c_last + 1):
                widths[cid] = w_val
            i += 3
        else:
            return {}, default_width, "malformed_cid_widths"
    return widths, default_width, None


def _resolve_space_width_units(
    code_byte_length: int,
    tounicode: ToUnicodeCMap | None,
    simple_encoding: dict[int, str] | None,
    widths_by_code: dict[int, float],
    default_width: float | None,
    core_widths_by_char: dict[str, int],
) -> float | None:
    candidate_codes: list[int] = []
    if tounicode is not None and tounicode.status == "valid":
        for code_bytes, uni in tounicode.mapping.items():
            if uni == " " and len(code_bytes) == code_byte_length:
                candidate_codes.append(int.from_bytes(code_bytes, "big"))
    if not candidate_codes and simple_encoding is not None:
        for code_int, uni in simple_encoding.items():
            if uni == " ":
                candidate_codes.append(code_int)
    if not candidate_codes and code_byte_length == 1:
        candidate_codes.append(0x20)

    for code in candidate_codes:
        if code in widths_by_code and widths_by_code[code] > 0:
            return widths_by_code[code]
    if " " in core_widths_by_char and core_widths_by_char[" "] > 0:
        return float(core_widths_by_char[" "])
    if code_byte_length == 1 and 0x20 in widths_by_code and widths_by_code[0x20] > 0:
        return widths_by_code[0x20]
    if default_width is not None and default_width > 0 and candidate_codes:
        return default_width
    return None


def resolve_font_resource(resource_name: str, font_obj: Any) -> ResolvedFont:
    """Resolve a PDF font dictionary into explicit mappings and glyph widths."""
    font_dict = dereference(font_obj)
    if not isinstance(font_dict, DictionaryObject):
        return ResolvedFont(
            resource_name=resource_name,
            subtype="Unknown",
            base_font="Unknown",
            is_composite=False,
            code_byte_length=1,
            tounicode=None,
            simple_encoding=None,
            widths_by_code={},
            default_width=None,
            space_width_units=None,
            unsupported_reason="invalid_font_dictionary",
        )

    subtype = str(font_dict.get("/Subtype", "Unknown"))
    base_font = str(font_dict.get("/BaseFont", "Unknown")).lstrip("/")

    tounicode: ToUnicodeCMap | None = None
    if "/ToUnicode" in font_dict and not is_null_or_none(font_dict["/ToUnicode"]):
        tu_obj = dereference(font_dict["/ToUnicode"])
        if not isinstance(tu_obj, StreamObject):
            return ResolvedFont(
                resource_name, subtype, base_font, False, 1, None, None, {}, None, None,
                unsupported_reason="malformed_tounicode_stream",
            )
        try:
            tu_data = tu_obj.get_data()
        except (PyPdfError, LimitReachedError, ValueError, TypeError):
            return ResolvedFont(
                resource_name, subtype, base_font, False, 1, None, None, {}, None, None,
                unsupported_reason="malformed_tounicode_stream",
            )
        tounicode = parse_tounicode_cmap(tu_data)
        if tounicode.status != "valid":
            return ResolvedFont(
                resource_name, subtype, base_font, False, 1, tounicode, None, {}, None, None,
                unsupported_reason=tounicode.error or "malformed_tounicode",
            )

    if subtype == "/Type0":
        enc_name = str(dereference(font_dict.get("/Encoding", "")))
        if enc_name == "/Identity-V":
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, tounicode, None, {}, None, None,
                unsupported_reason="unsupported_vertical_writing_mode",
            )
        if enc_name != "/Identity-H":
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, tounicode, None, {}, None, None,
                unsupported_reason=f"unsupported_type0_encoding:{enc_name}",
            )
        if tounicode is None:
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, None, None, {}, None, None,
                unsupported_reason="missing_type0_tounicode",
            )
        descendants = dereference(font_dict.get("/DescendantFonts"))
        if not isinstance(descendants, ArrayObject) or len(descendants) != 1:
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, tounicode, None, {}, None, None,
                unsupported_reason="unsupported_descendant_fonts",
            )
        cid_font = dereference(descendants[0])
        if not isinstance(cid_font, DictionaryObject):
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, tounicode, None, {}, None, None,
                unsupported_reason="invalid_cid_font",
            )
        widths, default_w, w_err = _parse_cid_widths(cid_font)
        if w_err is not None:
            return ResolvedFont(
                resource_name, subtype, base_font, True, 2, tounicode, None, {}, None, None,
                unsupported_reason=w_err,
            )
        space_w = _resolve_space_width_units(2, tounicode, None, widths, default_w, {})
        return ResolvedFont(
            resource_name=resource_name,
            subtype=subtype,
            base_font=base_font,
            is_composite=True,
            code_byte_length=2,
            tounicode=tounicode,
            simple_encoding=None,
            widths_by_code=widths,
            default_width=default_w,
            space_width_units=space_w,
            unsupported_reason=None,
        )

    if subtype in ("/Type1", "/MMType1", "/TrueType"):
        simple_enc, enc_err = _resolve_simple_encoding(font_dict)
        if tounicode is None and enc_err is not None:
            return ResolvedFont(
                resource_name, subtype, base_font, False, 1, None, None, {}, None, None,
                unsupported_reason=enc_err,
            )

        widths: dict[int, float] = {}
        default_w: float | None = None
        core_widths: dict[str, int] = {}

        if "/Widths" in font_dict:
            first_obj = dereference(font_dict.get("/FirstChar", 0))
            if isinstance(first_obj, bool) or not isinstance(first_obj, int):
                return ResolvedFont(
                    resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                    unsupported_reason="malformed_font_first_char",
                )
            first_char = int(first_obj)
            widths_arr = dereference(font_dict["/Widths"])
            if not isinstance(widths_arr, ArrayObject):
                return ResolvedFont(
                    resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                    unsupported_reason="malformed_font_widths",
                )
            for idx, w_val in enumerate(widths_arr):
                w_num = dereference(w_val)
                if isinstance(w_num, bool) or not isinstance(w_num, (int, float)):
                    return ResolvedFont(
                        resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                        unsupported_reason="malformed_font_widths",
                    )
                widths[first_char + idx] = float(w_num)
            if "/FontDescriptor" in font_dict:
                fd = dereference(font_dict["/FontDescriptor"])
                if isinstance(fd, DictionaryObject) and "/MissingWidth" in fd:
                    mw_obj = dereference(fd["/MissingWidth"])
                    if isinstance(mw_obj, bool) or not isinstance(mw_obj, (int, float)):
                        return ResolvedFont(
                            resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                            unsupported_reason="malformed_missing_width",
                        )
                    default_w = float(mw_obj)
        else:
            ok, err = codecs_available()
            if not ok:
                return ResolvedFont(
                    resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                    unsupported_reason=f"pypdf_codecs_unavailable:{err}",
                )
            maybe_core = get_core_font_widths(base_font)
            if maybe_core is None:
                return ResolvedFont(
                    resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                    unsupported_reason="missing_font_widths",
                )
            core_widths = maybe_core
            if simple_enc is not None:
                for code_int, uni in simple_enc.items():
                    if uni in core_widths:
                        widths[code_int] = float(core_widths[uni])

        if tounicode is not None:
            for code_bytes in tounicode.mapping:
                if len(code_bytes) != 1:
                    return ResolvedFont(
                        resource_name, subtype, base_font, False, 1, tounicode, simple_enc, {}, None, None,
                        unsupported_reason="non_1byte_simple_font_tounicode",
                    )

        space_w = _resolve_space_width_units(
            1, tounicode, simple_enc, widths, default_w, core_widths
        )
        return ResolvedFont(
            resource_name=resource_name,
            subtype=subtype,
            base_font=base_font,
            is_composite=False,
            code_byte_length=1,
            tounicode=tounicode,
            simple_encoding=simple_enc,
            widths_by_code=widths,
            default_width=default_w,
            space_width_units=space_w,
            unsupported_reason=None,
            _core_widths_by_char=core_widths,
        )

    return ResolvedFont(
        resource_name=resource_name,
        subtype=subtype,
        base_font=base_font,
        is_composite=False,
        code_byte_length=1,
        tounicode=tounicode,
        simple_encoding=None,
        widths_by_code={},
        default_width=None,
        space_width_units=None,
        unsupported_reason=f"unsupported_font_subtype:{subtype}",
    )

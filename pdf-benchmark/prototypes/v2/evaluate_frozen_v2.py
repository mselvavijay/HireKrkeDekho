"""Isolated Stage 1B.2E evaluation runner for V2 against the frozen 20-PDF benchmark.

Reads the frozen benchmark read-only without modifying any benchmark inputs,
gold records, configuration, or V2 logic. Outputs reside strictly inside
pdf-benchmark/prototypes/v2/.
"""

from __future__ import annotations

import hashlib
import json
import platform
import sys
from pathlib import Path
from typing import Any

import jsonschema

V2_DIR = Path(__file__).resolve().parent
PROTOTYPES_DIR = V2_DIR.parent
BENCHMARK_DIR = PROTOTYPES_DIR.parent
if str(BENCHMARK_DIR) not in sys.path:
    sys.path.insert(0, str(BENCHMARK_DIR))

from prototypes.v2 import reconstruct_pdf  # noqa: E402
from prototypes.v2._pypdf_adapter import pypdf_version  # noqa: E402
from prototypes.v2.reconstruct import DEFAULT_CONFIG_PATH, load_calibration  # noqa: E402

MANIFEST_PATH = BENCHMARK_DIR / "manifest.jsonl"
SCHEMA_PATH = BENCHMARK_DIR / "schema.json"
OUTPUT_JSON_PATH = V2_DIR / "eval_frozen_v2_results.json"

DEV_CASE_NUMBERS = frozenset({1, 2, 3, 6, 7, 8, 9, 10, 12, 15, 16})
HELD_OUT_CASE_NUMBERS = frozenset({4, 5, 11, 13, 14, 17, 18})

SEPARATOR_MAP = {
    "space": " ",
    "line": "\n",
    "column": "\n",
    "paragraph": "\n\n",
    "end": "",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_text(text: str) -> str:
    # Documented policy: normalize line endings and strip leading/trailing newlines only;
    # preserve all internal spaces, newlines, punctuation, and case.
    return text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _assemble_gold_text(gold: dict[str, Any]) -> str:
    page_texts: list[str] = []
    for page in sorted(gold["pages"], key=lambda p: p["page_number"]):
        parts: list[str] = []
        blocks = sorted(page["blocks"], key=lambda b: b["reading_order"])
        for idx, block in enumerate(blocks):
            parts.append(block["text"])
            sep = SEPARATOR_MAP[block["separator_after"]]
            if idx < len(blocks) - 1:
                parts.append(sep if sep else "\n")
            elif sep:
                parts.append(sep)
        page_texts.append("".join(parts))
    return _normalize_text("\n".join(page_texts))


def _edit_ops(ref: list[str] | str, hyp: list[str] | str) -> tuple[int, list[tuple[str, str | None, str | None]]]:
    """Compute Levenshtein edit distance and aligned operations (equal/sub/ins/del)."""
    n, m = len(ref), len(hyp)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        ri = ref[i - 1]
        row = dp[i]
        prev = dp[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ri == hyp[j - 1] else 1
            row[j] = min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost)

    ops: list[tuple[str, str | None, str | None]] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] and dp[i][j] == dp[i - 1][j - 1]:
            ops.append(("equal", ref[i - 1], hyp[j - 1]))
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + 1:
            ops.append(("sub", ref[i - 1], hyp[j - 1]))
            i -= 1
            j -= 1
        elif j > 0 and dp[i][j] == dp[i][j - 1] + 1:
            ops.append(("ins", None, hyp[j - 1]))
            j -= 1
        else:
            ops.append(("del", ref[i - 1], None))
            i -= 1
    ops.reverse()
    return dp[n][m], ops


def _space_error_counts(ref: str, hyp: str) -> tuple[int, int]:
    """Return (false_spaces_inserted, missed_required_spaces) from char alignment."""
    _, ops = _edit_ops(ref, hyp)
    false_spaces = sum(1 for kind, r_ch, h_ch in ops if kind == "ins" and h_ch == " ")
    missed_spaces = sum(
        1
        for kind, r_ch, h_ch in ops
        if (kind == "del" and r_ch == " ")
        or (kind == "sub" and r_ch == " " and h_ch not in (" ", "\n"))
    )
    return false_spaces, missed_spaces


def _summarize_group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    count = len(rows)
    base_edits = sum(r["baseline_char_edits"] for r in rows)
    v2_edits = sum(r["v2_char_edits"] for r in rows)
    total_chars = sum(r["gold_char_len"] for r in rows)
    base_w_edits = sum(r["baseline_word_edits"] for r in rows)
    v2_w_edits = sum(r["v2_word_edits"] for r in rows)
    total_words = sum(r["gold_word_len"] for r in rows)

    decision_counts: dict[str, int] = {
        "reconstructed": 0,
        "unchanged": 0,
        "ambiguous_fallback": 0,
        "unsupported_fallback": 0,
        "no_calibration": 0,
    }
    for r in rows:
        decision_counts[r["decision"]] += 1

    return {
        "count": count,
        "baseline_mean_cer": round(sum(r["baseline_cer"] for r in rows) / count, 6),
        "baseline_aggregate_cer": round(base_edits / total_chars, 6),
        "v2_mean_cer": round(sum(r["v2_cer"] for r in rows) / count, 6),
        "v2_aggregate_cer": round(v2_edits / total_chars, 6),
        "baseline_mean_wer": round(sum(r["baseline_wer"] for r in rows) / count, 6),
        "baseline_aggregate_wer": round(base_w_edits / total_words, 6),
        "v2_mean_wer": round(sum(r["v2_wer"] for r in rows) / count, 6),
        "v2_aggregate_wer": round(v2_w_edits / total_words, 6),
        "improved": sum(1 for r in rows if r["outcome"] == "improved"),
        "unchanged_vs_baseline": sum(1 for r in rows if r["outcome"] == "unchanged"),
        "worsened": sum(1 for r in rows if r["outcome"] == "worsened"),
        "exact_gold_matches_baseline": sum(1 for r in rows if r["baseline_text"] == r["gold_text"]),
        "exact_gold_matches_v2": sum(1 for r in rows if r["v2_text"] == r["gold_text"]),
        "decision_counts": decision_counts,
        "baseline_false_spaces": sum(r["baseline_false_spaces"] for r in rows),
        "v2_false_spaces": sum(r["v2_false_spaces"] for r in rows),
        "baseline_missed_spaces": sum(r["baseline_missed_spaces"] for r in rows),
        "v2_missed_spaces": sum(r["v2_missed_spaces"] for r in rows),
        "gold_explicit_spaces_total": sum(r["gold_explicit_spaces"] for r in rows),
        "v2_explicit_spaces_counter_total": sum(r["v2_explicit_spaces_preserved"] for r in rows),
        "v2_geometry_spaces_inserted_total": sum(r["geometry_spaces_inserted"] for r in rows),
    }


def evaluate() -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    manifest_rows = [
        json.loads(line)
        for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len(manifest_rows) != 20:
        raise RuntimeError(f"Expected 20 manifest rows, got {len(manifest_rows)}")

    cal, cal_err = load_calibration(DEFAULT_CONFIG_PATH)
    if cal is None:
        raise RuntimeError(f"Calibration failed to load: {cal_err}")

    results: list[dict[str, Any]] = []
    for row in manifest_rows:
        pdf_path = BENCHMARK_DIR / row["pdf"]
        gold_path = BENCHMARK_DIR / row["gold"]
        pdf_sha = _sha256_file(pdf_path)
        if pdf_sha != row["pdf_sha256"]:
            raise RuntimeError(f"PDF hash mismatch for {row['document_id']}")
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        jsonschema.validate(gold, schema)
        if gold["pdf_sha256"] != pdf_sha:
            raise RuntimeError(f"Gold pdf_sha256 mismatch for {row['document_id']}")

        case_num = int(row["case_number"])
        if case_num in DEV_CASE_NUMBERS:
            split = "development"
        elif case_num in HELD_OUT_CASE_NUMBERS:
            split = "held_out"
        else:
            raise RuntimeError(f"Unassigned case_number {case_num}")

        gold_text = _assemble_gold_text(gold)
        doc_res = reconstruct_pdf(pdf_path)
        if len(doc_res.pages) != 1:
            raise RuntimeError(f"Expected 1 page for {row['document_id']}, got {len(doc_res.pages)}")
        page_res = doc_res.pages[0]
        base_text = _normalize_text(doc_res.baseline_text)
        v2_text = _normalize_text(doc_res.text)

        base_c_edits, _ = _edit_ops(gold_text, base_text)
        v2_c_edits, _ = _edit_ops(gold_text, v2_text)
        base_cer = base_c_edits / len(gold_text)
        v2_cer = v2_c_edits / len(gold_text)

        gold_words = gold_text.split()
        base_w_edits, _ = _edit_ops(gold_words, base_text.split())
        v2_w_edits, _ = _edit_ops(gold_words, v2_text.split())
        base_wer = base_w_edits / len(gold_words)
        v2_wer = v2_w_edits / len(gold_words)

        if v2_cer < base_cer or (v2_cer == base_cer and v2_wer < base_wer):
            outcome = "improved"
        elif v2_cer > base_cer or (v2_cer == base_cer and v2_wer > base_wer):
            outcome = "worsened"
        else:
            outcome = "unchanged"

        base_false_sp, base_miss_sp = _space_error_counts(gold_text, base_text)
        v2_false_sp, v2_miss_sp = _space_error_counts(gold_text, v2_text)

        results.append(
            {
                "document_id": row["document_id"],
                "case_number": case_num,
                "case_name": row["case_name"],
                "variant": row["variant"],
                "split": split,
                "pdf_sha256": pdf_sha,
                "gold_text": gold_text,
                "baseline_text": base_text,
                "v2_text": v2_text,
                "gold_char_len": len(gold_text),
                "gold_word_len": len(gold_words),
                "baseline_char_edits": base_c_edits,
                "v2_char_edits": v2_c_edits,
                "baseline_cer": round(base_cer, 6),
                "v2_cer": round(v2_cer, 6),
                "baseline_word_edits": base_w_edits,
                "v2_word_edits": v2_w_edits,
                "baseline_wer": round(base_wer, 6),
                "v2_wer": round(v2_wer, 6),
                "decision": page_res.decision,
                "fallback_reason": page_res.fallback_reason,
                "geometry_spaces_inserted": page_res.geometry_spaces_inserted,
                "gold_explicit_spaces": len(gold["source_annotations"]),
                "v2_explicit_spaces_preserved": page_res.explicit_spaces_preserved,
                "baseline_false_spaces": base_false_sp,
                "v2_false_spaces": v2_false_sp,
                "baseline_missed_spaces": base_miss_sp,
                "v2_missed_spaces": v2_miss_sp,
                "outcome": outcome,
                "boundary_decisions": [
                    {
                        "gap_source": b.gap_source,
                        "gap_pt": round(b.gap_pt, 4),
                        "dy_pt": round(b.dy_pt, 4),
                        "space_pt": round(b.space_pt, 4) if b.space_pt is not None else None,
                        "ratio": round(b.ratio, 4) if b.ratio is not None else None,
                        "action": b.action,
                        "reason": b.reason,
                    }
                    for b in page_res.boundary_decisions
                ],
            }
        )

    dev_rows = [r for r in results if r["split"] == "development"]
    held_rows = [r for r in results if r["split"] == "held_out"]
    if len(dev_rows) != 11 or len(held_rows) != 9:
        raise RuntimeError(f"Expected 11 dev and 9 held_out, got {len(dev_rows)} and {len(held_rows)}")

    payload = {
        "environment": {
            "python_version": platform.python_version(),
            "pypdf_version": pypdf_version(),
            "calibration_id": cal.calibration_id,
            "normalization_policy": (
                "CRLF/CR -> LF; strip leading/trailing newlines only; "
                "preserve all internal spaces, newlines, punctuation, and case; "
                "gold blocks joined by separator_after (space=' ', line='\\n', column='\\n', paragraph='\\n\\n', end='')."
            ),
        },
        "integrity": {
            "total_pdfs_verified": len(results),
            "dev_count": len(dev_rows),
            "held_out_count": len(held_rows),
            "all_manifest_hashes_matched": True,
            "all_gold_schemas_valid": True,
        },
        "summary": {
            "development": _summarize_group(dev_rows),
            "held_out": _summarize_group(held_rows),
            "overall": _summarize_group(results),
        },
        "records": results,
    }
    OUTPUT_JSON_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return payload


if __name__ == "__main__":
    report = evaluate()
    print(json.dumps(report["summary"], indent=2))

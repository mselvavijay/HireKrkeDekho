# V2 development-only PDF fixtures

This directory is separate from the frozen 20-PDF benchmark. It contains five
fixture IDs and six PDF/gold records because the near-space ambiguity fixture
has two intentionally different gold transcripts for identical PDF bytes.
Nothing here is included in `pdf-benchmark/manifest.jsonl`.

## Generate and verify

Use the already-installed Python 3.12 environment; the generator checks the
existing pypdf, ReportLab, and PyMuPDF versions and does not install packages.
From the repository root in PowerShell:

```powershell
$python = 'C:\Users\MOUNIKA\AppData\Local\Programs\Python\Python312\python.exe'
& $python pdf-benchmark\prototypes\v2\dev-fixtures\generate_dev_fixtures.py
& $python pdf-benchmark\prototypes\v2\dev-fixtures\generate_dev_fixtures.py --check
```

`--check` refuses to change files. It validates the development gold schema,
PDF and gold hashes, byte-for-byte deterministic generation, source operators,
text-state glyph positions, and rendered glyph origins. Add `--render-dir
<path>` to save PNGs for manual visual review.

`--regenerate-corrected` is restricted to the reviewed INFORMATION and
tracked-heading fixtures. It requires unrelated PDFs and gold records to
already match their expected bytes and refuses manifest changes outside those
two records.

The scripts contain no resume-extraction or reconstruction calls. Expected
visible text, source-space annotations, and semantic boundary labels are
literal fixture contracts, authored separately from the PDF content operators.
Gold labels are never passed to extraction code. The generator only serializes
the PDFs and records; it does not score a benchmark.

## Fixture contracts

| Fixture ID | Source operators / expected text |
|---|---|
| `dev-v2-01-geometry-positive` | Helvetica 20; `(TWO) Tj 52.22 0 Td (WORDS) Tj`; gold `TWO WORDS`, with no encoded U+0020. |
| `dev-v2-02-large-internal-negative` | Helvetica 20; `(INFOR) Tj 74.22 0 Td (MATION) Tj`; gold `INFORMATION`, with no encoded U+0020. |
| `dev-v2-03-near-space-ambiguity` | Helvetica 20; `(NOW) Tj 54.44 0 Td (HERE) Tj`; identical PDF bytes have `NOWHERE` and `NOW HERE` gold records, with no encoded U+0020. This pair is not decidable from geometry alone. |
| `dev-v2-04-tracked-heading` | Helvetica 24; individual `Tj` glyphs and `Td` offsets `19.368, 22.032, 22.032, 15.360, 10.032, 18.024, 20.688`; gold `POOJITHA`. Each offset is the preceding glyph advance plus 3.36 pt (0.14em). |
| `dev-v2-05-tj-signed-adjustments` | Helvetica 20; `[(A) -278 (B C) 25 (D)] TJ`; gold `A B CD`. The source-decoded text is `AB CD`; the encoded U+0020 is independently annotated at source-code index 2. |

With the installed Helvetica metrics, `INFOR` advances 62.22 pt. The corrected
`74.22 Td` places the next text origin at 146.22 pt, 12 pt beyond the end of
`INFOR` at 134.22 pt. The tracked heading uses the Helvetica widths P=667,
O=778, J=500, I=278, T=611, H=722, and A=667 units at 24 pt. Adding 3.36 pt
to each preceding glyph advance yields the `Td` sequence above.

For `TJ`, the PDF sign convention is applied directly: an adjustment `n`
changes the horizontal text position by `-n * font_size / 1000` points when
horizontal scaling is 100%. Thus `-278` moves right 5.56 pt and `+25` moves
left 0.50 pt at 20 pt font size. The literal space in `(B C)` remains a source
U+0020; semantic word-boundary labels are a separate gold field.

## Gold coordinates and labels

PDF boxes use `[x_min, y_min, x_max, y_max]` in points in the unrotated default
user space; the origin is the page's lower-left. Pages are unrotated with a
612 x 792 pt MediaBox and CropBox. `source_glyph_origins_pt` records source
character origins, including an encoded space. `source_space_annotations`
indexes the source-decoded code sequence, while `semantic_boundary_labels`
index characters in the expected visible transcript. These are intentionally
separate: source encoding does not define the semantic word boundary.

The ambiguity pair's differing gold text is an authored adversarial contract,
not a claim that the rendered glyphs distinguish the two readings. The PDF
bytes and geometry are identical, so any future geometry-only reconstruction
must preserve its baseline text rather than use the gold label.

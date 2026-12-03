# PDF resume extraction benchmark

This directory is isolated benchmark infrastructure. It does not import or call
the application resume extractor, any API route, Groq, or a database.

## Synthetic fixtures

The generator defines visible text and gold blocks as literal fixture data.
ReportLab draws the PDFs; the gold writer serializes the separately authored
block text and coordinates. No extractor output is read to create expected
text. For the ToUnicode variants, pypdf is used only to add a valid, absent, or
malformed font mapping after ReportLab has drawn the page.

The 18 numbered cases produce 20 PDFs because case 18 has three ToUnicode
variants. All files are under `pdfs/synthetic/v1/`; their expected records are
under `gold/`.

The generator is fixed to the locally available Python 3.12 environment with
ReportLab 5.0.1 and pypdf 6.14.2. It fails clearly if either version differs.
No packages are installed by this benchmark.

From the repository root in PowerShell:

```powershell
$python = 'C:\Users\MOUNIKA\AppData\Local\Programs\Python\Python312\python.exe'
& $python pdf-benchmark\generate_synthetic.py
& $python pdf-benchmark\generate_synthetic.py --check
```

`--check` regenerates each PDF in a temporary directory, compares its
SHA-256 with `manifest.jsonl`, and checks the gold records against their
independent fixture definitions. It does not overwrite benchmark files.

To independently inspect the stored PDF hashes:

```powershell
Get-FileHash -Algorithm SHA256 pdf-benchmark\pdfs\synthetic\v1\*.pdf
```

Compare each result to the matching `pdf_sha256` in `manifest.jsonl` and
`gold/<document_id>.json`.

## Gold text and visual verification

Gold text is authored in `generate_synthetic.py` as fixed block text. It is
never derived from pypdf, ReportLab text extraction, or a reconstruction
prototype. `source_annotations` are separate from visible-text blocks: they
record source character codes and mapping status for explicit U+0020 spaces.

Synthetic records use `verification.status: "synthetic_spec"`. Before using a
fixture for accuracy claims, render the PDF with a locally available renderer
and compare every block with its gold text. Record any human review in the
gold record; do not silently promote a synthetic specification to a reviewed
real-document transcript.

## Coordinates

All boxes are in physical PDF points (`1/72 inch`, scaled by the page
`/UserUnit`). `media_box_pt` and `crop_box_pt` use the PDF's default user-space
coordinates and ordering `[x_min, y_min, x_max, y_max]`. The effective CropBox
is the CropBox intersected with the MediaBox.

Each block's `bbox_pt` uses `[x_min, y_min, x_max, y_max]`, measured from the
lower-left of the effective CropBox. The origin is at that lower-left; x
increases right and y increases up. Block boxes are expressed in the
**unrotated** page coordinate system. `rotation_degrees` records the page's
`/Rotate` value (clockwise); renderers may rotate the displayed page, but stored
boxes are not rotated. Convert display-space annotations back to this
unrotated CropBox coordinate system before recording them.

## Adding a fixture

1. Assign a stable, opaque document ID and filename; never use a real person's
   name.
2. Add an independent gold block definition and any source annotations.
3. Add a drawing branch that creates the intended visible page and PDF
   operators. Do not call extraction code to build either value.
4. Add the case to the manifest definitions and document unsupported behavior
   explicitly with an `unsupported` record and reason if it cannot be emitted.
5. Regenerate, run `--check`, and visually inspect the rendered page before
   scoring it.

## Private real resumes

Do not put real resumes, renders, or real-document gold transcripts in a
public repository. Keep them outside the repository where possible. If local
copies are necessary, use `pdfs/real/` and `gold/real/`; this directory's
`.gitignore` excludes their contents, plus all renders and run outputs. Check
with `git check-ignore -v <path>` and `git status --short` before any future
Git operation. Ignore rules are not a substitute for checking staged content;
never stage private files.

## Future baseline/prototype comparison

For each evaluation run, pin pypdf 6.14.2 and the extraction options. Run the
baseline and candidate on the same PDF bytes and use the exact same gold JSON
files and normalization rules. Store outputs separately under `runs/<run-id>/`
with code/version/configuration hashes. Report paired per-document metrics;
do not compare aggregates from different document sets. Real-PDF accuracy
must not be reported until its visible text has been independently verified.

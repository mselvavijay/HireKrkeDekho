
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from reportlab.pdfgen import canvas

from services.resume_extractor import (
    _extract_pdf,
    _extract_docx,
    normalize_text,
)


def create_pdf(path):
    pdf = canvas.Canvas(str(path))

    pdf.drawString(100, 750, "SUMMARY")
    pdf.drawString(100, 720, "Java and Python")
    pdf.showPage()

    pdf.drawString(100, 750, "SKILLS")
    pdf.drawString(100, 720, "React and FastAPI")
    pdf.showPage()

    pdf.save()


def create_docx(path):
    doc = Document()

    doc.add_paragraph("SUMMARY")
    doc.add_paragraph("")
    doc.add_paragraph("SKILLS")

    doc.add_paragraph("React-")
    doc.add_paragraph("based development")

    table = doc.add_table(rows=2, cols=2)

    table.cell(0, 0).text = "Java"
    table.cell(0, 1).text = "Python"

    table.cell(1, 0).text = "React"
    table.cell(1, 1).text = "FastAPI"

    doc.save(path)


def check(name, condition):
    print(f"{'PASS' if condition else 'FAIL'}: {name}")
    return condition


with TemporaryDirectory() as temp_dir:
    temp = Path(temp_dir)

    # ----------------------------------------
    # PDF: extraction + normalization
    # ----------------------------------------

    pdf_path = temp / "sample.pdf"
    create_pdf(pdf_path)

    pdf_raw = _extract_pdf(pdf_path.read_bytes())
    pdf_normalized = normalize_text(pdf_raw)

    print("\nPDF RAW:")
    print(repr(pdf_raw))

    print("\nPDF NORMALIZED:")
    print(repr(pdf_normalized))

    pdf_checks = [
        check("PDF page 1 text exists", "SUMMARY" in pdf_normalized),
        check("PDF page 2 text exists", "SKILLS" in pdf_normalized),
        check(
            "PDF page boundary preserved",
            "Java and Python\n\nSKILLS" in pdf_normalized,
        ),
    ]

    # ----------------------------------------
    # DOCX: extraction + normalization
    # ----------------------------------------

    docx_path = temp / "sample.docx"
    create_docx(docx_path)

    docx_raw = _extract_docx(docx_path.read_bytes())
    docx_normalized = normalize_text(docx_raw)

    print("\nDOCX RAW:")
    print(repr(docx_raw))

    print("\nDOCX NORMALIZED:")
    print(repr(docx_normalized))

    docx_checks = [
        check(
            "Empty paragraph preserved",
            "SUMMARY\n\nSKILLS" in docx_normalized,
        ),
        check(
            "Hyphenated line break not joined",
            "React-\nbased" in docx_normalized,
        ),
        check(
            "First table row content preserved",
            "Java Python" in docx_normalized,
        ),

        check(
            "Second table row content preserved",
            "React FastAPI" in docx_normalized,
        ),

        check(
            "Table rows remain separated",
            "Java Python\nReact FastAPI" in docx_normalized,
        ),
    ]

    # ----------------------------------------
    # Final result
    # ----------------------------------------

    all_checks = pdf_checks + docx_checks

    print("\n" + "=" * 50)

    if all(all_checks):
        print("ALL PREPROCESSING TESTS PASSED")
    else:
        print("SOME PREPROCESSING TESTS FAILED")

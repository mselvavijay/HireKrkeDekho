from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile

from .extraction import (
    MAX_FILE_BYTES, MAX_TEXT_CHARS, clean_extracted_text,
    extract_docx_text, extract_pdf_text, mask_pii_before_groq,
    validate_extraction_shape,
)
from .groq_extractor import call_groq

app = FastAPI(
    title="Resume Extraction Pipeline API",
    description="FastAPI conversion of the supplied Streamlit + Groq resume extractor.",
    version="1.0.0",
)

def _read_resume(file_name: str, file_bytes: bytes) -> tuple[str, str, str, list[str]]:
    suffix = Path(file_name or "").suffix.lower()
    if suffix not in {".pdf", ".docx"}:
        raise HTTPException(status_code=415, detail="Only PDF and DOCX files are supported.")
    if not file_bytes:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    if len(file_bytes) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="The uploaded file exceeds the 5 MiB limit.")
    try:
        raw_text = extract_pdf_text(file_bytes) if suffix == ".pdf" else extract_docx_text(file_bytes)
    except Exception:
        raise HTTPException(status_code=400, detail="Could not read the file. Check that it is a valid PDF or DOCX.")
    cleaned_text = clean_extracted_text(raw_text)
    if not cleaned_text:
        raise HTTPException(
            status_code=422,
            detail="No selectable text was found. This may be a scanned PDF; OCR is not included.",
        )
    masked_text, redaction_log = mask_pii_before_groq(cleaned_text)
    if not masked_text.strip():
        raise HTTPException(status_code=422, detail="No usable text remains after privacy filtering.")
    return raw_text, cleaned_text, masked_text, redaction_log

@app.get("/")
def root():
    return {"message": "Resume Extraction Pipeline API is running", "docs": "/docs"}

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/preview-resume")
async def preview_resume(file: UploadFile = File(...)) -> dict[str, Any]:
    """Preview raw, cleaned and masked text without calling Groq."""
    data = await file.read()
    raw, cleaned, masked, log = _read_resume(file.filename or "", data)
    return {
        "raw_text": raw,
        "cleaned_text": cleaned,
        "privacy_filtered_text": masked,
        "redaction_log": log,
        "note": "Review privacy_filtered_text before calling /extract-resume. The raw text is returned only to this API caller.",
    }

@app.post("/extract-resume")
async def extract_resume(file: UploadFile = File(...)) -> dict[str, Any]:
    data = await file.read()
    _, cleaned, masked, redaction_log = _read_resume(file.filename or "", data)
    if len(masked) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"Privacy-filtered text exceeds {MAX_TEXT_CHARS} characters. Chunked extraction is not implemented.",
        )
    try:
        result, usage = call_groq(masked)
        validate_extraction_shape(result)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except Exception as exc:
        # Do not expose resume contents, API key or provider response internals.
        raise HTTPException(status_code=502, detail=f"Groq extraction failed ({type(exc).__name__}).")
    return {
        "extraction": result,
        "privacy": {
            "pii_filtering_applied": True,
            "redaction_log": redaction_log,
            "cleaned_text_characters": len(cleaned),
            "text_sent_to_groq_characters": len(masked),
        },
        "token_usage": usage,
    }

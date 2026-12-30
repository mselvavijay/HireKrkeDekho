
from pathlib import Path

from fastapi import APIRouter, UploadFile, File, Form, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from services.groq_resume_extractor import (
    MAX_FILE_BYTES,
    MAX_TEXT_CHARS,
    PiiSecurityError,
    _normalize_target_role,
    analyze_resume_with_groq,
    clean_extracted_text,
    extract_docx_text,
    extract_pdf_text,
)

router = APIRouter()

MAX_SIZE = MAX_FILE_BYTES


@router.post("/interview/upload-resume", response_class=JSONResponse)
async def upload_resume(
    file: UploadFile = File(...),
    target_role: str | None = Form(default=None),
):
    # Accepted for interview setup; intentionally kept separate from resume text and extraction evidence.
    cleaned_target_role = _normalize_target_role(target_role)

    filename = file.filename or ""
    ext = Path(filename).suffix.lower().lstrip(".")

    if ext not in {"pdf", "docx", "txt"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Upload PDF, DOCX, or TXT.",
        )

    content = await file.read(MAX_SIZE + 1)

    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Empty file.",
        )

    if len(content) > MAX_SIZE:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File too large (max 5 MiB).",
        )

    try:
        if ext == "pdf":
            raw_text = await run_in_threadpool(extract_pdf_text, content)

        elif ext == "docx":
            raw_text = await run_in_threadpool(extract_docx_text, content)

        else:
            raw_text = content.decode("utf-8-sig")

    except UnicodeDecodeError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The TXT file must use valid UTF-8 encoding.",
        )

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The uploaded file could not be read.",
        )

    cleaned_text = clean_extracted_text(raw_text)

    if not cleaned_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No readable text found in the uploaded file.",
        )

    if len(cleaned_text) > MAX_TEXT_CHARS:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Resume text exceeds the {MAX_TEXT_CHARS}-character limit.",
        )

    try:
        extraction = await analyze_resume_with_groq(
            cleaned_text,
            target_role=cleaned_target_role,
        )

    except PiiSecurityError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Resume could not be processed due to privacy protection checks.",
        )

    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        )

    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Resume extraction failed. Please try again.",
        )

    return extraction

import io
import re

_CONTROL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_HORIZONTAL_WS_RE = re.compile(r'[ \t]+')

# PDF extraction using pypdf
def _extract_pdf(content: bytes) -> str:
    from pypdf import PdfReader
    if not content.lstrip().startswith(b'%PDF'):
        raise ValueError('File is not a valid PDF')
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted:
            raise ValueError('Encrypted PDF files are not supported')
        text = []
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text.append(page_text)
        return "\n".join(text)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f'Failed to read PDF: {e}')

# DOCX extraction using python-docx
def _extract_docx(content: bytes) -> str:
    from docx import Document
    import zipfile
    try:
        # Verify it is a ZIP (DOCX) with required parts
        if not zipfile.is_zipfile(io.BytesIO(content)):
            raise ValueError('File is not a valid DOCX (not a zip)')
        doc = Document(io.BytesIO(content))
        parts = []
        for para in doc.paragraphs:
            if para.text:
                parts.append(para.text)
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text for cell in row.cells]
                parts.append('\t'.join(cells))
        return "\n".join(parts)
    except Exception as e:
        raise ValueError(f'Failed to read DOCX: {e}')

# TXT extraction
def _extract_txt(content: bytes) -> str:
    if content.lstrip().startswith((b'%PDF', b'PK\x03\x04')) or b'\x00' in content:
        raise ValueError('File content does not match a valid plain text file')
    try:
        return content.decode('utf-8-sig')
    except UnicodeDecodeError as e:
        raise ValueError(f'Failed to decode TXT: {e}')

def extract_text_from_file(filename: str | None, content: bytes) -> str:
    """Detect file type, validate, and extract text.
    Supports PDF, DOCX, TXT. Raises ValueError for unsupported or corrupted files.
    """
    # Normalise filename for extension checks (handle None)
    fname = filename or ''
    lower_name = fname.lower()
    if lower_name.endswith('.pdf'):
        return _extract_pdf(content)
    if lower_name.endswith('.docx'):
        return _extract_docx(content)
    if lower_name.endswith('.txt'):
        return _extract_txt(content)
    # Magic detection fallback
    if content[:4] == b'%PDF':
        return _extract_pdf(content)
    if content[:2] == b'PK':
        # Could be a DOCX – attempt DOCX extraction
        return _extract_docx(content)
    # No known magic – treat as plain text (UTF‑8)
    try:
        return _extract_txt(content)
    except ValueError:
        raise ValueError('Unsupported file type – only PDF, DOCX, or TXT are allowed')

def normalize_text(text: str) -> str:
    """Normalize line endings, strip control chars and excessive whitespace,
    and collapse repeated blank lines while preserving bullets and headings.
    """
    cleaned_input = _CONTROL_CHARS_RE.sub('', text)
    lines = [_HORIZONTAL_WS_RE.sub(' ', line).strip() for line in cleaned_input.splitlines()]
    # Trim leading/trailing empty lines
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    cleaned = []
    previous_blank = False
    for line in lines:
        if line:
            cleaned.append(line)
            previous_blank = False
        else:
            if not previous_blank:
                cleaned.append('')
            previous_blank = True
    return "\n".join(cleaned)

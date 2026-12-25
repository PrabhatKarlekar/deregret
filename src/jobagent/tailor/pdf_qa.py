"""Pure-Python ATS PDF QA using pypdf (no 40-dependency poppler install required)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader


@dataclass(frozen=True, slots=True)
class PdfQaReport:
    passed: bool
    page_count: int
    size_bytes: int
    extracted_chars: int
    errors: list[str] = field(default_factory=list)


def inspect_pdf(
    pdf_path: Path,
    *,
    expected_name: str,
    expected_email: str,
    max_pages: int = 1,
    max_size_bytes: int = 5 * 1024 * 1024,
) -> PdfQaReport:
    """Verify page count, file size, and ATS text extraction readability."""
    if not pdf_path.is_file():
        return PdfQaReport(
            passed=False,
            page_count=0,
            size_bytes=0,
            extracted_chars=0,
            errors=[f"PDF not found: {pdf_path}"],
        )

    size_bytes = pdf_path.stat().st_size
    errors: list[str] = []
    if size_bytes == 0:
        errors.append("PDF file is empty (0 bytes).")
    if size_bytes > max_size_bytes:
        errors.append(f"PDF exceeds size limit ({size_bytes} > {max_size_bytes} bytes).")

    reader = PdfReader(str(pdf_path))
    page_count = len(reader.pages)
    if page_count == 0 or page_count > max_pages:
        errors.append(f"Expected 1..{max_pages} page(s), got {page_count}.")

    extracted = "\n".join((page.extract_text() or "") for page in reader.pages)
    extracted_lower = extracted.lower()
    if len(extracted.strip()) < 50:
        errors.append("Extracted PDF text is unexpectedly short (<50 chars).")
    if expected_name.strip() and expected_name.lower() not in extracted_lower:
        errors.append(f"Candidate name missing from extracted PDF text: {expected_name!r}")
    if expected_email.strip() and expected_email.lower() not in extracted_lower:
        errors.append(f"Candidate email missing from extracted PDF text: {expected_email!r}")

    return PdfQaReport(
        passed=not errors,
        page_count=page_count,
        size_bytes=size_bytes,
        extracted_chars=len(extracted),
        errors=errors,
    )

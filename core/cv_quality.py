"""Basic PDF text-extraction checks for CV exports."""

from __future__ import annotations

import io
import re

from pypdf import PdfReader

from .cv import build_cv_document


def audit_pdf_text(pdf_bytes: bytes, profile: dict, cv_data: dict) -> dict:
    """Extract PDF text and report whether key applicant fields survived."""

    reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
    text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    normalized_text = re.sub(r"\s+", " ", text).casefold()
    document = build_cv_document(profile, cv_data)
    required_fields = {
        "name": document.get("name", ""),
        "target role": document.get("target_role", ""),
        "email": document.get("email", ""),
        "phone": document.get("phone", ""),
    }
    missing = [
        label
        for label, value in required_fields.items()
        if value and re.sub(r"\s+", " ", str(value)).casefold() not in normalized_text
    ]

    issues = []
    if not text:
        issues.append("No selectable text was extracted from this PDF.")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]", text):
        issues.append("The extracted text contains unreadable control characters.")
    if missing:
        issues.append("Could not find these key fields: " + ", ".join(missing) + ".")

    return {
        "passed": bool(text) and not missing and not issues,
        "pages": len(reader.pages),
        "missing_fields": missing,
        "issues": issues,
        "text": text,
        "note": (
            "This checks selectable text and key fields; it does not simulate "
            "an employer's ATS."
        ),
    }


__all__ = ["audit_pdf_text"]

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.cv import TEMPLATES, build_cv_content, generate_cv_pdf  # noqa: E402
from core.cv_quality import audit_pdf_text  # noqa: E402


PROFILE = {
    "name": "Jane Wanjiku Doe",
    "education": "Diploma in Information Technology",
    "location": "Nairobi",
    "experience": "ICT support attachment",
    "career_interest": "ICT support",
    "skills": ["Excel", "Customer care"],
}

CV = {
    "phone": "0712 345 678",
    "email": "jane@example.com",
    "target_role": "ICT Support Officer",
    "summary": "Early-career ICT professional with practical support experience.",
    "education": ["Kenya Certificate of Secondary Education"],
    "experience": [
        {
            "job_title": "ICT Intern",
            "organisation": "ABC Ltd",
            "start_date": "January 2025",
            "end_date": "Present",
            "responsibilities": ["Resolved user issues"],
        }
    ],
    "skills": ["Excel", "Troubleshooting"],
}


class PdfTextAuditTests(unittest.TestCase):
    def test_all_templates_keep_key_fields_selectable_in_pdf_text(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                buffer = io.BytesIO()
                generate_cv_pdf(
                    build_cv_content(PROFILE, CV),
                    buffer,
                    template=template,
                )

                report = audit_pdf_text(buffer.getvalue(), PROFILE, CV)

                self.assertTrue(report["passed"], report["issues"])
                self.assertGreaterEqual(report["pages"], 1)
                self.assertIn("Jane Wanjiku Doe".casefold(), report["text"].casefold())
                self.assertIn("ICT Support Officer", report["text"])
                self.assertIn("jane@example.com", report["text"])
                self.assertNotRegex(report["text"], r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")


if __name__ == "__main__":
    unittest.main()

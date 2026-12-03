from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from components.cv_components import (  # noqa: E402
    _apply_pending_skill_selections,
    _restore_application_draft,
    _template_thumbnail,
)
from core.cv import TEMPLATES


class PendingSkillSelectionTests(unittest.TestCase):
    def test_confirmed_library_skill_survives_picker_rerun(self) -> None:
        profile_id = "profile-1"
        category = "Technical and programming"
        widget_key = f"cv_skill_category_{profile_id}_{category}"
        pending_key = f"cv_confirmed_skill_pending_{profile_id}"
        draft = {
            "skills_by_category": {
                category: ["Python"],
            }
        }
        session_state = {
            widget_key: ["Python"],
            pending_key: ["Networking"],
        }

        _apply_pending_skill_selections(profile_id, draft, session_state)

        self.assertEqual(
            session_state[widget_key],
            ["Python", "Networking"],
        )
        self.assertEqual(
            draft["skills_by_category"][category],
            ["Python", "Networking"],
        )
        self.assertNotIn(pending_key, session_state)


class SavedApplicationPresentationTests(unittest.TestCase):
    def test_template_thumbnails_reflect_different_layouts(self) -> None:
        sidebar = _template_thumbnail(TEMPLATES["sidebar"])
        creative = _template_thumbnail(TEMPLATES["creative"])

        self.assertIn("km-thumb-page-sidebar", sidebar)
        self.assertIn("km-thumb-band", creative)
        self.assertNotEqual(sidebar, creative)

    def test_restore_replaces_old_widget_state_and_restores_cv_data(self) -> None:
        profile_id = "profile-1"
        target_key = f"cv_target_{profile_id}"
        old_skill_key = (
            f"cv_skill_category_{profile_id}_Technical and programming"
        )
        draft = {"skills_by_category": {"old": ["Old skill"]}}
        session_state = {
            target_key: "Old role",
            old_skill_key: ["Old skill"],
        }
        application = {
            "target_role": "ICT Support Officer",
            "job_ad": "Troubleshooting is required.",
            "employer": "Example Organisation",
            "status": "applied",
            "cv_snapshot": {
                "profile": {
                    "name": "Jane Doe",
                    "location": "Nairobi",
                    "education": "Diploma",
                },
                "cv_data": {
                    "target_role": "ICT Support Officer",
                    "phone": "0712 345 678",
                    "email": "jane@example.com",
                    "summary": "ICT support professional.",
                    "education": ["Certificate"],
                    "experience": [
                        {
                            "job_title": "ICT Intern",
                            "organisation": "Example",
                            "end_date": "Present",
                            "responsibilities": ["Resolved user issues"],
                        }
                    ],
                    "skills": ["Troubleshooting"],
                    "projects": [],
                    "volunteering": [],
                    "certifications": [],
                    "languages": ["English"],
                    "referees": [],
                },
                "template": "graduate",
                "accent": "#315C42",
            },
        }

        _restore_application_draft(
            profile_id,
            draft,
            application,
            session_state,
        )

        self.assertNotIn(target_key, session_state)
        self.assertNotIn(old_skill_key, session_state)
        self.assertEqual(draft["target_role"], "ICT Support Officer")
        self.assertEqual(draft["job_ad"], "Troubleshooting is required.")
        self.assertEqual(draft["template"], "graduate")
        self.assertEqual(draft["skills"], ["Troubleshooting"])
        self.assertTrue(draft["experience"][0]["currently_working"])
        self.assertEqual(draft["profile_snapshot"]["name"], "Jane Doe")


if __name__ == "__main__":
    unittest.main()

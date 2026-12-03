"""Tests for optional AI-tailored skill assessments.

All provider calls are local fakes. No test contacts Google or uses a real
credential.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.ai_assessment_generator import (  # noqa: E402
    generate_ai_assessment_plan,
    generate_contextual_assessment_plan,
)
from core.skill_assessment import (  # noqa: E402
    COMBINED,
    KNOWLEDGE,
    PRACTICAL,
    TARGET_CAREER_AREA,
    TARGET_SKILL,
    SkillAssessmentValidationError,
    build_plan,
    question_from_snapshot,
    serialize_question,
)


class FakeTextProvider:
    name = "local-test-provider"

    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[dict[str, object]] = []

    def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> str:
        self.calls.append(
            {
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
            }
        )
        if isinstance(self.response, str):
            return self.response
        return json.dumps(self.response, ensure_ascii=False)


def practical_payload() -> dict:
    scenario = (
        "A customer arrives upset because a promised service was not delivered "
        "and other people are waiting. Explain what you would do first, what you "
        "would say, and how you would prevent the same problem next time."
    )
    return {
        "assessment_name": "Client service practice",
        "description": "Practice handling a realistic service problem.",
        "questions": [
            {
                "type": "practical",
                "question": scenario,
                "skill_assessed": "Customer care",
                "difficulty": "intermediate",
                "ideal_response": (
                    "Acknowledge the concern, listen without interrupting, explain "
                    "what can be done now, and record the issue for follow-up."
                ),
                "expected_elements": [
                    "listen or acknowledge or apologise",
                    "explain or update or next step",
                    "record or follow up or prevent",
                ],
                "marking_criteria": [
                    "Shows empathy and clarity.",
                    "Offers a practical next step.",
                ],
            }
            for _ in range(4)
        ],
    }


def knowledge_payload() -> dict:
    return {
        "assessment_name": "Computer literacy practice",
        "description": "Short multiple-choice practice.",
        "questions": [
            {
                "type": "knowledge",
                "question": f"Practice question {index + 1}?",
                "skill_assessed": "Computer literacy",
                "difficulty": "foundational",
                "options": [
                    {"id": "a", "text": "First option"},
                    {"id": "b", "text": "Second option"},
                    {"id": "c", "text": "Third option"},
                    {"id": "d", "text": "Fourth option"},
                ],
                "correct_option_id": "b",
                "explanation": "The second option is correct in this practice item.",
            }
            for index in range(4)
        ],
    }


class AiAssessmentGeneratorTests(unittest.TestCase):
    def test_practical_generation_preserves_metadata_and_does_not_send_profile_text(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "communication_people", PRACTICAL)
        provider = FakeTextProvider(practical_payload())
        profile = {
            "name": "Jane Doe",
            "location": "Nairobi",
            "education": "Secret University",
            "experience": "5 years as a supervisor at Confidential Ltd",
            "skills": ["Excel", "Customer care"],
        }

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            plan = generate_ai_assessment_plan(
                base_plan=base,
                profile_data=profile,
            )

        self.assertEqual(plan.target_type, base.target_type)
        self.assertEqual(plan.target_id, base.target_id)
        self.assertEqual(plan.target_label, base.target_label)
        self.assertEqual(plan.assessment_type, PRACTICAL)
        self.assertEqual(plan.content_version, "ai-contextual-v1")
        self.assertEqual(len(plan.questions), 4)
        self.assertTrue(all(q.question_type == PRACTICAL for q in plan.questions))
        self.assertTrue(all(q.ideal_response for q in plan.questions))

        prompt = (
            str(provider.calls[0]["system_prompt"])
            + "\n"
            + str(provider.calls[0]["user_prompt"])
        )
        self.assertIn(base.target_label, prompt)
        self.assertIn("experienced", prompt)
        for private_value in (
            "Jane Doe",
            "Secret University",
            "Confidential Ltd",
            "5 years",
            "Excel",
            "Nairobi",
        ):
            self.assertNotIn(private_value, prompt)

    def test_knowledge_generation_builds_valid_multiple_choice_questions(self) -> None:
        base = build_plan(TARGET_SKILL, "computer_literacy", KNOWLEDGE)
        provider = FakeTextProvider(knowledge_payload())

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            plan = generate_contextual_assessment_plan(base, {})

        self.assertEqual(plan.assessment_type, KNOWLEDGE)
        self.assertEqual(len(plan.questions), 4)
        for question in plan.questions:
            self.assertEqual(question.question_type, KNOWLEDGE)
            self.assertEqual(len(question.options), 4)
            self.assertIn(
                question.correct_option_id,
                {option.option_id for option in question.options},
            )
            self.assertTrue(question.explanation)

        restored = question_from_snapshot(serialize_question(plan.questions[0]))
        self.assertEqual(restored.question, plan.questions[0].question)
        self.assertEqual(restored.correct_option_id, "b")

    def test_combined_generation_keeps_both_question_types(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "work_readiness", COMBINED)
        payload = {
            "assessment_name": "Combined practice",
            "description": "Knowledge and practical practice.",
            "questions": (
                knowledge_payload()["questions"][:3]
                + practical_payload()["questions"][:2]
            ),
        }
        provider = FakeTextProvider(payload)

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            plan = generate_contextual_assessment_plan(base, {})

        self.assertEqual(plan.assessment_type, COMBINED)
        self.assertEqual(len(plan.knowledge_questions), 3)
        self.assertEqual(len(plan.practical_questions), 2)

    def test_practical_ideal_response_survives_a_question_snapshot(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "communication_people", PRACTICAL)
        provider = FakeTextProvider(practical_payload())

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            plan = generate_contextual_assessment_plan(base, {})

        restored = question_from_snapshot(serialize_question(plan.questions[0]))
        self.assertTrue(restored.ideal_response)
        self.assertEqual(
            restored.ideal_response,
            plan.questions[0].ideal_response,
        )

    def test_invalid_ai_output_raises_and_allows_standard_fallback(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "communication_people", PRACTICAL)
        provider = FakeTextProvider("not valid json")

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            with self.assertRaises(SkillAssessmentValidationError):
                generate_contextual_assessment_plan(base, {})

    def test_provider_without_text_generation_is_rejected(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "communication_people", PRACTICAL)

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=object(),
        ):
            with self.assertRaises(SkillAssessmentValidationError):
                generate_contextual_assessment_plan(base, {})

    def test_too_few_questions_are_rejected(self) -> None:
        base = build_plan(TARGET_CAREER_AREA, "communication_people", PRACTICAL)
        provider = FakeTextProvider(
            {
                "assessment_name": "Too short",
                "questions": practical_payload()["questions"][:2],
            }
        )

        with patch(
            "core.ai_assessment_generator.get_ai_provider",
            return_value=provider,
        ):
            with self.assertRaises(SkillAssessmentValidationError):
                generate_contextual_assessment_plan(base, {})


if __name__ == "__main__":
    unittest.main()

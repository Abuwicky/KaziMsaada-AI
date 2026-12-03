"""Optional AI-tailored practice assessments.

The generator receives an already-built deterministic plan and replaces only
its question list. Target metadata, scoring rules, ownership handling and the
standard fallback stay in the existing assessment modules.

Privacy boundary: the AI request sends only the selected target label,
category, assessment method, a locally inferred experience band/difficulty,
and the requested question counts. It never sends a name, contact details,
education text, experience text, skills list, CV content or assessment answers.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any, Mapping
from uuid import uuid4

from .ai_client import AIError, get_ai_provider
from .skill_assessment import (
    COMBINED,
    DIFFICULTY_ADVANCED,
    DIFFICULTY_FOUNDATIONAL,
    DIFFICULTY_INTERMEDIATE,
    KNOWLEDGE,
    PRACTICAL,
    AssessmentPlan,
    AssessmentQuestion,
    AnswerOption,
    SkillAssessmentValidationError,
)

_AI_CONTENT_VERSION = "ai-contextual-v1"
_MAX_QUESTION_CHARS = 3000
_MAX_IDEAL_RESPONSE_CHARS = 2000
_MAX_OPTION_CHARS = 300
_MAX_LABEL_CHARS = 120

_QUESTION_COUNTS = {KNOWLEDGE: (4, 0), PRACTICAL: (0, 4), COMBINED: (3, 2)}


def _clean_json_response(raw_response: str) -> str:
    """Extract JSON from a response, stripping optional markdown fences."""

    text = str(raw_response or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _clean(value: Any, maximum: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:maximum]


def _infer_experience_level(profile_data: Mapping[str, Any] | None) -> str:
    """Infer a coarse band locally; profile text is never sent to the AI."""

    if not isinstance(profile_data, Mapping):
        return "early-career"

    experience = str(profile_data.get("experience") or "").casefold()
    education = str(profile_data.get("education") or "").casefold()
    combined = f"{experience} {education}"

    if any(
        marker in combined
        for marker in (
            "senior",
            "manager",
            "supervisor",
            "team lead",
            "10 years",
            "8 years",
            "7 years",
            "6 years",
            "5 years",
        )
    ):
        return "experienced"
    if any(
        marker in combined
        for marker in (
            "attachment",
            "intern",
            "graduate",
            "entry level",
            "entry-level",
            "student",
            "just starting",
            "no formal",
        )
    ):
        return "entry-level"
    return "early-career"


def _difficulty_for_experience(experience_level: str) -> str:
    level = str(experience_level or "").casefold()
    if "entry" in level or "begin" in level or "start" in level:
        return DIFFICULTY_FOUNDATIONAL
    if "experienced" in level or "senior" in level or "advance" in level:
        return DIFFICULTY_ADVANCED
    return DIFFICULTY_INTERMEDIATE


def _normalise_difficulty(value: Any, fallback: str) -> str:
    cleaned = str(value or "").strip().casefold()
    if cleaned in {
        DIFFICULTY_FOUNDATIONAL,
        "beginner",
        "entry",
        "entry-level",
    }:
        return DIFFICULTY_FOUNDATIONAL
    if cleaned in {DIFFICULTY_INTERMEDIATE, "mid", "intermediate"}:
        return DIFFICULTY_INTERMEDIATE
    if cleaned in {DIFFICULTY_ADVANCED, "advanced", "senior"}:
        return DIFFICULTY_ADVANCED
    return fallback


def _skill_id_for_label(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.casefold()).strip("_")
    return f"ai_{slug[:40]}" if slug else "ai_generated"


def _option_list(raw_options: Any) -> list[dict[str, str]]:
    if not isinstance(raw_options, list):
        return []

    options: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw_options):
        if isinstance(item, Mapping):
            option_id = _clean(
                item.get("id")
                or item.get("option_id")
                or item.get("key")
                or "",
                20,
            )
            text = _clean(
                item.get("text")
                or item.get("option")
                or item.get("label")
                or "",
                _MAX_OPTION_CHARS,
            )
        else:
            option_id = ""
            text = _clean(item, _MAX_OPTION_CHARS)

        if not option_id:
            option_id = chr(ord("a") + index)
        option_id = option_id.casefold()
        if option_id in seen_ids or not text:
            continue
        seen_ids.add(option_id)
        options.append({"id": option_id, "text": text})
        if len(options) >= 6:
            break
    return options


def _correct_option(
    raw_value: Any,
    options: list[dict[str, str]],
) -> str | None:
    candidate = _clean(raw_value, _MAX_OPTION_CHARS).casefold()
    if not candidate:
        return None
    for option in options:
        if option["id"].casefold() == candidate:
            return option["id"]
    for option in options:
        if option["text"].casefold() == candidate:
            return option["id"]
    return None


def _string_list(raw_value: Any, maximum_items: int = 6) -> list[str]:
    if isinstance(raw_value, str):
        candidates = re.split(r"[\n;]+", raw_value)
    elif isinstance(raw_value, list):
        candidates = raw_value
    else:
        return []
    values: list[str] = []
    for item in candidates:
        text = _clean(item, 300)
        if text and text.casefold() not in {value.casefold() for value in values}:
            values.append(text)
        if len(values) >= maximum_items:
            break
    return values


def _knowledge_question(
    data: Mapping[str, Any],
    *,
    base_plan: AssessmentPlan,
    difficulty: str,
) -> AssessmentQuestion | None:
    question_text = _clean(data.get("question"), _MAX_QUESTION_CHARS)
    options = _option_list(data.get("options") or data.get("answers"))
    correct_option_id = _correct_option(
        data.get("correct_option_id")
        or data.get("correct_option")
        or data.get("correct_answer"),
        options,
    )
    if not question_text or len(options) < 2 or correct_option_id is None:
        return None

    skill_label = _clean(
        data.get("skill_assessed")
        or data.get("skill_label")
        or base_plan.target_label,
        _MAX_LABEL_CHARS,
    ) or base_plan.target_label
    explanation = _clean(data.get("explanation"), 1500)
    return AssessmentQuestion(
        question_id=f"ai_{uuid4().hex[:12]}",
        skill_id=_skill_id_for_label(skill_label),
        skill_label=skill_label,
        category=base_plan.category,
        question_type=KNOWLEDGE,
        difficulty=difficulty,
        question=question_text,
        options=tuple(
            AnswerOption(option_id=item["id"], text=item["text"])
            for item in options
        ),
        correct_option_id=correct_option_id,
        explanation=explanation,
    )


def _practical_question(
    data: Mapping[str, Any],
    *,
    base_plan: AssessmentPlan,
    difficulty: str,
) -> AssessmentQuestion | None:
    question_text = _clean(
        data.get("question") or data.get("scenario"),
        _MAX_QUESTION_CHARS,
    )
    if not question_text:
        return None

    skill_label = _clean(
        data.get("skill_assessed")
        or data.get("skill_label")
        or base_plan.target_label,
        _MAX_LABEL_CHARS,
    ) or base_plan.target_label
    ideal_response = _clean(
        data.get("ideal_response")
        or data.get("model_response")
        or data.get("exemplar"),
        _MAX_IDEAL_RESPONSE_CHARS,
    )
    expected_elements = _string_list(
        data.get("expected_elements") or data.get("keywords"),
        maximum_items=6,
    )
    if not expected_elements:
        expected_elements = [
            "action or step or response",
            "professional or appropriate or practical",
        ]
    marking_criteria = _string_list(
        data.get("marking_criteria"),
        maximum_items=5,
    ) or [
        "Addresses the main issue in the scenario.",
        "Proposes a practical and professional next step.",
        f"Shows appropriate {skill_label.lower() or 'professional judgement'}.",
    ]

    return AssessmentQuestion(
        question_id=f"ai_{uuid4().hex[:12]}",
        skill_id=_skill_id_for_label(skill_label),
        skill_label=skill_label,
        category=base_plan.category,
        question_type=PRACTICAL,
        difficulty=difficulty,
        question=question_text,
        ideal_response=ideal_response,
        marking_criteria=tuple(marking_criteria),
        expected_elements=tuple(expected_elements),
    )


def _questions_from_payload(
    payload: Mapping[str, Any],
    *,
    base_plan: AssessmentPlan,
    experience_level: str,
) -> list[AssessmentQuestion]:
    raw_questions = payload.get("questions")
    if not isinstance(raw_questions, list):
        raw_questions = payload.get("scenarios")
    if not isinstance(raw_questions, list):
        raise SkillAssessmentValidationError(
            "The AI response did not contain practice questions."
        )

    default_difficulty = _difficulty_for_experience(experience_level)
    knowledge: list[AssessmentQuestion] = []
    practical: list[AssessmentQuestion] = []

    for item in raw_questions:
        if not isinstance(item, Mapping):
            continue

        raw_type = str(item.get("type") or item.get("question_type") or "").casefold()
        if raw_type in {KNOWLEDGE, "multiple_choice", "mcq"}:
            question_type = KNOWLEDGE
        elif raw_type in {PRACTICAL, "scenario", "exercise"}:
            question_type = PRACTICAL
        elif item.get("options") or item.get("answers"):
            question_type = KNOWLEDGE
        else:
            question_type = PRACTICAL

        if base_plan.assessment_type != COMBINED:
            if question_type != base_plan.assessment_type:
                continue

        difficulty = _normalise_difficulty(
            item.get("difficulty"),
            default_difficulty,
        )
        if question_type == KNOWLEDGE:
            question = _knowledge_question(
                item,
                base_plan=base_plan,
                difficulty=difficulty,
            )
            if question is not None:
                knowledge.append(question)
        else:
            question = _practical_question(
                item,
                base_plan=base_plan,
                difficulty=difficulty,
            )
            if question is not None:
                practical.append(question)

    if base_plan.assessment_type == KNOWLEDGE:
        if len(knowledge) < 3:
            raise SkillAssessmentValidationError(
                "The AI response did not contain enough valid knowledge questions."
            )
        return knowledge[:5]

    if base_plan.assessment_type == PRACTICAL:
        if len(practical) < 3:
            raise SkillAssessmentValidationError(
                "The AI response did not contain enough valid practical scenarios."
            )
        return practical[:4]

    if len(knowledge) < 2 or not practical:
        raise SkillAssessmentValidationError(
            "The AI response did not contain enough valid questions for a "
            "combined assessment."
        )
    return (knowledge[:4] + practical[:2])


def _build_prompt(
    base_plan: AssessmentPlan,
    experience_level: str,
    difficulty: str,
) -> tuple[str, str]:
    knowledge_count, practical_count = _QUESTION_COUNTS.get(
        base_plan.assessment_type,
        (3, 2),
    )
    if base_plan.assessment_type == KNOWLEDGE:
        count_line = f"Create exactly {knowledge_count} multiple-choice knowledge questions."
    elif base_plan.assessment_type == PRACTICAL:
        count_line = f"Create exactly {practical_count} practical workplace scenarios."
    else:
        count_line = (
            f"Create exactly {knowledge_count} multiple-choice knowledge questions "
            f"and {practical_count} practical workplace scenarios."
        )

    system_prompt = (
        "You are a careful vocational practice-assessment writer. Return only "
        "valid JSON. Do not include a candidate name, contact details, school "
        "names, employers, dates, or invented personal facts. Do not ask about "
        "protected characteristics. Questions are practice only: do not claim "
        "certification, a pass/fail result, or an employer decision. Keep the "
        "content realistic for the target field and experience band."
    )
    user_prompt = (
        "Create a short practice assessment.\n\n"
        f"Target: {json.dumps(base_plan.target_label, ensure_ascii=False)}\n"
        f"Category: {json.dumps(base_plan.category, ensure_ascii=False)}\n"
        f"Method: {base_plan.assessment_type}\n"
        f"Experience band: {experience_level}\n"
        f"Difficulty: {difficulty}\n\n"
        f"{count_line}\n\n"
        "Use this exact JSON shape:\n"
        "{\n"
        '  "assessment_name": "short name",\n'
        '  "description": "one or two sentences",\n'
        '  "questions": [\n'
        "    {\n"
        '      "type": "knowledge",\n'
        '      "question": "question text",\n'
        '      "skill_assessed": "specific skill",\n'
        '      "difficulty": "foundational|intermediate|advanced",\n'
        '      "options": [\n'
        '        {"id": "a", "text": "option text"},\n'
        '        {"id": "b", "text": "option text"},\n'
        '        {"id": "c", "text": "option text"},\n'
        '        {"id": "d", "text": "option text"}\n'
        "      ],\n"
        '      "correct_option_id": "a",\n'
        '      "explanation": "why the answer is right"\n'
        "    },\n"
        "    {\n"
        '      "type": "practical",\n'
        '      "question": "detailed workplace scenario",\n'
        '      "skill_assessed": "specific skill",\n'
        '      "difficulty": "foundational|intermediate|advanced",\n'
        '      "ideal_response": "a short professional example answer",\n'
        '      "expected_elements": ["keyword or keyword", "keyword"],\n'
        '      "marking_criteria": ["criterion one", "criterion two"]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "Every knowledge question needs 4 distinct options and a valid "
        "correct_option_id. Every practical scenario needs at least two "
        "expected_elements. Do not add commentary outside the JSON."
    )
    return system_prompt, user_prompt


def generate_contextual_assessment_plan(
    base_plan: AssessmentPlan,
    profile_data: Mapping[str, Any] | None = None,
) -> AssessmentPlan:
    """Return the base plan with AI-tailored questions, or raise safely.

    The caller keeps the deterministic plan and uses it when this function
    raises. No personal profile text is included in the AI request.
    """

    if not isinstance(base_plan, AssessmentPlan) or not base_plan.questions:
        raise SkillAssessmentValidationError(
            "A valid standard assessment plan is required before AI generation."
        )
    if base_plan.assessment_type not in _QUESTION_COUNTS:
        raise SkillAssessmentValidationError(
            "AI generation is not available for that assessment method."
        )

    try:
        provider = get_ai_provider()
    except AIError as error:
        raise SkillAssessmentValidationError(
            "The configured AI provider could not start."
        ) from error
    if not provider or not callable(getattr(provider, "generate_text", None)):
        raise SkillAssessmentValidationError(
            "The configured AI provider does not support assessment generation."
        )

    experience_level = _infer_experience_level(profile_data)
    difficulty = _difficulty_for_experience(experience_level)
    system_prompt, user_prompt = _build_prompt(
        base_plan,
        experience_level,
        difficulty,
    )

    try:
        raw_response = provider.generate_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.35,
        )
        if not isinstance(raw_response, str):
            raw_response = json.dumps(raw_response, ensure_ascii=False)
        payload = json.loads(_clean_json_response(raw_response))
    except (AIError, json.JSONDecodeError, TypeError, ValueError) as error:
        raise SkillAssessmentValidationError(
            "AI generation did not return usable questions. The standard "
            "assessment bank will be used."
        ) from error
    except Exception as error:
        raise SkillAssessmentValidationError(
            "AI generation is temporarily unavailable. The standard assessment "
            "bank will be used."
        ) from error

    if not isinstance(payload, Mapping):
        raise SkillAssessmentValidationError(
            "AI generation returned an unexpected response."
        )

    questions = _questions_from_payload(
        payload,
        base_plan=base_plan,
        experience_level=experience_level,
    )
    if not questions:
        raise SkillAssessmentValidationError(
            "AI generation did not produce usable questions."
        )

    assessment_name = _clean(payload.get("assessment_name"), 160)
    description = _clean(payload.get("description"), 600)
    if not assessment_name:
        assessment_name = f"AI-tailored: {base_plan.assessment_name}"
    else:
        assessment_name = f"AI-tailored: {assessment_name}"
    if not description:
        description = (
            f"AI-generated practice questions for {base_plan.target_label}. "
            "They are practice material, not a formal assessment."
        )

    return replace(
        base_plan,
        assessment_name=assessment_name,
        description=description,
        content_version=_AI_CONTENT_VERSION,
        questions=tuple(questions),
    )


generate_ai_assessment_plan = generate_contextual_assessment_plan


__all__ = [
    "generate_ai_assessment_plan",
    "generate_contextual_assessment_plan",
]

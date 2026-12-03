"""SQLite persistence for guided skill assessments.

Uses the existing KaziMsaada AI database and follows the connection and
ownership conventions of the workspace store. All functions accept an
optional ``db_path`` so tests never open the live database.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .database import get_database_connection
from .skill_assessment import (
    KNOWLEDGE,
    PRACTICAL,
    STATUS_COMPLETED,
    STATUS_IN_PROGRESS,
    STATUSES,
    AssessmentPlan,
    AssessmentQuestion,
    SkillAssessmentError,
    SkillAssessmentValidationError,
    build_plan,
    difficulty_weight,
    evaluate_practical_response,
    get_question,
    proficiency_band,
    question_from_snapshot,
    score_knowledge_question,
    score_to_percentage,
    score_to_weighted_percentage,
    serialize_question,
)
from .workspace import get_current_owner_id, normalize_owner_id


class SkillAssessmentNotFound(SkillAssessmentError, LookupError):
    """Raised when an assessment does not exist or is not owned by the profile."""


class DuplicateAssessmentResponse(SkillAssessmentError):
    """Raised when a question has already been submitted for an assessment."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def _owner_id() -> str:
    return normalize_owner_id(get_current_owner_id())


def _json_load(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (json.JSONDecodeError, TypeError, ValueError):
        return default


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _clean_text(value: Any, name: str, maximum: int) -> str:
    text = str(value or "").strip()
    if not text:
        raise SkillAssessmentValidationError(f"{name} is required.")
    if len(text) > maximum:
        raise SkillAssessmentValidationError(
            f"{name} must be {maximum} characters or fewer."
        )
    return text


def _clean_non_negative_int(value: Any, name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SkillAssessmentValidationError(
            f"{name} must be a non-negative number."
        )
    parsed = int(value)
    if parsed < 0:
        raise SkillAssessmentValidationError(
            f"{name} cannot be negative."
        )
    return parsed


def _row_get(row: Any, column: str, default: Any = None) -> Any:
    """Safely get a column value, handling dicts, sqlite3.Row, tuples, or None."""
    if row is None:
        return default
    try:
        return row[column]
    except (KeyError, IndexError, TypeError):
        return default


def _assessment_from_row(row: sqlite3.Row) -> dict[str, Any]:
    assessment = dict(row)
    question_ids = _json_load(_row_get(row, "question_ids"), [])
    assessment["question_ids"] = (
        question_ids if isinstance(question_ids, list) else []
    )
    snapshots = _json_load(_row_get(row, "question_snapshot_json"), [])
    assessment["question_snapshot_json"] = (
        snapshots if isinstance(snapshots, list) else []
    )
    assessment["response_count"] = int(_row_get(row, "response_count") or 0)
    assessment["attempt_number"] = int(_row_get(row, "attempt_number") or 1)
    time_spent = _row_get(row, "time_spent_seconds")
    if time_spent is not None:
        assessment["time_spent_seconds"] = int(time_spent)
    score_val = _row_get(row, "score")
    if score_val is not None:
        assessment["score"] = float(score_val)
    return assessment


def _resolve_question_from_row(
    assessment_row: Any,
    question_id: str,
) -> AssessmentQuestion | None:
    """Safely resolve a question from the assessment row snapshot or fallback bank."""
    if assessment_row is None:
        return get_question(question_id)

    raw_snapshots = _row_get(assessment_row, "question_snapshot_json")
    snapshots = _json_load(raw_snapshots, [])

    if isinstance(snapshots, list):
        for item in snapshots:
            if isinstance(item, dict) and str(item.get("question_id")) == question_id:
                return question_from_snapshot(item)

    # Fallback to live bank if not found in snapshot
    return get_question(question_id)


def _validate_profile(
    connection: sqlite3.Connection,
    profile_id: str,
) -> None:
    row = connection.execute(
        "SELECT 1 FROM job_seekers WHERE profile_id = ? AND owner_id = ?",
        (profile_id, _owner_id()),
    ).fetchone()
    if row is None:
        raise SkillAssessmentValidationError(
            "The active profile could not be found."
        )


def _get_owned_assessment_row(
    connection: sqlite3.Connection,
    assessment_id: str,
    profile_id: str,
) -> sqlite3.Row:
    row = connection.execute(
        """
        SELECT a.*
        FROM skill_assessments a
        JOIN job_seekers p ON p.profile_id = a.profile_id
        WHERE a.assessment_id = ? AND a.profile_id = ? AND p.owner_id = ?
        """,
        (assessment_id, profile_id, _owner_id()),
    ).fetchone()
    if row is None:
        raise SkillAssessmentNotFound(
            "That skill assessment could not be found for this profile."
        )
    return row


def create_assessment(
    profile_id: str,
    plan: AssessmentPlan,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Create a new in-progress attempt with a frozen question snapshot."""
    profile_id = _clean_text(profile_id, "Profile", 80)
    if not isinstance(plan, AssessmentPlan):
        raise SkillAssessmentValidationError(
            "A valid assessment plan is required."
        )
    if not plan.questions:
        raise SkillAssessmentValidationError(
            "At least one assessment question is required."
        )

    assessment_id = str(uuid4())
    now = _now()
    question_ids = [question.question_id for question in plan.questions]
    snapshots = [serialize_question(question) for question in plan.questions]

    with get_database_connection(db_path) as connection:
        _validate_profile(connection, profile_id)
        prior_row = connection.execute(
            """
            SELECT COALESCE(MAX(attempt_number), 0) AS max_attempt
            FROM skill_assessments
            WHERE profile_id = ?
              AND assessment_key = ?
              AND assessment_type = ?
              AND content_version = ?
            """,
            (
                profile_id,
                plan.assessment_key,
                plan.assessment_type,
                plan.content_version,
            ),
        ).fetchone()
        attempt_number = int(prior_row["max_attempt"] or 0) + 1

        connection.execute(
            """
            INSERT INTO skill_assessments (
                assessment_id,
                profile_id,
                assessment_name,
                assessment_type,
                assessment_key,
                target_type,
                target_id,
                skill_category,
                content_version,
                attempt_number,
                question_ids,
                question_snapshot_json,
                status,
                score,
                proficiency_level,
                time_spent_seconds,
                started_at,
                completed_at,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                assessment_id,
                profile_id,
                plan.assessment_name,
                plan.assessment_type,
                plan.assessment_key,
                plan.target_type,
                plan.target_id,
                plan.category,
                plan.content_version,
                attempt_number,
                _json_dump(question_ids),
                _json_dump(snapshots),
                STATUS_IN_PROGRESS,
                None,
                None,
                None,
                now,
                None,
                now,
                now,
            ),
        )

    assessment = get_assessment(assessment_id, profile_id, db_path=db_path)
    if assessment is None:
        raise SkillAssessmentError(
            "The skill assessment could not be loaded after saving."
        )
    return assessment


def get_assessment(
    assessment_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return one assessment only when it belongs to the active owner."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)

    with get_database_connection(db_path) as connection:
        row = connection.execute(
            """
            SELECT
                a.*,
                (
                    SELECT COUNT(*)
                    FROM skill_assessment_responses r
                    WHERE r.assessment_id = a.assessment_id
                ) AS response_count
            FROM skill_assessments a
            JOIN job_seekers p ON p.profile_id = a.profile_id
            WHERE a.assessment_id = ? AND a.profile_id = ? AND p.owner_id = ?
            """,
            (assessment_id, profile_id, _owner_id()),
        ).fetchone()

    return _assessment_from_row(row) if row else None


def list_assessments(
    profile_id: str,
    status: str | None = None,
    assessment_key: str | None = None,
    assessment_type: str | None = None,
    content_version: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return this profile's assessments, newest first."""
    profile_id = _clean_text(profile_id, "Profile", 80)
    if status is not None and status not in STATUSES:
        raise SkillAssessmentValidationError(
            "Unknown skill-assessment status."
        )

    query = """
        SELECT
            a.*,
            (
                SELECT COUNT(*)
                FROM skill_assessment_responses r
                WHERE r.assessment_id = a.assessment_id
            ) AS response_count
        FROM skill_assessments a
        JOIN job_seekers p ON p.profile_id = a.profile_id
        WHERE a.profile_id = ? AND p.owner_id = ?
    """
    params: list[Any] = [profile_id, _owner_id()]

    if status is not None:
        query += " AND a.status = ?"
        params.append(status)
    if assessment_key is not None:
        query += " AND a.assessment_key = ?"
        params.append(assessment_key)
    if assessment_type is not None:
        query += " AND a.assessment_type = ?"
        params.append(assessment_type)
    if content_version is not None:
        query += " AND a.content_version = ?"
        params.append(content_version)

    query += " ORDER BY a.started_at DESC, a.created_at DESC"

    with get_database_connection(db_path) as connection:
        rows = connection.execute(query, tuple(params)).fetchall()

    return [_assessment_from_row(row) for row in rows]


def get_assessment_questions(
    assessment_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
) -> list[AssessmentQuestion]:
    """Return questions from the assessment snapshot (or live bank fallback)."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)

    with get_database_connection(db_path) as connection:
        try:
            row = _get_owned_assessment_row(connection, assessment_id, profile_id)
        except SkillAssessmentNotFound:
            return []  # Gracefully return empty so UI can show a friendly message

        question_ids = _json_load(_row_get(row, "question_ids"), [])

        # INTELLIGENT FALLBACK: If question_ids is missing/empty (legacy data),
        # regenerate the questions on the fly using the assessment's target metadata.
        if not isinstance(question_ids, list) or not question_ids:
            assessment_key = _row_get(row, "assessment_key")
            assessment_type = _row_get(row, "assessment_type")
            content_version = _row_get(row, "content_version")

            if assessment_key and assessment_type:
                try:
                    # assessment_key is formatted as "target_type:target_id"
                    parts = str(assessment_key).split(":", 1)
                    if len(parts) == 2:
                        target_type, target_id = parts
                        plan = build_plan(
                            target_type,
                            target_id,
                            assessment_type,
                        )
                        return list(plan.questions)
                except Exception:
                    pass
            return []

        questions: list[AssessmentQuestion] = []
        for q_id in question_ids:
            resolved = _resolve_question_from_row(row, str(q_id))
            if resolved is not None:
                questions.append(resolved)
        return questions


def get_responses(
    assessment_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return this profile's responses in assessment order."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)

    with get_database_connection(db_path) as connection:
        _get_owned_assessment_row(connection, assessment_id, profile_id)
        rows = connection.execute(
            """
            SELECT *
            FROM skill_assessment_responses
            WHERE assessment_id = ?
            ORDER BY question_order, created_at
            """,
            (assessment_id,),
        ).fetchall()

    return [_response_from_row(row) for row in rows]


def _response_from_row(row: sqlite3.Row) -> dict[str, Any]:
    response = dict(row)
    response["feedback"] = _json_load(_row_get(row, "feedback"), {})
    correct = response.get("is_correct")
    if correct is not None:
        response["is_correct"] = bool(correct)
    time_spent = _row_get(row, "time_spent_seconds")
    if time_spent is not None:
        response["time_spent_seconds"] = int(time_spent)
    return response


def get_response(
    assessment_id: str,
    profile_id: str,
    question_id: str,
    db_path: str | Path | None = None,
) -> dict[str, Any] | None:
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)
    question_id = _clean_text(question_id, "Question", 120)

    with get_database_connection(db_path) as connection:
        _get_owned_assessment_row(connection, assessment_id, profile_id)
        row = connection.execute(
            """
            SELECT *
            FROM skill_assessment_responses
            WHERE assessment_id = ? AND question_id = ?
            """,
            (assessment_id, question_id),
        ).fetchone()

    return _response_from_row(row) if row else None


def save_response(
    assessment_id: str,
    profile_id: str,
    question_id: str,
    response_text: str = "",
    selected_answer: str | None = None,
    time_spent_seconds: int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Save one response with deterministic marking where applicable."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)
    question_id = _clean_text(question_id, "Question", 120)
    elapsed = _clean_non_negative_int(time_spent_seconds, "Time spent")

    response_id = str(uuid4())
    now = _now()

    try:
        with get_database_connection(db_path) as connection:
            assessment_row = _get_owned_assessment_row(
                connection, assessment_id, profile_id
            )
            if assessment_row["status"] != STATUS_IN_PROGRESS:
                raise SkillAssessmentValidationError(
                    "This assessment is already complete."
                )

            question_ids = _json_load(_row_get(assessment_row, "question_ids"), [])
            if not isinstance(question_ids, list):
                question_ids = []
            if question_id not in question_ids:
                raise SkillAssessmentValidationError(
                    "That question is not part of this assessment."
                )

            question = _resolve_question_from_row(assessment_row, question_id)
            if question is None:
                raise SkillAssessmentValidationError(
                    "That assessment question is no longer available."
                )

            duplicate = connection.execute(
                """
                SELECT 1
                FROM skill_assessment_responses
                WHERE assessment_id = ? AND question_id = ?
                """,
                (assessment_id, question_id),
            ).fetchone()
            if duplicate:
                raise DuplicateAssessmentResponse(
                    "This question has already been answered in this assessment."
                )

            if question.question_type == KNOWLEDGE:
                result = score_knowledge_question(
                    question, str(selected_answer or "")
                )
                cleaned_response_text = ""
                selected: str | None = str(selected_answer or "").strip()
            elif question.question_type == PRACTICAL:
                result = evaluate_practical_response(question, response_text)
                cleaned_response_text = str(response_text or "").strip()
                selected = None
            else:
                raise SkillAssessmentValidationError(
                    "Unsupported assessment question type."
                )

            is_correct = result.get("is_correct")
            stored_correct = (
                None
                if is_correct is None
                else (1 if is_correct is True else 0)
            )
            question_order = question_ids.index(question_id)

            connection.execute(
                """
                INSERT INTO skill_assessment_responses (
                    response_id,
                    assessment_id,
                    question_id,
                    question_text,
                    question_type,
                    question_order,
                    response_text,
                    selected_answer,
                    is_correct,
                    score_awarded,
                    feedback,
                    time_spent_seconds,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    response_id,
                    assessment_id,
                    question_id,
                    question.question,
                    question.question_type,
                    question_order,
                    cleaned_response_text,
                    selected,
                    stored_correct,
                    result.get("score_awarded"),
                    _json_dump(result.get("feedback") or {}),
                    elapsed,
                    now,
                ),
            )
    except sqlite3.IntegrityError as error:
        raise DuplicateAssessmentResponse(
            "This question has already been answered in this assessment."
        ) from error

    saved = get_response(
        assessment_id,
        profile_id,
        question_id,
        db_path=db_path,
    )
    if saved is None:
        raise SkillAssessmentError(
            "The assessment response could not be loaded after saving."
        )
    return saved


def complete_assessment(
    assessment_id: str,
    profile_id: str,
    time_spent_seconds: int | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """Mark a fully answered attempt complete and store its score."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)
    total_elapsed = _clean_non_negative_int(
        time_spent_seconds, "Total time spent"
    )

    with get_database_connection(db_path) as connection:
        assessment_row = _get_owned_assessment_row(
            connection, assessment_id, profile_id
        )

        if assessment_row["status"] != STATUS_COMPLETED:
            question_ids = _json_load(_row_get(assessment_row, "question_ids"), [])
            if not isinstance(question_ids, list) or not question_ids:
                raise SkillAssessmentValidationError(
                    "This assessment has no questions to complete."
                )

            response_rows = connection.execute(
                """
                SELECT *
                FROM skill_assessment_responses
                WHERE assessment_id = ?
                ORDER BY question_order, created_at
                """,
                (assessment_id,),
            ).fetchall()
            answered_ids = {str(row["question_id"]) for row in response_rows}
            missing = [
                q_id
                for q_id in question_ids
                if str(q_id) not in answered_ids
            ]
            if missing:
                raise SkillAssessmentValidationError(
                    "Answer every question before finishing the assessment."
                )

            knowledge_rows = [
                row
                for row in response_rows
                if str(row["question_type"]) == KNOWLEDGE
            ]
            if knowledge_rows:
                total_weight = 0.0
                earned_weight = 0.0
                for row in knowledge_rows:
                    q_obj = _resolve_question_from_row(
                        assessment_row, str(row["question_id"])
                    )
                    w = difficulty_weight(
                        q_obj.difficulty if q_obj else None
                    )
                    total_weight += w
                    if bool(row["is_correct"]):
                        earned_weight += w
                score: float | None = score_to_weighted_percentage(
                    earned_weight, total_weight
                )
            else:
                score = None

            band = proficiency_band(score)
            proficiency_level = band["label"] if band else None

            computed_elapsed = total_elapsed
            if computed_elapsed is None:
                recorded = [
                    int(r["time_spent_seconds"])
                    for r in response_rows
                    if r["time_spent_seconds"] is not None
                ]
                if recorded:
                    computed_elapsed = sum(recorded)

            now = _now()
            connection.execute(
                """
                UPDATE skill_assessments
                SET
                    status = ?,
                    score = ?,
                    proficiency_level = ?,
                    time_spent_seconds = COALESCE(?, time_spent_seconds),
                    completed_at = ?,
                    updated_at = ?
                WHERE assessment_id = ? AND profile_id = ?
                """,
                (
                    STATUS_COMPLETED,
                    score,
                    proficiency_level,
                    computed_elapsed,
                    now,
                    now,
                    assessment_id,
                    profile_id,
                ),
            )

    completed = get_assessment(assessment_id, profile_id, db_path=db_path)
    if completed is None:
        raise SkillAssessmentNotFound(
            "That skill assessment could not be found after completion."
        )
    return completed


def list_comparable_assessments(
    profile_id: str,
    assessment_key: str,
    assessment_type: str,
    content_version: str,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return completed, scored attempts using the same content and method."""
    attempts = list_assessments(
        profile_id,
        status=STATUS_COMPLETED,
        assessment_key=assessment_key,
        assessment_type=assessment_type,
        content_version=content_version,
        db_path=db_path,
    )
    return [
        attempt for attempt in attempts if attempt.get("score") is not None
    ]


def delete_assessment(
    assessment_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
) -> bool:
    """Delete one attempt for an owned profile."""
    assessment_id = _clean_text(assessment_id, "Assessment", 80)
    profile_id = _clean_text(profile_id, "Profile", 80)

    with get_database_connection(db_path) as connection:
        _get_owned_assessment_row(connection, assessment_id, profile_id)
        cursor = connection.execute(
            """
            DELETE FROM skill_assessments
            WHERE assessment_id = ? AND profile_id = ?
            """,
            (assessment_id, profile_id),
        )
    return cursor.rowcount == 1


__all__ = [
    "DuplicateAssessmentResponse",
    "SkillAssessmentNotFound",
    "complete_assessment",
    "create_assessment",
    "delete_assessment",
    "get_assessment",
    "get_assessment_questions",
    "get_response",
    "get_responses",
    "list_assessments",
    "list_comparable_assessments",
    "save_response",
]
"""Owner-scoped job application records and CV snapshots."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from .database import get_database_connection
from .workspace import get_current_owner_id, normalize_owner_id

APPLICATION_STATUSES = (
    "draft",
    "applied",
    "interview",
    "offered",
    "rejected",
    "withdrawn",
)
MAX_JOB_AD_CHARS = 100_000
MAX_SNAPSHOT_JSON_CHARS = 500_000


class CvApplicationError(ValueError):
    """Raised when an application record is invalid or unavailable."""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _require_owned_profile(
    connection: sqlite3.Connection,
    profile_id: str,
    owner_id: str,
) -> None:
    row = connection.execute(
        "SELECT 1 FROM job_seekers WHERE profile_id = ? AND owner_id = ?",
        (profile_id, owner_id),
    ).fetchone()
    if row is None:
        raise CvApplicationError("The active profile could not be found.")


def _decode_snapshot(row: sqlite3.Row) -> dict[str, Any]:
    try:
        snapshot = json.loads(row["cv_snapshot_json"])
    except (TypeError, ValueError, json.JSONDecodeError) as error:
        raise CvApplicationError("The saved CV snapshot is invalid.") from error
    if not isinstance(snapshot, dict):
        raise CvApplicationError("The saved CV snapshot is invalid.")

    record = dict(row)
    record.pop("cv_snapshot_json", None)
    record["cv_snapshot"] = snapshot
    return record


def save_cv_application(
    profile_id: str,
    target_role: str,
    job_ad: str,
    cv_snapshot: dict[str, Any],
    *,
    employer: str = "",
    status: str = "draft",
    application_id: str | None = None,
    db_path: str | Path | None = None,
    owner_id: str | None = None,
) -> dict[str, Any]:
    """Create or update an application and preserve its CV snapshot."""

    role = str(target_role or "").strip()
    advert = str(job_ad or "").strip()
    company = str(employer or "").strip()
    state = str(status or "").strip().casefold()
    if not role:
        raise CvApplicationError("Enter a target role before saving this application.")
    if not advert:
        raise CvApplicationError("Add the job advert before saving this application.")
    if len(advert) > MAX_JOB_AD_CHARS:
        raise CvApplicationError("The job advert is too long to save.")
    if state not in APPLICATION_STATUSES:
        raise CvApplicationError("Choose a valid application status.")
    if not isinstance(cv_snapshot, dict):
        raise CvApplicationError("The CV snapshot is not valid.")

    try:
        snapshot_json = json.dumps(cv_snapshot, ensure_ascii=False)
    except (TypeError, ValueError) as error:
        raise CvApplicationError("The CV snapshot could not be serialized.") from error
    if len(snapshot_json) > MAX_SNAPSHOT_JSON_CHARS:
        raise CvApplicationError("The CV snapshot is too large to save.")

    owner = normalize_owner_id(owner_id or get_current_owner_id())
    record_id = str(application_id or uuid4())
    now = _now()

    with get_database_connection(db_path) as connection:
        _require_owned_profile(connection, str(profile_id), owner)
        if application_id:
            cursor = connection.execute(
                """
                UPDATE cv_applications
                SET employer = ?, target_role = ?, job_ad = ?, status = ?,
                    cv_snapshot_json = ?, updated_at = ?
                WHERE application_id = ? AND profile_id = ? AND owner_id = ?
                """,
                (
                    company,
                    role,
                    advert,
                    state,
                    snapshot_json,
                    now,
                    record_id,
                    str(profile_id),
                    owner,
                ),
            )
            if cursor.rowcount != 1:
                raise CvApplicationError("The saved application could not be found.")
        else:
            connection.execute(
                """
                INSERT INTO cv_applications (
                    application_id, profile_id, owner_id, employer, target_role,
                    job_ad, status, cv_snapshot_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    str(profile_id),
                    owner,
                    company,
                    role,
                    advert,
                    state,
                    snapshot_json,
                    now,
                    now,
                ),
            )

        row = connection.execute(
            """
            SELECT *
            FROM cv_applications
            WHERE application_id = ? AND profile_id = ? AND owner_id = ?
            """,
            (record_id, str(profile_id), owner),
        ).fetchone()

    return _decode_snapshot(row)


def list_cv_applications(
    profile_id: str,
    db_path: str | Path | None = None,
    *,
    owner_id: str | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """List application metadata for one owned profile, newest first.

    Pass ``status`` to return only records in that application state.
    """

    owner = normalize_owner_id(owner_id or get_current_owner_id())
    query = """
        SELECT application_id, employer, target_role, status, created_at, updated_at
        FROM cv_applications
        WHERE profile_id = ? AND owner_id = ?
    """
    params: list[Any] = [str(profile_id), owner]
    if status is not None:
        state = str(status).strip().casefold()
        if state not in APPLICATION_STATUSES:
            raise CvApplicationError("Choose a valid application status.")
        query += " AND status = ?"
        params.append(state)
    query += " ORDER BY updated_at DESC"

    with get_database_connection(db_path) as connection:
        _require_owned_profile(connection, str(profile_id), owner)
        rows = connection.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def application_status_counts(
    profile_id: str,
    db_path: str | Path | None = None,
    *,
    owner_id: str | None = None,
) -> dict[str, int]:
    """Return a count for every application status for one owned profile."""

    owner = normalize_owner_id(owner_id or get_current_owner_id())
    counts = {status: 0 for status in APPLICATION_STATUSES}
    with get_database_connection(db_path) as connection:
        _require_owned_profile(connection, str(profile_id), owner)
        rows = connection.execute(
            """
            SELECT status, COUNT(*) AS total
            FROM cv_applications
            WHERE profile_id = ? AND owner_id = ?
            GROUP BY status
            """,
            (str(profile_id), owner),
        ).fetchall()
    for row in rows:
        status = str(row["status"]).casefold()
        if status in counts:
            counts[status] = int(row["total"])
    return counts


def update_cv_application_status(
    application_id: str,
    profile_id: str,
    status: str,
    db_path: str | Path | None = None,
    *,
    owner_id: str | None = None,
) -> dict[str, Any]:
    """Change only the status of an owned application; return the fresh record."""

    state = str(status or "").strip().casefold()
    if state not in APPLICATION_STATUSES:
        raise CvApplicationError("Choose a valid application status.")
    owner = normalize_owner_id(owner_id or get_current_owner_id())
    now = _now()

    with get_database_connection(db_path) as connection:
        _require_owned_profile(connection, str(profile_id), owner)
        cursor = connection.execute(
            """
            UPDATE cv_applications
            SET status = ?, updated_at = ?
            WHERE application_id = ? AND profile_id = ? AND owner_id = ?
            """,
            (state, now, str(application_id), str(profile_id), owner),
        )
        if cursor.rowcount != 1:
            raise CvApplicationError("The saved application could not be found.")
        row = connection.execute(
            """
            SELECT *
            FROM cv_applications
            WHERE application_id = ? AND profile_id = ? AND owner_id = ?
            """,
            (str(application_id), str(profile_id), owner),
        ).fetchone()
    return _decode_snapshot(row)


def delete_cv_application(
    application_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
    *,
    owner_id: str | None = None,
) -> bool:
    """Delete one owned application record. Returns whether a row was removed."""

    owner = normalize_owner_id(owner_id or get_current_owner_id())
    with get_database_connection(db_path) as connection:
        _require_owned_profile(connection, str(profile_id), owner)
        cursor = connection.execute(
            """
            DELETE FROM cv_applications
            WHERE application_id = ? AND profile_id = ? AND owner_id = ?
            """,
            (str(application_id), str(profile_id), owner),
        )
    return cursor.rowcount == 1


def load_cv_application(
    application_id: str,
    profile_id: str,
    db_path: str | Path | None = None,
    *,
    owner_id: str | None = None,
) -> dict[str, Any] | None:
    """Load one application only when it belongs to the active owner/profile."""

    owner = normalize_owner_id(owner_id or get_current_owner_id())
    with get_database_connection(db_path) as connection:
        row = connection.execute(
            """
            SELECT *
            FROM cv_applications
            WHERE application_id = ? AND profile_id = ? AND owner_id = ?
            """,
            (str(application_id), str(profile_id), owner),
        ).fetchone()
    return _decode_snapshot(row) if row else None


__all__ = [
    "APPLICATION_STATUSES",
    "CvApplicationError",
    "application_status_counts",
    "delete_cv_application",
    "list_cv_applications",
    "load_cv_application",
    "save_cv_application",
    "update_cv_application_status",
]

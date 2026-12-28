"""Cached, read-only database queries for the dashboard.

Queries read only the columns they show and filter in SQLite. Task results can hold a
document's full text, so they are loaded for one document at a time.
"""

import asyncio
import os
import re
from dataclasses import dataclass
from datetime import datetime

import pandas as pd
import streamlit as st
from sqlalchemy import and_, column, func, or_, table, text
from sqlmodel import select

from src.core.analyzer_names import (
    ESTATE_ANALYZER_NAME,
    LOCK_DETECTOR_NAME,
    PASSWORD_EXTRACTOR_NAME,
    PII_HARVESTER_NAME,
    VISION_ANALYZER_NAME,
)
from src.db import engine as db_engine
from src.db.fts import fts_phrase, search_fts
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.ui.file_types import file_kind
from src.ui.status import document_status_label

# A content search lists only its best matches. Common words match most of a catalog.
MAX_CONTENT_MATCHES = 1000

# Stands for a failure that was saved without a message, in lists and in the error filter.
NO_ERROR_MESSAGE = "(no message)"


def _result_condition(sql_condition: str):
    """Build a condition on result_data's JSON that is false for missing or bad JSON."""
    return text(f"CASE WHEN json_valid(result_data) THEN {sql_condition} ELSE 0 END")


def _is_set(json_path: str) -> str:
    """SQL for "this JSON value is present and not empty"."""
    return (
        f"COALESCE(json_extract(result_data, '{json_path}'), '') "
        "NOT IN ('', '[]', '{}', 0)"
    )


# Each smart filter is a list of (task names, condition); a document matches the filter
# if any of its tasks meets any of the conditions.
SMART_FILTERS = {
    "Estate": [
        ([ESTATE_ANALYZER_NAME], _is_set("$.is_estate_document")),
    ],
    "NSFW": [
        # Use the score, not is_sfw: VisionAnalyzer also saves is_sfw=false when the
        # model's reply had no usable rating. 5 is that plugin's NSFW threshold.
        (
            [VISION_ANALYZER_NAME],
            "json_extract(result_data, '$.adult_content_score') >= 5",
        ),
    ],
    "Passwords": [
        ([PASSWORD_EXTRACTOR_NAME], _is_set("$.passwords")),
        (
            [PII_HARVESTER_NAME],
            f"({_is_set('$.pii.passwords')} OR {_is_set('$.pii.secrets')})",
        ),
    ],
    "Locked": [
        ([LOCK_DETECTOR_NAME], _is_set("$.lock")),
    ],
}


@dataclass(frozen=True)
class FileFilters:
    """The filters of the Files page. An empty value means "don't filter on this"."""

    content: str = ""
    path: str = ""
    kinds: tuple[str, ...] = ()
    smart: tuple[str, ...] = ()
    document_statuses: tuple[str, ...] = ()
    task_statuses: tuple[str, ...] = ()
    failed_task: str | None = None
    error: str = ""


def _run(statement, fetch):
    """Run one statement in its own session and return fetch(result)."""

    async def _fetch():
        async with db_engine.async_session_maker() as session:
            return fetch(await session.execute(statement))

    return asyncio.run(_fetch())


def _smart_condition(name: str):
    """Condition on AnalysisTask for one smart filter."""
    return or_(
        *(
            and_(AnalysisTask.task_name.in_(task_names), _result_condition(condition))
            for task_names, condition in SMART_FILTERS[name]
        )
    )


def _document_conditions(filters: FileFilters) -> list:
    """Conditions on Document for every filter except the content search."""

    def has_task(*conditions):
        return Document.id.in_(select(AnalysisTask.document_id).where(*conditions))

    conditions = []
    if filters.path:
        conditions.append(Document.path.contains(filters.path, autoescape=True))
    if filters.kinds:
        mime_types = [
            mime_type
            for mime_type in fetch_mime_type_counts()
            if file_kind(mime_type) in filters.kinds
        ]
        conditions.append(func.coalesce(Document.mime_type, "").in_(mime_types))
    if filters.document_statuses:
        conditions.append(Document.status.in_(filters.document_statuses))
    if filters.task_statuses:
        conditions.append(has_task(AnalysisTask.status.in_(filters.task_statuses)))
    if filters.failed_task or filters.error:
        failed = [AnalysisTask.status == TaskStatus.FAILED]
        if filters.failed_task:
            failed.append(AnalysisTask.task_name == filters.failed_task)
        if filters.error == NO_ERROR_MESSAGE:
            failed.append(
                func.trim(func.coalesce(AnalysisTask.error_message, "")) == ""
            )
        elif filters.error:
            failed.append(
                AnalysisTask.error_message.contains(filters.error, autoescape=True)
            )
        conditions.append(has_task(*failed))
    conditions.extend(has_task(_smart_condition(name)) for name in filters.smart)
    return conditions


@st.cache_data(ttl=60, max_entries=20, show_spinner=False)
def fetch_files(filters: FileFilters) -> tuple[pd.DataFrame, int]:
    """Return the matching files, one row each, and how many files match in total.

    A content search returns its best matches first, at most MAX_CONTENT_MATCHES of them.
    Without one, every match is returned, last added first.
    """
    columns = (
        Document.id,
        Document.path,
        Document.mime_type,
        Document.status,
        Document.file_size,
        Document.mtime,
    )
    conditions = _document_conditions(filters)
    if filters.content:
        fts = table("document_fts", column("rowid"), column("rank"))
        matches = fts.join(Document, Document.id == fts.c.rowid)
        conditions.append(
            text("document_fts MATCH :phrase").bindparams(
                phrase=fts_phrase(filters.content)
            )
        )
        rows = _run(
            select(*columns)
            .select_from(matches)
            .where(*conditions)
            .order_by(fts.c.rank)
            .limit(MAX_CONTENT_MATCHES),
            lambda result: result.all(),
        )
        total = len(rows)
        if total == MAX_CONTENT_MATCHES:
            total = _run(
                select(func.count()).select_from(matches).where(*conditions),
                lambda result: result.scalar_one(),
            )
    else:
        rows = _run(
            select(*columns).where(*conditions).order_by(Document.id.desc()),
            lambda result: result.all(),
        )
        total = len(rows)

    root = fetch_catalog_root()
    folders, names = [], []
    for row in rows:
        folder, name = os.path.split(row.path)
        folders.append(folder.removeprefix(root).lstrip("/") or "/")
        names.append(name)
    kinds = {row.mime_type: file_kind(row.mime_type) for row in rows}
    # Categories store each repeated text once, which halves what the browser receives.
    local_timezone = datetime.now().astimezone().tzinfo
    files = pd.DataFrame(
        {
            "id": pd.Series([row.id for row in rows], dtype="int64"),
            "Name": pd.Series(names, dtype="str"),
            "Type": pd.Series([kinds[row.mime_type] for row in rows], dtype="category"),
            "Modified": pd.to_datetime(
                pd.Series([row.mtime for row in rows], dtype="float64"),
                unit="s",
                utc=True,
            )
            .dt.tz_convert(local_timezone)
            .dt.tz_localize(None),
            "Size": pd.Series([row.file_size for row in rows], dtype="float64"),
            "Status": pd.Series(
                [document_status_label(row.status.name) for row in rows],
                dtype="category",
            ),
            "Folder": pd.Series(folders, dtype="category"),
        }
    )
    return files, total


@st.cache_data(ttl=60, show_spinner=False)
def fetch_catalog_root() -> str:
    """Return the deepest folder that holds every cataloged file, or ""."""
    # The common start of the first and last path in order is common to all paths.
    first, last = _run(
        select(func.min(Document.path), func.max(Document.path)),
        lambda result: result.one(),
    )
    return os.path.dirname(os.path.commonprefix([first, last])) if first else ""


@st.cache_data(ttl=60, show_spinner=False)
def fetch_mime_type_counts() -> dict[str, int]:
    """Return the number of files per MIME type. A missing type counts as ""."""
    mime_type = func.coalesce(Document.mime_type, "")
    return _run(
        select(mime_type, func.count()).group_by(mime_type),
        lambda result: dict(result.all()),
    )


@st.cache_data(ttl=300, show_spinner=False)
def fetch_smart_filter_counts() -> dict[str, int]:
    """Return the number of files that match each smart filter."""
    # One scan of AnalysisTask instead of one per filter: each count only
    # includes the rows its FILTER condition matches.
    counts = _run(
        select(
            *[
                func.count(AnalysisTask.document_id.distinct()).filter(
                    _smart_condition(name)
                )
                for name in SMART_FILTERS
            ]
        ),
        lambda result: result.one(),
    )
    return dict(zip(SMART_FILTERS, counts))


@st.cache_data(ttl=5, show_spinner=False)
def fetch_document(document_id: int) -> Document | None:
    """Fetch one document, or None if it is no longer in the catalog."""
    return _run(
        select(Document).where(Document.id == document_id),
        lambda result: result.scalar_one_or_none(),
    )


@st.cache_data(ttl=60, max_entries=100, show_spinner=False)
def fetch_paths(document_ids: tuple[int, ...]) -> dict[int, str]:
    """Return the path of each of a few documents."""
    return _run(
        select(Document.id, Document.path).where(Document.id.in_(document_ids)),
        lambda result: dict(result.all()),
    )


@st.cache_data(ttl=60, max_entries=100, show_spinner=False)
def fetch_search_match(query: str, document_id: int) -> dict | None:
    """Return the highlighted snippets of a content search in one document."""

    async def _fetch():
        async with db_engine.async_session_maker() as session:
            return await search_fts(session, query, limit=1, document_id=document_id)

    return next(iter(asyncio.run(_fetch())), None)


@st.cache_data(ttl=5)
def fetch_document_tasks(doc_id: int):
    """Fetch all tasks for a specific document."""

    async def _fetch():
        async with db_engine.async_session_maker() as session:
            stmt = select(AnalysisTask).where(AnalysisTask.document_id == doc_id)
            res = await session.execute(stmt)
            return res.scalars().all()

    return asyncio.run(_fetch())


@st.cache_data(ttl=5, show_spinner=False)
def fetch_document_status_counts() -> dict[DocumentStatus, int]:
    """Return the number of files in each status that occurs."""
    return _run(
        select(Document.status, func.count()).group_by(Document.status),
        lambda result: dict(result.all()),
    )


@st.cache_data(ttl=60, show_spinner=False)
def fetch_step_counts() -> pd.DataFrame:
    """Return one row per analysis step with the number of files in each task status."""
    rows = _run(
        select(AnalysisTask.task_name, AnalysisTask.status, func.count()).group_by(
            AnalysisTask.task_name, AnalysisTask.status
        ),
        lambda result: result.all(),
    )
    counts = pd.DataFrame(
        [(name, status.name, count) for name, status, count in rows],
        columns=["step", "status", "files"],
    )
    return (
        counts.pivot_table(
            index="step", columns="status", values="files", fill_value=0, aggfunc="sum"
        )
        .reindex(columns=[status.name for status in TaskStatus], fill_value=0)
        .astype("int64")
        .reset_index()
    )


def error_group(message: str | None) -> str:
    """Return the start of an error message, without the names and paths that follow."""
    first_line = (message or "").strip().split("\n")[0]
    if not first_line:
        return NO_ERROR_MESSAGE
    start = re.split(r"\s*\(|:?\s+['\"/<]", first_line)[0]
    # A single word says too little about the error
    return start if " " in start else first_line


@st.cache_data(ttl=60, show_spinner=False)
def fetch_failures() -> pd.DataFrame:
    """Return the failed steps, one row per step and kind of error, most files first."""
    rows = _run(
        select(AnalysisTask.task_name, AnalysisTask.error_message, func.count())
        .where(AnalysisTask.status == TaskStatus.FAILED)
        .group_by(AnalysisTask.task_name, AnalysisTask.error_message),
        lambda result: result.all(),
    )
    failures = pd.DataFrame(
        [(name, error_group(message), count) for name, message, count in rows],
        columns=["step", "error", "files"],
    )
    return (
        failures.groupby(["step", "error"], as_index=False)["files"]
        .sum()
        .sort_values("files", ascending=False, ignore_index=True)
    )

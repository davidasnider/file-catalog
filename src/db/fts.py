import json
import logging
import asyncio
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from src.db.models import DocumentStatus, TaskStatus
from src.core.analyzer_names import (
    TEXT_EXTRACTOR_NAME,
    AUDIO_TRANSCRIBER_NAME,
    DEEP_SUMMARIZER_NAME,
    VISION_ANALYZER_NAME,
    VIDEO_ANALYZER_NAME,
    EMAIL_PARSER_NAME,
    SPREADSHEET_ANALYZER_NAME,
    SUMMARIZER_NAME,
)
from src.core.text_utils import get_spreadsheet_text

logger = logging.getLogger(__name__)

FTS_HL_START = "\x01"
FTS_HL_END = "\x02"

# Global semaphore to serialize FTS writes and prevent "database is locked" errors.
# SQLite allows multiple concurrent readers but only one writer.
# Because FTS (Full Text Search) indexing is write-intensive and involves complex virtual tables,
# we use this semaphore to ensure only one document is being synced to FTS at a time across
# all concurrent analysis workers.
_fts_semaphore = None


def get_fts_semaphore():
    global _fts_semaphore
    if _fts_semaphore is None:
        _fts_semaphore = asyncio.Semaphore(1)
    return _fts_semaphore


async def sync_document_to_fts(session: AsyncSession, document_id: int):
    """
    Sync a completed document and its analysis tasks into the FTS5 virtual table
    for full-text search.
    """
    # Fetch the document to ensure it exists and get its path
    result = await session.execute(
        text("SELECT path, status FROM document WHERE id = :doc_id"),
        {"doc_id": document_id},
    )
    doc = result.fetchone()

    if not doc:
        logger.warning(f"Cannot sync document {document_id} to FTS: not found")
        return

    path, status = doc

    # If the document is missing from the filesystem, remove it from the search index
    if status == DocumentStatus.NOT_PRESENT:
        async with get_fts_semaphore():
            await session.execute(
                text("DELETE FROM document_fts WHERE rowid = :doc_id"),
                {"doc_id": document_id},
            )
            await session.commit()
        logger.info(f"Removed missing document {document_id} from FTS")
        return

    # We only want to index documents that have attempted processing
    if status in (DocumentStatus.PENDING, DocumentStatus.EXTRACTING):
        return

    # Fetch all COMPLETED tasks for this document to build the FTS content
    tasks_result = await session.execute(
        text(
            "SELECT task_name, result_data FROM analysistask WHERE document_id = :doc_id AND status = :status"
        ),
        {"doc_id": document_id, "status": TaskStatus.COMPLETED.value},
    )
    tasks = tasks_result.fetchall()

    content_parts = []
    summary_text = ""
    deep_summary_text = ""

    for task_name, result_data_str in tasks:
        if not result_data_str:
            continue

        try:
            data = json.loads(result_data_str)
        except json.JSONDecodeError:
            continue

        normalized_task_name = task_name.lower()

        # Extract textual content based on the task type
        if (
            task_name == TEXT_EXTRACTOR_NAME
            or normalized_task_name == TEXT_EXTRACTOR_NAME.lower()
            or normalized_task_name == "text_extractor"
        ):
            if text_content := data.get("text"):
                content_parts.append(text_content)

        elif (
            task_name == AUDIO_TRANSCRIBER_NAME
            or normalized_task_name == "audio_transcriber"
        ):
            if text_content := data.get("text"):
                content_parts.append(text_content)

        elif (
            task_name == VISION_ANALYZER_NAME
            or normalized_task_name == "vision_analyzer"
        ):
            if description := data.get("description"):
                content_parts.append(description)

        elif (
            task_name == VIDEO_ANALYZER_NAME or normalized_task_name == "video_analyzer"
        ):
            if description := data.get("visual_description"):
                content_parts.append(description)

        elif task_name == EMAIL_PARSER_NAME or normalized_task_name == "email_parser":
            for e in data.get("emails", []):
                email_parts = []
                if subject := e.get("subject"):
                    email_parts.append(f"Subject: {subject}")
                if body_text := e.get("body_text"):
                    email_parts.append(body_text)
                if email_parts:
                    content_parts.append("\n".join(email_parts))

        elif (
            task_name == SPREADSHEET_ANALYZER_NAME
            or normalized_task_name == "spreadsheet_analyzer"
        ):
            if text_content := get_spreadsheet_text(data):
                content_parts.append(text_content)

        elif task_name == SUMMARIZER_NAME or normalized_task_name == "summarizer":
            if summary := data.get("summary"):
                summary_text = summary

        elif (
            task_name == DEEP_SUMMARIZER_NAME
            or normalized_task_name == "deep_summarizer"
        ):
            if summary := data.get("extensive_summary") or data.get("summary"):
                deep_summary_text = summary

    # Combine all extracted content into a single searchable body
    full_content = "\n\n".join(content_parts)

    # Use the global semaphore to ensure only one FTS write happens at a time.
    # While the scanner manages this globally, keeping the lock here provides
    # "safety by default" for other callers (like scripts or web UI updates).
    async with get_fts_semaphore():
        # Execute the two statements (delete old, insert new) separately

        # 1. Delete existing entry if it exists
        await session.execute(
            text("DELETE FROM document_fts WHERE rowid = :doc_id"),
            {"doc_id": document_id},
        )

        # 2. Insert new entry
        await session.execute(
            text(
                "INSERT INTO document_fts(rowid, document_id, path, content, summary) "
                "VALUES(:doc_id, :doc_id, :path, :content, :summary)"
            ),
            {
                "doc_id": document_id,
                "path": path,
                "content": full_content,
                # Summarizer skips long texts and leaves them to DeepSummarizer
                "summary": summary_text or deep_summary_text,
            },
        )

        await session.commit()
    logger.info(f"Synced document {document_id} to FTS")


async def remove_documents_from_fts(session: AsyncSession, document_ids: list[int]):
    """
    Remove multiple documents from the search index in a single batch.
    """
    if not document_ids:
        return

    from sqlalchemy import bindparam

    async with get_fts_semaphore():
        await session.execute(
            text("DELETE FROM document_fts WHERE rowid IN :doc_ids").bindparams(
                bindparam("doc_ids", expanding=True)
            ),
            {"doc_ids": list(document_ids)},
        )
        await session.commit()

    logger.info(f"Removed {len(document_ids)} missing documents from FTS")


def fts_phrase(query: str) -> str:
    """
    Quote a search as one FTS5 phrase, so punctuation can't cause syntax errors.
    Internal double quotes are escaped by doubling them.
    """
    return f'"{query.replace(chr(34), chr(34) * 2)}"'


async def search_fts(
    session: AsyncSession,
    query: str,
    limit: int = 50,
    document_id: int | None = None,
):
    """
    Search the FTS5 table and return results with snippets.

    Pass document_id to get the snippets of one document only.
    """
    if not query or not query.strip():
        return []

    # Only add the rowid filter when a document ID is given, so FTS5 can use
    # the rowid as a constraint instead of ranking every match for the phrase.
    doc_filter = "AND rowid = :document_id" if document_id is not None else ""
    search_sql = f"""
        SELECT
            document_id,
            path,
            snippet(document_fts, 2, :hl_start, :hl_end, '...', 64) as content_snippet,
            snippet(document_fts, 3, :hl_start, :hl_end, '...', 64) as summary_snippet,
            rank
        FROM document_fts
        WHERE document_fts MATCH :query
            {doc_filter}
        ORDER BY rank
        LIMIT :limit
    """

    params = {
        "query": fts_phrase(query),
        "limit": limit,
        "hl_start": FTS_HL_START,
        "hl_end": FTS_HL_END,
    }
    if document_id is not None:
        params["document_id"] = document_id

    try:
        result = await session.execute(text(search_sql), params)
        return [dict(row._mapping) for row in result.fetchall()]
    except Exception as e:
        logger.error(f"FTS search failed for query '{query}': {e}")
        return []

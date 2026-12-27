"""Tests for src/scripts/invalidate_failed_tasks.py."""

from unittest import mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

import src.scripts.invalidate_failed_tasks as invalidate_module
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.scripts.invalidate_failed_tasks import invalidate_tasks


@pytest.fixture
def patched_maker(test_engine):
    """Patch session maker and init_db to use the in-memory test engine."""
    maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)

    async def noop_init_db():
        return None

    with (
        mock.patch.object(invalidate_module, "async_session_maker", maker),
        mock.patch.object(invalidate_module, "init_db", noop_init_db),
    ):
        yield maker


async def _add_doc(maker, path, status=DocumentStatus.FAILED) -> Document:
    async with maker() as session:
        doc = Document(path=path, mime_type="text/plain", status=status)
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
    return doc


async def _add_task(
    maker, document_id, task_name="TextExtractor", status=TaskStatus.FAILED, error=None
) -> AnalysisTask:
    async with maker() as session:
        task = AnalysisTask(
            document_id=document_id,
            task_name=task_name,
            status=status,
            error_message=error,
        )
        session.add(task)
        await session.commit()
        await session.refresh(task)
    return task


async def _fetch_task(maker, task_id) -> AnalysisTask:
    async with maker() as session:
        return await session.get(AnalysisTask, task_id)


async def _fetch_doc(maker, doc_id) -> Document:
    async with maker() as session:
        return await session.get(Document, doc_id)


@pytest.mark.asyncio
async def test_failed_task_and_document_reset_to_pending(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.FAILED)
    task = await _add_task(patched_maker, doc.id, error="boom")

    await invalidate_tasks()

    updated_task = await _fetch_task(patched_maker, task.id)
    assert updated_task.status == TaskStatus.PENDING
    assert "Invalidated for rerun" in updated_task.error_message
    assert "FAILED" in updated_task.error_message

    updated_doc = await _fetch_doc(patched_maker, doc.id)
    assert updated_doc.status == DocumentStatus.PENDING


@pytest.mark.asyncio
async def test_dry_run_leaves_records_unchanged(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.FAILED)
    task = await _add_task(patched_maker, doc.id, error="boom")

    await invalidate_tasks(dry_run=True)

    updated_task = await _fetch_task(patched_maker, task.id)
    assert updated_task.status == TaskStatus.FAILED
    assert updated_task.error_message == "boom"

    updated_doc = await _fetch_doc(patched_maker, doc.id)
    assert updated_doc.status == DocumentStatus.FAILED


@pytest.mark.asyncio
async def test_task_filter_only_resets_matching_tasks(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.FAILED)
    matching = await _add_task(patched_maker, doc.id, task_name="Summarizer")
    other = await _add_task(patched_maker, doc.id, task_name="OCR", error="nope")

    await invalidate_tasks(task_filter="Summarizer")

    assert (await _fetch_task(patched_maker, matching.id)).status == TaskStatus.PENDING
    assert (await _fetch_task(patched_maker, other.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_error_filter_matches_substring(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.FAILED)
    matching = await _add_task(patched_maker, doc.id, error="timeout reading PDF")
    other = await _add_task(patched_maker, doc.id, error="disk full")

    await invalidate_tasks(error_filter="timeout")

    assert (await _fetch_task(patched_maker, matching.id)).status == TaskStatus.PENDING
    assert (await _fetch_task(patched_maker, other.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_mime_filter_matches_document_mime(patched_maker):
    email_doc = await _add_doc(patched_maker, "/data/a.eml")
    async with patched_maker() as session:
        doc = await session.get(Document, email_doc.id)
        doc.mime_type = "message/rfc822"
        await session.commit()
    plain_doc = await _add_doc(patched_maker, "/data/b.txt")

    email_task = await _add_task(patched_maker, email_doc.id)
    plain_task = await _add_task(patched_maker, plain_doc.id)

    await invalidate_tasks(mime_filter="message/")

    assert (
        await _fetch_task(patched_maker, email_task.id)
    ).status == TaskStatus.PENDING
    assert (await _fetch_task(patched_maker, plain_task.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_status_filter_completed_targets_only_completed_tasks(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.COMPLETED)
    completed = await _add_task(patched_maker, doc.id, status=TaskStatus.COMPLETED)
    failed = await _add_task(patched_maker, doc.id, status=TaskStatus.FAILED)

    await invalidate_tasks(status_filter="COMPLETED")

    assert (await _fetch_task(patched_maker, completed.id)).status == TaskStatus.PENDING
    assert (await _fetch_task(patched_maker, failed.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_document_reset_only_when_failed_or_completed(patched_maker):
    done = await _add_doc(patched_maker, "/data/done.txt", DocumentStatus.COMPLETED)
    # ANALYZING represents an in-flight document (no PROCESSING state exists).
    busy = await _add_doc(patched_maker, "/data/busy.txt", DocumentStatus.ANALYZING)
    await _add_task(patched_maker, done.id, status=TaskStatus.COMPLETED)
    await _add_task(patched_maker, busy.id, status=TaskStatus.COMPLETED)

    await invalidate_tasks(status_filter="COMPLETED")

    assert (await _fetch_doc(patched_maker, done.id)).status == DocumentStatus.PENDING
    assert (await _fetch_doc(patched_maker, busy.id)).status == DocumentStatus.ANALYZING


@pytest.mark.asyncio
async def test_no_matches_is_a_safe_noop(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.PENDING)
    task = await _add_task(patched_maker, doc.id, status=TaskStatus.COMPLETED)

    await invalidate_tasks(task_filter="Summarizer")

    assert (await _fetch_task(patched_maker, task.id)).status == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_error_filter_escapes_like_wildcards(patched_maker):
    doc = await _add_doc(patched_maker, "/data/a.txt", DocumentStatus.FAILED)
    literal = await _add_task(patched_maker, doc.id, error="100% done")
    wildcard = await _add_task(patched_maker, doc.id, error="10X done")

    # The "%" in the filter must be treated as a literal character, not a
    # SQL LIKE wildcard (autoescape=True).
    await invalidate_tasks(error_filter="%")

    assert (await _fetch_task(patched_maker, literal.id)).status == TaskStatus.PENDING
    assert (await _fetch_task(patched_maker, wildcard.id)).status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_unrated_images_resets_only_unusable_ratings_and_their_summaries(
    patched_maker,
):
    results = {
        "parse_error": ('{"is_sfw": false, "parse_error": true}', True),
        "no_description": ('{"is_sfw": false, "adult_content_score": 4.0}', True),
        "nsfw": ('{"is_sfw": false, "adult_content_score": 5.0}', False),
        "safe": ('{"is_sfw": true, "adult_content_score": 0}', False),
        "skipped": ('{"skipped": true}', False),
        "invalid_json": ("{oops", False),
        "no_result": (None, False),
    }
    rows = []
    async with patched_maker() as session:
        for name, (result_data, selected) in results.items():
            doc = Document(
                path=name, mime_type="image/png", status=DocumentStatus.COMPLETED
            )
            session.add(doc)
            await session.flush()
            # The TextExtractor copy checks that other tasks are never selected.
            tasks = [
                AnalysisTask(
                    document_id=doc.id,
                    task_name=task_name,
                    status=TaskStatus.COMPLETED,
                    result_data=result_data,
                )
                for task_name in ("VisionAnalyzer", "Summarizer", "TextExtractor")
            ]
            session.add_all(tasks)
            rows.append((name, doc, tasks, selected))
        await session.commit()

    async def pending():
        names = set()
        for name, doc, tasks, _ in rows:
            if (await _fetch_doc(patched_maker, doc.id)).status == "PENDING":
                names.add((name, "document"))
            for task in tasks:
                if (await _fetch_task(patched_maker, task.id)).status == "PENDING":
                    names.add((name, task.task_name))
        return names

    await invalidate_tasks(unrated_images=True, dry_run=True)
    assert await pending() == set()

    await invalidate_tasks(unrated_images=True)
    assert await pending() == {
        (name, kind)
        for name, _, _, selected in rows
        if selected
        for kind in ("document", "VisionAnalyzer", "Summarizer")
    }


@pytest.mark.parametrize(
    "extra", [["--task", "OCR"], ["--error", "x"], ["--status", "FAILED"]]
)
def test_unrated_images_rejects_other_task_filters(monkeypatch, extra):
    monkeypatch.setattr("sys.argv", ["prog", "--unrated-images", *extra])
    with pytest.raises(SystemExit):
        invalidate_module.main()


@pytest.mark.asyncio
async def test_dry_run_does_not_initialize_the_database(patched_maker):
    with mock.patch.object(invalidate_module, "init_db") as init_db:
        await invalidate_tasks(dry_run=True)
    init_db.assert_not_called()

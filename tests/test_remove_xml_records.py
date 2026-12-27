import pytest
from unittest import mock
from sqlmodel import text, select

import src.scripts.remove_xml_records as remove_xml_module
from src.db.models import Document, AnalysisTask, TaskStatus


async def _noop_init_db():
    """Replacement for init_db() so cleanup() does not touch the real DB."""


@pytest.fixture
async def xml_cleanup_env(test_engine):
    """Create FTS table, patch init_db/async_session_maker, seed helper."""
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import sessionmaker

    # Ensure the FTS virtual table exists on the shared in-memory engine.
    setup_session_maker = sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with setup_session_maker() as session:
        await session.execute(
            text(
                "CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5("
                "document_id UNINDEXED, path, content, summary);"
            )
        )
        await session.commit()

    maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    with (
        mock.patch.object(remove_xml_module, "init_db", _noop_init_db),
        mock.patch.object(remove_xml_module, "async_session_maker", maker),
    ):
        yield maker


async def _add_document(maker, path, mime_type=None):
    async with maker() as session:
        doc = Document(path=path, mime_type=mime_type)
        session.add(doc)
        await session.commit()
        return doc.id


async def _add_task(maker, document_id):
    async with maker() as session:
        task = AnalysisTask(
            document_id=document_id,
            task_name="TextExtractor",
            status=TaskStatus.COMPLETED,
        )
        session.add(task)
        await session.commit()


async def _add_fts_row(maker, document_id, path):
    async with maker() as session:
        await session.execute(
            text(
                "INSERT INTO document_fts(rowid, document_id, path, content, summary) "
                "VALUES(:doc_id, :doc_id, :path, 'content', '')"
            ),
            {"doc_id": document_id, "path": path},
        )
        await session.commit()


async def _counts(maker):
    async with maker() as session:
        docs = (await session.execute(select(Document))).scalars().all()
        tasks = (await session.execute(select(AnalysisTask))).scalars().all()
        fts_rows = (
            await session.execute(text("SELECT rowid FROM document_fts"))
        ).fetchall()
        return len(docs), len(tasks), len(fts_rows)


@pytest.mark.asyncio
async def test_removes_xml_documents_tasks_and_fts(xml_cleanup_env):
    """XML docs (by extension, case-insensitive) plus tasks and FTS rows are removed."""
    maker = xml_cleanup_env

    xml_id = await _add_document(maker, "/data/REPORT.XML", mime_type="text/plain")
    await _add_task(maker, xml_id)
    await _add_fts_row(maker, xml_id, "/data/REPORT.XML")

    pdf_id = await _add_document(maker, "/data/report.pdf", mime_type="application/pdf")
    await _add_task(maker, pdf_id)

    await remove_xml_module.cleanup()

    doc_count, task_count, fts_count = await _counts(maker)
    assert doc_count == 1
    assert task_count == 1
    assert fts_count == 0

    async with maker() as session:
        remaining = (await session.execute(select(Document))).scalars().all()
        assert [d.path for d in remaining] == ["/data/report.pdf"]


@pytest.mark.asyncio
async def test_removes_documents_matched_by_mime_type_only(xml_cleanup_env):
    """Documents whose path is not .xml but MIME type is XML-related are removed."""
    maker = xml_cleanup_env

    xhtml_id = await _add_document(
        maker, "/data/page.xhtml", mime_type="application/xhtml+xml"
    )
    await _add_task(maker, xhtml_id)

    keep_id = await _add_document(maker, "/data/notes.txt", mime_type="text/plain")
    await _add_task(maker, keep_id)

    await remove_xml_module.cleanup()

    async with maker() as session:
        remaining = (await session.execute(select(Document))).scalars().all()
        assert [d.path for d in remaining] == ["/data/notes.txt"]


@pytest.mark.asyncio
async def test_no_xml_documents_is_a_safe_noop(xml_cleanup_env, caplog):
    """With no XML documents present, cleanup logs and changes nothing."""
    maker = xml_cleanup_env

    keep_id = await _add_document(maker, "/data/keep.pdf", mime_type="application/pdf")
    await _add_task(maker, keep_id)

    with caplog.at_level("INFO"):
        await remove_xml_module.cleanup()

    assert "No XML documents found" in caplog.text
    doc_count, task_count, _ = await _counts(maker)
    assert (doc_count, task_count) == (1, 1)


@pytest.mark.asyncio
async def test_deletes_across_multiple_batches(xml_cleanup_env):
    """More XML documents than the batch size are all removed in batches."""
    maker = xml_cleanup_env

    # Batch size inside cleanup() is 500; create enough docs to span two batches.
    for i in range(501):
        await _add_document(maker, f"/data/batch/file_{i:04d}.xml")
    for i in range(3):
        await _add_document(maker, f"/data/batch/keep_{i}.pdf")

    await remove_xml_module.cleanup()

    async with maker() as session:
        remaining = (await session.execute(select(Document))).scalars().all()
    assert len(remaining) == 3
    assert all(d.path.endswith(".pdf") for d in remaining)

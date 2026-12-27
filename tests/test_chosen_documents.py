"""Tests for resetting and rescanning chosen documents only."""

import asyncio
import sys
from unittest import mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

import src.scanner as scanner
import src.scripts.invalidate_failed_tasks as invalidate_module
from src.core.analyzer_names import TEXT_DEPENDENT_NAMES, TEXT_EXTRACTOR_NAME
from src.core.document_ids import read_document_ids
from src.core.file_type import correct_mime_type
from src.core.plugin_registry import get_ordered_analyzers, load_plugins
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus

ALL_TASKS = (TEXT_EXTRACTOR_NAME, "MetadataExtractor", *TEXT_DEPENDENT_NAMES)


@pytest.fixture
def maker(test_engine):
    maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    with (
        mock.patch.object(invalidate_module, "async_session_maker", maker),
        mock.patch.object(invalidate_module, "init_db", mock.AsyncMock()),
    ):
        yield maker


async def _add_failed(maker, path, mime_type="text/plain") -> int:
    """Add a document whose text failed and whose other tasks completed."""
    async with maker() as session:
        doc = Document(
            path=str(path), mime_type=mime_type, status=DocumentStatus.FAILED
        )
        session.add(doc)
        await session.flush()
        for name in ALL_TASKS:
            failed = name == TEXT_EXTRACTOR_NAME
            status = TaskStatus.FAILED if failed else TaskStatus.COMPLETED
            session.add(AnalysisTask(document_id=doc.id, task_name=name, status=status))
        await session.commit()
        return doc.id


async def _state(maker, doc_id) -> tuple[Document, set[str]]:
    """Return the document and the names of its pending tasks."""
    async with maker() as session:
        tasks = await session.execute(
            AnalysisTask.__table__.select().where(AnalysisTask.document_id == doc_id)
        )
        pending = {t.task_name for t in tasks if t.status == TaskStatus.PENDING}
        return await session.get(Document, doc_id), pending


@pytest.mark.asyncio
async def test_reset_changes_only_listed_documents(maker):
    chosen = await _add_failed(maker, "/data/a.msg", "application/x-ole-storage")
    other = await _add_failed(maker, "/data/b.msg", "application/x-ole-storage")
    options = {"document_ids": [chosen, 999], "with_dependents": True}

    await invalidate_module.invalidate_tasks(**options, dry_run=True)
    assert (await _state(maker, chosen))[1] == set()

    await invalidate_module.invalidate_tasks(**options)
    doc, pending = await _state(maker, chosen)
    assert doc.status == DocumentStatus.PENDING
    assert doc.mime_type == "application/vnd.ms-outlook"
    assert pending == {TEXT_EXTRACTOR_NAME, *TEXT_DEPENDENT_NAMES}

    doc, pending = await _state(maker, other)
    assert (doc.status, pending) == (DocumentStatus.FAILED, set())
    assert doc.mime_type == "application/x-ole-storage"


@pytest.mark.asyncio
async def test_scanner_queues_only_listed_documents(maker, tmp_path):
    ids = []
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("text")
        ids.append(await _add_failed(maker, tmp_path / name))
    async with maker() as session:
        (await session.get(Document, ids[1])).status = DocumentStatus.COMPLETED
        await session.commit()

    queue = asyncio.Queue()
    await scanner._load_and_queue_existing_docs(
        maker, [], set(), {}, {}, queue, document_ids=ids[:2]
    )
    assert (queue.qsize(), queue.get_nowait()) == (1, ids[0])


def test_text_dependents_match_the_plugins():
    load_plugins("src/plugins")
    found = {TEXT_EXTRACTOR_NAME}
    for name, plugin in get_ordered_analyzers():
        if found & set(plugin._depends_on):
            found.add(name)
    assert found - {TEXT_EXTRACTOR_NAME} == set(TEXT_DEPENDENT_NAMES)


def test_read_document_ids(tmp_path):
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text("3\n\n1\n3\n")
    assert read_document_ids(str(ids_file)) == [3, 1]
    for bad in ("", "\n", "1\nabc\n"):
        ids_file.write_text(bad)
        with pytest.raises(ValueError):
            read_document_ids(str(ids_file))


def test_scanner_refuses_ids_file_with_clean(tmp_path, monkeypatch):
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text("1")
    monkeypatch.setattr(
        sys, "argv", ["scanner.py", "--ids-file", str(ids_file), "--clean"]
    )
    with mock.patch.object(scanner, "run_scanner") as run, pytest.raises(SystemExit):
        scanner.main()
    run.assert_not_called()


def test_correct_mime_type(tmp_path):
    note = tmp_path / "note.TXT"
    note.write_text("plain words")
    assert correct_mime_type(str(note), "application/x-appleworks3") == "text/plain"
    note.write_bytes(b"\x05\0binary")
    wrong = "application/x-appleworks3"
    assert correct_mime_type(str(note), wrong) == wrong
    assert correct_mime_type("/a.msg", "application/pdf") == "application/pdf"

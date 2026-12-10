"""Tests for the database matching cascade in src/scripts/inspect_file.py."""

import json
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker

import src.scripts.inspect_file as inspect_file_module
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.scripts.inspect_file import get_file_info, get_matching_files


@pytest.fixture
def patched_maker(test_engine):
    """Patch the module's session maker to use the in-memory test engine."""
    maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    with mock.patch.object(inspect_file_module, "async_session_maker", maker):
        yield maker


async def _add_document(maker, path) -> Document:
    async with maker() as session:
        doc = Document(path=path, status=DocumentStatus.COMPLETED)
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
    return doc


@pytest.mark.asyncio
async def test_exact_path_match_returns_analysis_results(patched_maker):
    doc = await _add_document(patched_maker, "/data/docs/notes/report.pdf")
    async with patched_maker() as session:
        session.add(
            AnalysisTask(
                document_id=doc.id,
                task_name="TextExtractor",
                status=TaskStatus.COMPLETED,
                result_data=json.dumps({"text": "hello world"}),
            )
        )
        await session.commit()

    matches = await get_matching_files("/data/docs/notes/report.pdf")

    assert len(matches) == 1
    info = matches[0]
    assert info["document"]["id"] == doc.id
    assert info["document"]["path"] == "/data/docs/notes/report.pdf"
    assert info["analysis_results"]["TextExtractor"]["data"] == {"text": "hello world"}
    assert info["analysis_results"]["TextExtractor"]["status"] == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_exact_match_takes_precedence_over_suffix(patched_maker):
    query = "/data/report.pdf"
    # get_matching_files resolves the queried path before comparing, so store
    # the exact document at the resolved absolute path.
    exact = await _add_document(patched_maker, str(Path(query).resolve()))
    # A looser candidate that only matches the suffix step (and basename).
    await _add_document(patched_maker, f"/other{query}")

    matches = await get_matching_files(query)

    # If the exact-match step were broken, the suffix step would return both.
    assert [m["document"]["id"] for m in matches] == [exact.id]


@pytest.mark.asyncio
async def test_suffix_match_takes_precedence_over_basename(patched_maker):
    frag = await _add_document(patched_maker, "/data/docs/notes/report.pdf")
    # A candidate that only matches the basename fallback step.
    await _add_document(patched_maker, "/other/archive/report.pdf")

    matches = await get_matching_files("docs/notes/report.pdf")

    # If the suffix step were broken, the basename fallback would return both.
    assert [m["document"]["id"] for m in matches] == [frag.id]


@pytest.mark.asyncio
async def test_suffix_fragment_match(patched_maker):
    doc = await _add_document(patched_maker, "/data/docs/notes/report.pdf")

    matches = await get_matching_files("docs/notes/report.pdf")

    assert len(matches) == 1
    assert matches[0]["document"]["id"] == doc.id


@pytest.mark.asyncio
async def test_basename_match_fallback(patched_maker):
    await _add_document(patched_maker, "/data/docs/notes/report.pdf")
    # A sibling document with the same basename must be returned too.
    await _add_document(patched_maker, "/data/archive/report.pdf")

    # The query's directory fragment does not appear in the stored path, so the
    # suffix step fails and only the basename fallback ("report.pdf") can match.
    matches = await get_matching_files("wrongdir/report.pdf")

    assert {m["document"]["path"] for m in matches} == {
        "/data/docs/notes/report.pdf",
        "/data/archive/report.pdf",
    }


@pytest.mark.asyncio
async def test_no_match_returns_empty_list_and_none_info(patched_maker):
    await _add_document(patched_maker, "/data/docs/notes/report.pdf")

    assert await get_matching_files("does_not_exist.xyz") == []
    # Backward-compatible wrapper returns None when nothing matches.
    assert await get_file_info("does_not_exist.xyz") is None


@pytest.mark.asyncio
async def test_multiple_matches_each_get_their_own_tasks(patched_maker):
    """Batched task fetching must map tasks back to the right document."""
    doc_a = await _add_document(patched_maker, "/data/docs/report.pdf")
    doc_b = await _add_document(patched_maker, "/data/archive/report.pdf")
    async with patched_maker() as session:
        session.add(
            AnalysisTask(
                document_id=doc_a.id,
                task_name="TextExtractor",
                status=TaskStatus.COMPLETED,
                result_data=json.dumps({"text": "doc a text"}),
            )
        )
        session.add(
            AnalysisTask(
                document_id=doc_b.id,
                task_name="Summarizer",
                status=TaskStatus.COMPLETED,
                result_data=json.dumps({"summary": "doc b summary"}),
            )
        )
        await session.commit()

    matches = await get_matching_files("report.pdf")

    assert len(matches) == 2
    by_id = {m["document"]["id"]: m for m in matches}
    assert list(by_id[doc_a.id]["analysis_results"]) == ["TextExtractor"]
    assert by_id[doc_a.id]["analysis_results"]["TextExtractor"]["data"] == {
        "text": "doc a text"
    }
    assert list(by_id[doc_b.id]["analysis_results"]) == ["Summarizer"]
    assert by_id[doc_b.id]["analysis_results"]["Summarizer"]["data"] == {
        "summary": "doc b summary"
    }


@pytest.mark.asyncio
async def test_malformed_task_json_yields_empty_data(patched_maker):
    doc = await _add_document(patched_maker, "/data/docs/broken.pdf")
    async with patched_maker() as session:
        session.add(
            AnalysisTask(
                document_id=doc.id,
                task_name="Summarizer",
                status=TaskStatus.FAILED,
                result_data="{this is not json",
                error_message="boom",
            )
        )
        await session.commit()

    matches = await get_matching_files("/data/docs/broken.pdf")

    assert len(matches) == 1
    result = matches[0]["analysis_results"]["Summarizer"]
    assert result["data"] == {}
    assert result["error"] == "boom"

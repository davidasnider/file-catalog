import pytest
import json
from sqlmodel import text
from src.db.models import Document, AnalysisTask, DocumentStatus, TaskStatus
from src.db.fts import sync_document_to_fts, search_fts, FTS_HL_START, FTS_HL_END
from src.core.analyzer_names import (
    TEXT_EXTRACTOR_NAME,
    EMAIL_PARSER_NAME,
    SPREADSHEET_ANALYZER_NAME,
)


@pytest.fixture
async def fts_setup(db_session):
    """Ensure FTS virtual table exists for tests."""
    await db_session.execute(
        text(
            "CREATE VIRTUAL TABLE IF NOT EXISTS document_fts USING fts5("
            "document_id UNINDEXED, "
            "path, "
            "content, "
            "summary"
            ");"
        )
    )
    yield db_session


@pytest.mark.asyncio
async def test_sync_document_to_fts(fts_setup):
    """Test that a completed document syncs its various plugin texts to FTS."""
    session = fts_setup

    # 1. Create a Document
    doc = Document(path="/test/fts/document.pdf", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    # 2. Add multiple completed tasks with different textual outputs
    tasks = [
        AnalysisTask(
            document_id=doc.id,
            task_name=TEXT_EXTRACTOR_NAME,
            status=TaskStatus.COMPLETED,
            result_data=json.dumps(
                {"text": "The quick brown fox jumps over the lazy dog."}
            ),
        ),
        AnalysisTask(
            document_id=doc.id,
            task_name="VisionAnalyzer",
            status=TaskStatus.COMPLETED,
            result_data=json.dumps({"description": "A photo of a brown fox."}),
        ),
        AnalysisTask(
            document_id=doc.id,
            task_name="Summarizer",
            status=TaskStatus.COMPLETED,
            result_data=json.dumps(
                {
                    "summary": "This document is primarily about a quick fox and a lazy dog."
                }
            ),
        ),
    ]
    session.add_all(tasks)
    await session.commit()

    # 3. Trigger FTS sync
    await sync_document_to_fts(session, doc.id)

    # 4. Verify FTS entry exists and contains aggregated data
    result = await session.execute(
        text("SELECT content, summary FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    row = result.fetchone()

    assert row is not None
    content, summary = row

    # Content should have both text and vision outputs
    assert "quick brown fox" in content
    assert "photo of a brown fox" in content

    # Summary should be extracted to the summary column
    assert "primarily about a quick fox" in summary


@pytest.mark.asyncio
@pytest.mark.parametrize("deep_first", [True, False])
@pytest.mark.parametrize(
    "standard_name, deep_name",
    [("Summarizer", "DeepSummarizer"), ("summarizer", "deep_summarizer")],
)
@pytest.mark.parametrize(
    "standard_result, expected",
    [
        ({"summary": "", "skipped": True, "reason": "text_too_large"}, "Deep words."),
        ({"summary": "Short words."}, "Short words."),
    ],
)
async def test_sync_uses_deep_summary_when_summarizer_has_none(
    fts_setup, standard_result, expected, standard_name, deep_name, deep_first
):
    """Long documents are summarized only by DeepSummarizer."""
    session = fts_setup

    doc = Document(path="/test/fts/long.pdf", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()

    results = [
        (standard_name, standard_result),
        (deep_name, {"extensive_summary": "Deep words.", "summary": "Deep words."}),
    ]
    if deep_first:
        results.reverse()
    for task_name, result_data in results:
        session.add(
            AnalysisTask(
                document_id=doc.id,
                task_name=task_name,
                status=TaskStatus.COMPLETED,
                result_data=json.dumps(result_data),
            )
        )
        # Commit one at a time so the rows are stored in this order
        await session.commit()

    await sync_document_to_fts(session, doc.id)

    row = await session.execute(
        text("SELECT summary FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    assert row.scalar_one() == expected


@pytest.mark.asyncio
async def test_sync_email_document_to_fts(fts_setup):
    """Test that a completed email document syncs correctly to FTS."""
    session = fts_setup

    doc = Document(path="/test/fts/email.eml", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    task = AnalysisTask(
        document_id=doc.id,
        task_name=EMAIL_PARSER_NAME,
        status=TaskStatus.COMPLETED,
        result_data=json.dumps(
            {
                "emails": [
                    {
                        "from": "alice@example.com",
                        "to": "bob@example.com",
                        "subject": "Greetings",
                        "body_text": "Hello Bob, hope you are doing well.",
                    },
                    {
                        "from": "bob@example.com",
                        "to": "alice@example.com",
                        "subject": "Re: Greetings",
                        "body_text": "Thanks Alice! I am doing great.",
                    },
                ],
                "total_emails": 2,
                "source": "email_parser",
            }
        ),
    )
    session.add(task)
    await session.commit()

    # Trigger FTS sync
    await sync_document_to_fts(session, doc.id)

    # Verify FTS entry exists and contains aggregated data
    result = await session.execute(
        text("SELECT content FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    row = result.fetchone()

    assert row is not None
    content = row[0]

    assert "Subject: Greetings" in content
    assert "Hello Bob, hope you are doing well." in content
    assert "Subject: Re: Greetings" in content
    assert "Thanks Alice! I am doing great." in content


@pytest.mark.asyncio
async def test_sync_spreadsheet_document_to_fts(fts_setup):
    """Spreadsheet sheet names, columns and sample rows are searchable."""
    session = fts_setup

    doc = Document(path="/test/fts/budget.xlsx", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    task = AnalysisTask(
        document_id=doc.id,
        task_name=SPREADSHEET_ANALYZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data=json.dumps(
            {
                "sheets": [
                    {
                        "sheet_name": "Budget",
                        "total_rows": 1,
                        "column_names": ["Item"],
                        "sample_data": [{"Item": "Rent"}],
                    }
                ],
            }
        ),
    )
    session.add(task)
    await session.commit()

    await sync_document_to_fts(session, doc.id)

    for term in ("Rent", "Budget"):
        results = await search_fts(session, term)
        assert [r["document_id"] for r in results] == [doc.id]


@pytest.mark.asyncio
async def test_sync_spreadsheet_result_missing_keys(fts_setup):
    """Old spreadsheet results with missing keys still index without raising."""
    session = fts_setup

    doc = Document(path="/test/fts/legacy.xlsx", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    task = AnalysisTask(
        document_id=doc.id,
        task_name=SPREADSHEET_ANALYZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data=json.dumps(
            {"sheets": [{"sheet_name": "Legacy"}], "source": "spreadsheet_analyzer"}
        ),
    )
    session.add(task)
    await session.commit()

    # A sheet without column_names/total_rows/sample_data must not raise.
    await sync_document_to_fts(session, doc.id)

    results = await search_fts(session, "Legacy")
    assert [r["document_id"] for r in results] == [doc.id]

    # A result without "sheets" at all also syncs without raising.
    task.result_data = json.dumps({})
    await session.commit()
    await sync_document_to_fts(session, doc.id)


@pytest.mark.asyncio
async def test_search_fts(fts_setup):
    """Test phrase searching and snippet generation."""
    session = fts_setup

    doc = Document(path="/searchable/terms.txt", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    task = AnalysisTask(
        document_id=doc.id,
        task_name=TEXT_EXTRACTOR_NAME,
        status=TaskStatus.COMPLETED,
        result_data=json.dumps(
            {
                "text": "Hello world! This is a highly specific unique_searchable_term to find."
            }
        ),
    )
    session.add(task)
    await session.commit()

    await sync_document_to_fts(session, doc.id)

    # Search for the term
    results = await search_fts(session, "unique_searchable_term")

    assert len(results) == 1
    match = results[0]

    assert match["document_id"] == doc.id
    # Ensure highlight snippet is working
    assert (
        f"{FTS_HL_START}unique_searchable_term{FTS_HL_END}" in match["content_snippet"]
    )

    # Regression check: ensure old HTML markers are NOT present
    assert "<b>" not in match["content_snippet"]
    assert "</b>" not in match["content_snippet"]


@pytest.mark.asyncio
async def test_search_fts_sanitization(fts_setup):
    """Test that punctuation and quotes don't break the SQLite parser."""
    session = fts_setup

    # Send a query with lots of unsafe punctuation and quotes
    # The new sanitization wraps in double quotes and escapes internal double quotes
    results = await search_fts(session, 'some "unsafe" query: with - punctuation!')

    # Should safely return empty rather than throwing a SQL syntax error
    assert isinstance(results, list)


@pytest.mark.asyncio
async def test_sync_pending_document_skipped(fts_setup):
    """Ensure we don't sync documents that haven't processed yet."""
    session = fts_setup

    doc = Document(path="/pending/file.txt", status=DocumentStatus.PENDING)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    await sync_document_to_fts(session, doc.id)

    result = await session.execute(
        text("SELECT * FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    assert result.fetchone() is None


@pytest.mark.asyncio
async def test_sync_not_present_document_removes_from_fts(fts_setup):
    """Ensure documents marked as NOT_PRESENT are removed from the FTS index."""
    session = fts_setup

    # 1. Create a document and sync it to FTS
    doc = Document(path="/test/missing.txt", status=DocumentStatus.COMPLETED)
    session.add(doc)
    await session.commit()
    await session.refresh(doc)

    task = AnalysisTask(
        document_id=doc.id,
        task_name=TEXT_EXTRACTOR_NAME,
        status=TaskStatus.COMPLETED,
        result_data=json.dumps({"text": "Initial content to be indexed."}),
    )
    session.add(task)
    await session.commit()

    await sync_document_to_fts(session, doc.id)

    # Verify it is in FTS
    result = await session.execute(
        text("SELECT * FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    assert result.fetchone() is not None

    # 2. Mark as NOT_PRESENT and sync again
    doc.status = DocumentStatus.NOT_PRESENT
    await session.commit()

    await sync_document_to_fts(session, doc.id)

    # 3. Verify it is removed from FTS
    result = await session.execute(
        text("SELECT * FROM document_fts WHERE document_id = :doc_id"),
        {"doc_id": doc.id},
    )
    assert result.fetchone() is None


@pytest.mark.asyncio
async def test_remove_documents_from_fts_batch(fts_setup):
    """Test that remove_documents_from_fts correctly removes multiple documents in a batch."""
    from src.db.fts import remove_documents_from_fts

    session = fts_setup

    # 1. Create two documents and sync them to FTS
    doc_ids = []
    for i in range(2):
        doc = Document(path=f"/test/batch_{i}.txt", status=DocumentStatus.COMPLETED)
        session.add(doc)
        await session.commit()
        await session.refresh(doc)
        doc_ids.append(doc.id)

        task = AnalysisTask(
            document_id=doc.id,
            task_name=TEXT_EXTRACTOR_NAME,
            status=TaskStatus.COMPLETED,
            result_data=json.dumps({"text": f"Content for doc {i}"}),
        )
        session.add(task)
        await session.commit()
        await sync_document_to_fts(session, doc.id)

    # Verify they are in FTS
    for doc_id in doc_ids:
        result = await session.execute(
            text("SELECT * FROM document_fts WHERE document_id = :doc_id"),
            {"doc_id": doc_id},
        )
        assert result.fetchone() is not None

    # 2. Call batch removal
    await remove_documents_from_fts(session, doc_ids)

    # 3. Verify both are removed
    for doc_id in doc_ids:
        result = await session.execute(
            text("SELECT * FROM document_fts WHERE document_id = :doc_id"),
            {"doc_id": doc_id},
        )
        assert result.fetchone() is None

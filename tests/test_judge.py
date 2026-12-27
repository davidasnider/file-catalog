import io
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from rich.console import Console

from src.core.analyzer_names import SUMMARIZER_NAME
from src.core.config import config
from src.core.judge import TaskJudge


@pytest.fixture
def mock_provider():
    provider = AsyncMock()
    provider.get_max_output_tokens.return_value = 1000
    provider.get_context_window.return_value = 4096
    provider.get_safe_output_tokens.return_value = 1000
    return provider


@pytest.fixture
def judge(mock_provider):
    return TaskJudge(provider=mock_provider)


@pytest.mark.asyncio
async def test_judge_disabled(judge):
    with patch.object(config, "judge_enabled", False):
        status = await judge.judge_task("SomeTask", "test.txt", {}, {})
        assert status == "SKIPPED"


def _capture_judge_console(monkeypatch) -> io.StringIO:
    """Redirect the judge module's Rich console to an in-memory buffer."""
    buf = io.StringIO()
    monkeypatch.setattr(
        "src.core.judge.console",
        Console(file=buf, width=120, color_system="standard"),
    )
    return buf


def _active_styles_around(out: str, needle: str) -> list[str]:
    """Return the SGR style codes active at each occurrence of ``needle``."""
    styles = []
    for m in re.finditer(re.escape(needle), out):
        before = out[: m.start()]
        seqs = list(re.finditer(r"\x1b\[([0-9;]*)m", before))
        styles.append(seqs[-1].group(1) if seqs else "")
    return styles


def _assert_no_red_foreground(out: str, needle: str):
    """Assert that ``needle`` is never rendered with a red foreground (SGR 31)."""
    styles = _active_styles_around(out, needle)
    assert styles, f"{needle!r} not found in output"
    for style in styles:
        codes = {c for c in style.split(";") if c.isdigit()}
        assert "31" not in codes, f"{needle!r} rendered with red foreground: {style}"


@pytest.mark.asyncio
async def test_judge_failure_panel_escapes_doc_path(judge, monkeypatch):
    """An attacker-controlled doc.path must not inject Rich markup into the failure panel header."""
    buf = _capture_judge_console(monkeypatch)
    evil_path = "x[bold red]FAKE ERROR[/bold red]"

    with patch.object(config, "judge_enabled", True):
        status = await judge.judge_task(
            SUMMARIZER_NAME, evil_path, {"status": "FAILED", "error": "boom"}, {}
        )

    assert status == "FAILED"
    out = buf.getvalue()
    # The forged bold-red style must not be applied to the injected text.
    _assert_no_red_foreground(out, "FAKE ERROR")
    # The path is still displayed, as inert literal text.
    assert "FAKE ERROR" in re.sub(r"\x1b\[[0-9;]*m", "", out)


@pytest.mark.asyncio
async def test_judge_failure_panel_survives_unbalanced_tags(judge, monkeypatch):
    """A path containing an unbalanced closing tag must not raise MarkupError."""
    buf = _capture_judge_console(monkeypatch)

    with patch.object(config, "judge_enabled", True):
        status = await judge.judge_task(
            SUMMARIZER_NAME,
            "y[/dim][bold red]z",  # unbalanced closing tag
            {"status": "FAILED", "error": "boom"},
            {},
        )

    assert status == "FAILED"
    # The raw tag text survives as literal output instead of crashing the judge loop.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", buf.getvalue())
    assert "y[/dim][bold red]z" in plain


@pytest.mark.asyncio
async def test_judge_failure_panel_escapes_llm_reasoning(
    judge, mock_provider, monkeypatch
):
    """LLM-derived reasoning (attacker-influenced via file content) must not inject Rich markup."""
    buf = _capture_judge_console(monkeypatch)
    mock_provider.generate.return_value = (
        '{"accuracy": 1, "coverage": 1, "hallucination_free": 1,'
        ' "reasoning": "[bold red]FOGGED JUDGE[/bold red]"}'
    )
    context = {"TextExtractor": {"text": "some text"}}
    result = {"summary": "some summary"}

    with patch.object(config, "judge_enabled", True):
        status = await judge.judge_task(
            SUMMARIZER_NAME, "/tmp/normal.txt", result, context
        )

    assert status == "FAILED"
    out = buf.getvalue()
    # The forged bold-red style must not be applied to the injected text.
    _assert_no_red_foreground(out, "FOGGED JUDGE")
    # The reasoning text is still displayed, as inert literal words.
    assert "FOGGED JUDGE" in re.sub(r"\x1b\[[0-9;]*m", "", out)


@pytest.mark.asyncio
async def test_judge_skipped_task(judge):
    with patch.object(config, "judge_enabled", True):
        status = await judge.judge_task("SomeTask", "test.txt", {"skipped": True}, {})
        assert status == "SKIPPED"


@pytest.mark.asyncio
async def test_judge_not_judgeable(judge):
    with patch.object(config, "judge_enabled", True):
        status = await judge.judge_task(
            "UnknownTask", "test.txt", {"status": "COMPLETED"}, {}
        )
        assert status == "SKIPPED"


@pytest.mark.asyncio
async def test_judge_empty_response(judge, mock_provider):
    with patch.object(config, "judge_enabled", True):
        mock_provider.generate.return_value = "invalid json"
        with patch.object(
            judge, "_handle_failure", new_callable=AsyncMock
        ) as mock_handle:
            context = {"TextExtractor": {"text": "some text"}}
            result = {"summary": "some summary"}
            status = await judge.judge_task(
                SUMMARIZER_NAME, "test.txt", result, context
            )
            assert status == "ERROR"
            mock_handle.assert_called_once()


@pytest.mark.asyncio
async def test_judge_provider_error(judge, mock_provider):
    with patch.object(config, "judge_enabled", True):
        mock_provider.generate.side_effect = Exception("API down")
        with patch.object(
            judge, "_handle_failure", new_callable=AsyncMock
        ) as mock_handle:
            context = {"TextExtractor": {"text": "some text"}}
            result = {"summary": "some summary"}
            status = await judge.judge_task(
                SUMMARIZER_NAME, "test.txt", result, context
            )
            assert status == "ERROR"
            mock_handle.assert_called_once()


@pytest.mark.asyncio
async def test_judge_passed(judge, mock_provider):
    with patch.object(config, "judge_enabled", True):
        mock_provider.generate.return_value = '{"accuracy": 5, "coverage": 5, "hallucination_free": 5, "reasoning": "Good"}'
        context = {"TextExtractor": {"text": "some text"}}
        result = {"summary": "some summary"}
        status = await judge.judge_task(SUMMARIZER_NAME, "test.txt", result, context)
        assert status == "PASSED"


@pytest.mark.asyncio
async def test_judge_missing_scores_fails(judge, mock_provider):
    """A malformed response without required score fields should FAIL, not silently pass."""
    with patch.object(config, "judge_enabled", True):
        mock_provider.generate.return_value = '{"reasoning": "Some analysis"}'
        with patch.object(
            judge, "_handle_failure", new_callable=AsyncMock
        ) as mock_handle:
            context = {"TextExtractor": {"text": "some text"}}
            result = {"summary": "some summary"}
            status = await judge.judge_task(
                SUMMARIZER_NAME, "test.txt", result, context
            )
            assert status == "FAILED"
            mock_handle.assert_called_once()


@pytest.mark.asyncio
async def test_judge_low_coverage_fails(judge, mock_provider):
    """A response with low coverage score (<4) should fail the judge task evaluation."""
    with patch.object(config, "judge_enabled", True):
        mock_provider.generate.return_value = '{"accuracy": 5, "coverage": 2, "hallucination_free": 5, "reasoning": "Good except missing major parts"}'
        with patch.object(
            judge, "_handle_failure", new_callable=AsyncMock
        ) as mock_handle:
            context = {"TextExtractor": {"text": "some text"}}
            result = {"summary": "some summary"}
            status = await judge.judge_task(
                SUMMARIZER_NAME, "test.txt", result, context
            )
            assert status == "FAILED"
            mock_handle.assert_called_once()


@pytest.mark.asyncio
async def test_run_standalone_judge_retry_and_persist(db_session, test_engine, mocker):
    """
    Test standalone judge's self-healing retry-and-persist path.
    Verify that a failed judge result triggers analyzer retry,
    persists the corrected result/status/version, and syncs FTS.
    """
    from src.scanner import run_standalone_judge
    from src.db.models import Document, AnalysisTask, TaskStatus, DocumentStatus
    from src.core.analyzer_names import SUMMARIZER_NAME
    from src.core.plugin_registry import ANALYZER_REGISTRY
    from unittest.mock import MagicMock
    from sqlmodel import SQLModel

    # Ensure tables are created for our imported models
    async with test_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    # 1. Populate test Document and Task in the SQLite in-memory DB
    doc = Document(
        path="/path/to/test_doc.txt",
        mime_type="text/plain",
        file_hash="dummyhash",
        file_size=100,
        mtime=1.0,
        status=DocumentStatus.COMPLETED,
    )
    db_session.add(doc)
    await db_session.commit()

    task = AnalysisTask(
        document_id=doc.id,
        task_name=SUMMARIZER_NAME,
        plugin_version="1.0",
        status=TaskStatus.COMPLETED,
        result_data='{"summary": "Bad summary that will fail judge", "skipped": false}',
    )
    db_session.add(task)
    await db_session.commit()

    # 2. Patch the async_session_maker in engine and scanner to use our test engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession

    mock_maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    mocker.patch("src.scanner.async_session_maker", return_value=mock_maker())
    mocker.patch("src.db.engine.async_session_maker", return_value=mock_maker())
    mocker.patch("src.db.engine.init_db", AsyncMock())
    mocker.patch("src.scanner.init_db", AsyncMock())

    # Mock TaskJudge to return:
    # First check: FAILED
    # Second check (after retry): PASSED
    mock_judge_instance = AsyncMock()
    mock_judge_instance.judge_task.side_effect = ["FAILED", "PASSED"]
    mocker.patch("src.core.judge.TaskJudge", return_value=mock_judge_instance)

    # Mock the SummarizerPlugin in registry and its analyze method
    mock_analyzer_instance = AsyncMock()
    mock_analyzer_instance.analyze.return_value = {
        "summary": "This is a corrected, highly accurate summary",
        "skipped": False,
    }
    mock_analyzer_cls = MagicMock(return_value=mock_analyzer_instance)
    mock_analyzer_cls._analyzer_version = "1.9"
    mocker.patch.dict(ANALYZER_REGISTRY, {SUMMARIZER_NAME: mock_analyzer_cls})

    # Mock FTS sync and console input to prevent blocking
    mock_sync_fts = mocker.patch("src.db.fts.sync_document_to_fts", AsyncMock())
    mocker.patch("rich.console.Console", MagicMock())
    mocker.patch("src.scanner.input", return_value="")

    # 3. Run standalone judge
    await run_standalone_judge()

    # 4. Verify results were updated in the DB
    await db_session.refresh(task)

    assert task.status == TaskStatus.COMPLETED
    assert task.plugin_version == "1.9"
    assert "corrected, highly accurate summary" in task.result_data
    assert task.error_message is None

    # Verify analyzer and FTS were invoked
    mock_analyzer_instance.analyze.assert_called_once_with(
        "/path/to/test_doc.txt",
        "text/plain",
        {
            SUMMARIZER_NAME: {
                "summary": "Bad summary that will fail judge",
                "skipped": False,
            }
        },
    )
    mock_sync_fts.assert_called_once()


@pytest.mark.asyncio
async def test_run_standalone_judge_preload_contexts_sqlite(
    db_session, test_engine, mocker
):
    """Verify run_standalone_judge correctly preloads contexts for multiple documents using json_each."""
    from src.scanner import run_standalone_judge
    from src.db.models import Document, AnalysisTask, TaskStatus, DocumentStatus
    from src.core.analyzer_names import SUMMARIZER_NAME, TEXT_EXTRACTOR_NAME
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlmodel import SQLModel

    async with test_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    # 1. Create two documents
    doc1 = Document(
        id=101,
        path="/path/to/doc1.txt",
        mime_type="text/plain",
        file_hash="hash101",
        file_size=100,
        mtime=1.0,
        status=DocumentStatus.COMPLETED,
    )
    doc2 = Document(
        id=102,
        path="/path/to/doc2.txt",
        mime_type="text/plain",
        file_hash="hash102",
        file_size=200,
        mtime=2.0,
        status=DocumentStatus.COMPLETED,
    )
    db_session.add_all([doc1, doc2])
    await db_session.commit()

    # Add tasks for doc1 and doc2
    t1_extract = AnalysisTask(
        document_id=doc1.id,
        task_name=TEXT_EXTRACTOR_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"text": "Content of doc 1"}',
    )
    t1_sum = AnalysisTask(
        document_id=doc1.id,
        task_name=SUMMARIZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"summary": "Summary of doc 1"}',
    )
    t2_extract = AnalysisTask(
        document_id=doc2.id,
        task_name=TEXT_EXTRACTOR_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"text": "Content of doc 2"}',
    )
    t2_sum = AnalysisTask(
        document_id=doc2.id,
        task_name=SUMMARIZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"summary": "Summary of doc 2"}',
    )
    db_session.add_all([t1_extract, t1_sum, t2_extract, t2_sum])
    await db_session.commit()

    mock_maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    mocker.patch("src.scanner.async_session_maker", side_effect=mock_maker)
    mocker.patch("src.db.engine.async_session_maker", side_effect=mock_maker)
    mocker.patch("src.db.engine.init_db", AsyncMock())
    mocker.patch("src.scanner.init_db", AsyncMock())
    mocker.patch("rich.console.Console", MagicMock())
    mocker.patch("src.scanner.input", return_value="")

    mock_judge_instance = AsyncMock()
    mock_judge_instance.judge_task.return_value = "PASSED"
    mocker.patch("src.core.judge.TaskJudge", return_value=mock_judge_instance)

    await run_standalone_judge()

    # Verify judge_task was called for the tasks and received the populated document_contexts
    assert mock_judge_instance.judge_task.call_count == 4
    for call_args in mock_judge_instance.judge_task.call_args_list:
        doc_path = call_args[0][1]
        context = call_args[0][3]

        if doc_path == "/path/to/doc1.txt":
            assert context == {
                TEXT_EXTRACTOR_NAME: {"text": "Content of doc 1"},
                SUMMARIZER_NAME: {"summary": "Summary of doc 1"},
            }
        elif doc_path == "/path/to/doc2.txt":
            assert context == {
                TEXT_EXTRACTOR_NAME: {"text": "Content of doc 2"},
                SUMMARIZER_NAME: {"summary": "Summary of doc 2"},
            }


@pytest.mark.asyncio
async def test_run_standalone_judge_preload_contexts_non_sqlite_fallback(
    db_session, test_engine, mocker
):
    """Verify run_standalone_judge fallback path preloads contexts properly on non-SQLite backends."""
    from src.scanner import run_standalone_judge
    from src.db.models import Document, AnalysisTask, TaskStatus, DocumentStatus
    from src.core.analyzer_names import SUMMARIZER_NAME
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlmodel import SQLModel

    async with test_engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)

    # 1. Create two documents
    doc1 = Document(
        id=201,
        path="/path/to/doc201.txt",
        mime_type="text/plain",
        file_hash="hash201",
        file_size=100,
        mtime=1.0,
        status=DocumentStatus.COMPLETED,
    )
    doc2 = Document(
        id=202,
        path="/path/to/doc202.txt",
        mime_type="text/plain",
        file_hash="hash202",
        file_size=200,
        mtime=2.0,
        status=DocumentStatus.COMPLETED,
    )
    db_session.add_all([doc1, doc2])
    await db_session.commit()

    t1_sum = AnalysisTask(
        document_id=doc1.id,
        task_name=SUMMARIZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"summary": "Fallback summary 1"}',
    )
    t2_sum = AnalysisTask(
        document_id=doc2.id,
        task_name=SUMMARIZER_NAME,
        status=TaskStatus.COMPLETED,
        result_data='{"summary": "Fallback summary 2"}',
    )
    db_session.add_all([t1_sum, t2_sum])
    await db_session.commit()

    # Simulate non-SQLite dialect
    mocker.patch.object(test_engine.dialect, "name", "postgresql")

    mock_maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    mocker.patch("src.scanner.async_session_maker", side_effect=mock_maker)
    mocker.patch("src.db.engine.async_session_maker", side_effect=mock_maker)
    mocker.patch("src.db.engine.init_db", AsyncMock())
    mocker.patch("src.scanner.init_db", AsyncMock())
    mocker.patch("rich.console.Console", MagicMock())
    mocker.patch("src.scanner.input", return_value="")

    mock_judge_instance = AsyncMock()
    mock_judge_instance.judge_task.return_value = "PASSED"
    mocker.patch("src.core.judge.TaskJudge", return_value=mock_judge_instance)

    await run_standalone_judge()

    assert mock_judge_instance.judge_task.call_count == 2
    for call_args in mock_judge_instance.judge_task.call_args_list:
        doc_path = call_args[0][1]
        context = call_args[0][3]
        if doc_path == "/path/to/doc201.txt":
            assert context == {SUMMARIZER_NAME: {"summary": "Fallback summary 1"}}
        elif doc_path == "/path/to/doc202.txt":
            assert context == {SUMMARIZER_NAME: {"summary": "Fallback summary 2"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", ["sqlite", "postgresql"])
async def test_run_standalone_judge_logs_unreadable_result_data(
    db_session, test_engine, mocker, caplog, dialect
):
    """An unreadable result is logged once and skipped, and the other tasks are still judged."""
    from src.scanner import run_standalone_judge
    from src.db.models import Document, AnalysisTask, TaskStatus, DocumentStatus
    from src.core.analyzer_names import TEXT_EXTRACTOR_NAME
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.ext.asyncio import AsyncSession

    db_session.add(
        Document(
            id=301,
            path="/path/to/doc301.txt",
            mime_type="text/plain",
            file_hash="hash301",
            file_size=100,
            mtime=1.0,
            status=DocumentStatus.COMPLETED,
        )
    )
    await db_session.commit()
    for name, data in [
        (TEXT_EXTRACTOR_NAME, '{"text": "private words'),
        (SUMMARIZER_NAME, '{"summary": "ok"}'),
    ]:
        db_session.add(
            AnalysisTask(
                document_id=301,
                task_name=name,
                status=TaskStatus.COMPLETED,
                result_data=data,
            )
        )
    await db_session.commit()

    mocker.patch.object(test_engine.dialect, "name", dialect)
    mock_maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    mocker.patch("src.db.engine.async_session_maker", side_effect=mock_maker)
    mocker.patch("src.db.engine.init_db", AsyncMock())
    mocker.patch("rich.console.Console", MagicMock())
    mock_judge = AsyncMock()
    mock_judge.judge_task.return_value = "PASSED"
    mocker.patch("src.core.judge.TaskJudge", return_value=mock_judge)

    with caplog.at_level("WARNING", logger="src.scanner"):
        await run_standalone_judge()

    warnings = [r.getMessage() for r in caplog.records if r.name == "src.scanner"]
    assert len(warnings) == 1
    assert TEXT_EXTRACTOR_NAME in warnings[0]
    assert "/path/to/doc301.txt" in warnings[0]
    assert "private words" not in warnings[0]

    mock_judge.judge_task.assert_awaited_once()
    task_name, _, _, context = mock_judge.judge_task.call_args.args
    assert task_name == SUMMARIZER_NAME
    assert context == {SUMMARIZER_NAME: {"summary": "ok"}}

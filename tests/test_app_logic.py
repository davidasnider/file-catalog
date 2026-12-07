import pytest
from unittest.mock import patch
from contextlib import asynccontextmanager
from src.db.models import AnalysisTask, Document
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlmodel import SQLModel
from src.ui.snippets import render_snippet
from src.db.fts import FTS_HL_START, FTS_HL_END


def test_render_snippet_basic():
    text = f"Hello {FTS_HL_START}world{FTS_HL_END}!"
    assert render_snippet(text) == r"Hello **world**\!"


def test_render_snippet_html_escaping():
    text = f"<script>alert(1)</script> {FTS_HL_START}highlight{FTS_HL_END}"
    # html.escape with quote=False turns < to &lt; and > to &gt;
    assert (
        render_snippet(text) == r"&lt;script&gt;alert\(1\)&lt;/script&gt; **highlight**"
    )


def test_render_snippet_markdown_escaping():
    text = f"Link [example](http://example.com) *bold* _italic_ {FTS_HL_START}term{FTS_HL_END}"
    # [ ] ( ) * _ . should be escaped
    expected = r"Link \[example\]\(http://example\.com\) \*bold\* \_italic\_ **term**"
    assert render_snippet(text) == expected


def test_render_snippet_quote_regression():
    # Test the regression mentioned by the reviewer
    text = f"It's a {FTS_HL_START}test{FTS_HL_END}"
    # With quote=False, ' should stay as '
    # If quote=True, ' becomes &#x27;
    # Then # is escaped to \#
    # So it becomes &\#x27;
    assert render_snippet(text) == "It's a **test**"


def test_render_snippet_double_quote():
    text = f'He said "hello" {FTS_HL_START}now{FTS_HL_END}'
    assert render_snippet(text) == 'He said "hello" **now**'


def test_render_snippet_unmatched_end_marker():
    """Unmatched end marker outside highlight gets escaped as literal text."""
    text = f"Hello world{FTS_HL_END}"
    # Control chars \x01/\x02 contain no Markdown special chars,
    # so they pass through the escaping regex unchanged.
    expected = f"Hello world{FTS_HL_END}"
    assert render_snippet(text) == expected


def test_render_snippet_unmatched_start_marker():
    """Unmatched start marker (truncated snippet) gets closed at end."""
    text = f"Find this: {FTS_HL_START}important term"
    expected = r"Find this: **important term**"
    assert render_snippet(text) == expected


def test_render_snippet_nested_start_marker():
    """Nested start marker inside a highlight is escaped as literal text."""
    text = f"Text {FTS_HL_START}inner {FTS_HL_START}still{FTS_HL_END} here"
    expected = f"Text **inner {FTS_HL_START}still** here"
    assert render_snippet(text) == expected


def test_render_snippet_missing_start_then_end():
    """End marker before any start is escaped, then normal pair works."""
    text = f"Before{FTS_HL_END} mid {FTS_HL_START}found{FTS_HL_END} after"
    expected = f"Before{FTS_HL_END} mid **found** after"
    assert render_snippet(text) == expected


def test_get_task_status_color_deterministic_for_repeated_calls():
    """get_task_status_color must be stable across repeated calls.

    The dashboard detail view now computes the color once per task and reuses it
    for both the skip decision and the expander label, so the function must
    return identical results when called multiple times on the same task.
    """
    from app import get_task_status_color
    from src.db.models import TaskStatus

    skipped = AnalysisTask(
        document_id=1,
        task_name="Summarizer",
        status=TaskStatus.COMPLETED,
        result_data='{"skipped": true, "reason": "small file"}',
    )
    failed_extraction = AnalysisTask(
        document_id=1,
        task_name="TextExtractor",
        status=TaskStatus.COMPLETED,
        result_data='{"extracted": false}',
    )

    for _ in range(3):
        assert get_task_status_color(skipped) == "⚪"
    for _ in range(3):
        assert get_task_status_color(failed_extraction) == "🔴"


def test_get_task_status_color_reuses_pre_parsed_data():
    """Passing parsed_data must yield the same colors as parsing result_data itself.

    The dashboard parses each task's result_data JSON once and shares the payload
    between the color logic and the render loop, so both paths must agree.
    """
    from app import _load_result_data, get_task_status_color
    from src.db.models import TaskStatus

    skipped = AnalysisTask(
        document_id=1,
        task_name="Summarizer",
        status=TaskStatus.COMPLETED,
        result_data='{"skipped": true, "reason": "small file"}',
    )
    failed_extraction = AnalysisTask(
        document_id=1,
        task_name="TextExtractor",
        status=TaskStatus.COMPLETED,
        result_data='{"extracted": false}',
    )
    malformed = AnalysisTask(
        document_id=1,
        task_name="Broken",
        status=TaskStatus.COMPLETED,
        result_data="{not valid json",
    )

    for task in (skipped, failed_extraction, malformed):
        parsed = _load_result_data(task)
        assert get_task_status_color(task) == get_task_status_color(
            task, parsed_data=parsed
        )
    assert _load_result_data(malformed) is None


def _build_test_db(task_configs):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    async def init():
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)

        async_session = sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False
        )
        async with async_session() as session:
            for doc_id, task_name in task_configs:
                # Add doc if it doesn't exist
                doc = await session.get(Document, doc_id)
                if not doc:
                    doc = Document(id=doc_id, path=f"/tmp/{doc_id}")
                    session.add(doc)
                task = AnalysisTask(document_id=doc_id, task_name=task_name)
                session.add(task)
            await session.commit()

    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No running loop - safe to use asyncio.run()
        asyncio.run(init())
    else:
        # Already in an event loop (e.g., pytest-asyncio)
        loop.run_until_complete(init())

    return engine


class TestFetchAllTasksForDocuments:
    """Tests for fetch_all_tasks_for_documents using SQLite json_each()."""

    @patch("app.async_session_maker")
    def test_fetch_all_tasks_returns_correct_grouping(self, mock_session_maker):
        """Verify tasks are correctly grouped by document_id via real SQL."""
        engine = _build_test_db(
            [
                (1, "TextExtractor"),
                (1, "Summarizer"),
                (2, "TextExtractor"),
            ]
        )
        real_sm = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        @asynccontextmanager
        async def mock_sm():
            async with real_sm() as session:
                yield session

        mock_session_maker.side_effect = mock_sm
        doc_ids = [1, 2]

        from app import fetch_all_tasks_for_documents

        fetch_all_tasks_for_documents.clear()
        result = fetch_all_tasks_for_documents(doc_ids)

        assert len(result[1]) == 2
        assert len(result[2]) == 1

    def test_fetch_all_tasks_empty_doc_ids(self):
        """Empty doc_ids should return an empty dict without hitting the DB."""
        from app import fetch_all_tasks_for_documents

        fetch_all_tasks_for_documents.clear()
        result = fetch_all_tasks_for_documents([])

        assert result == {}

    @patch("app.async_session_maker")
    def test_fetch_all_tasks_missing_doc_ids_get_empty_lists(self, mock_session_maker):
        """Document IDs with no matching tasks should get empty lists."""
        engine = _build_test_db(
            [
                (1, "TextExtractor"),
            ]
        )
        real_sm = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        @asynccontextmanager
        async def mock_sm():
            async with real_sm() as session:
                yield session

        mock_session_maker.side_effect = mock_sm
        doc_ids = [1, 2, 3]

        from app import fetch_all_tasks_for_documents

        fetch_all_tasks_for_documents.clear()
        result = fetch_all_tasks_for_documents(doc_ids)

        assert len(result[1]) == 1
        assert result[2] == []
        assert result[3] == []

    @patch("app.async_session_maker")
    def test_fetch_all_tasks_single_document(self, mock_session_maker):
        """Single document ID should work correctly."""
        engine = _build_test_db(
            [
                (42, "TextExtractor"),
                (42, "Summarizer"),
            ]
        )
        real_sm = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        @asynccontextmanager
        async def mock_sm():
            async with real_sm() as session:
                yield session

        mock_session_maker.side_effect = mock_sm
        doc_ids = [42]

        from app import fetch_all_tasks_for_documents

        fetch_all_tasks_for_documents.clear()
        result = fetch_all_tasks_for_documents(doc_ids)

        assert len(result[42]) == 2

    @patch("app.async_session_maker")
    def test_fetch_all_tasks_non_sqlite_fallback(self, mock_session_maker):
        """Non-SQLite dialect should fall back to chunked IN() queries."""
        engine = _build_test_db(
            [
                (1, "TextExtractor"),
                (2, "Summarizer"),
            ]
        )
        real_sm = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

        @asynccontextmanager
        async def mock_sm():
            async with real_sm() as session:
                # Mock the dialect to simulate a non-SQLite backend
                with patch.object(session.bind.dialect, "name", "postgresql"):
                    yield session

        mock_session_maker.side_effect = mock_sm
        doc_ids = [1, 2]

        from app import fetch_all_tasks_for_documents

        fetch_all_tasks_for_documents.clear()
        result = fetch_all_tasks_for_documents(doc_ids)

        assert len(result[1]) == 1
        assert result[1][0].task_name == "TextExtractor"
        assert len(result[2]) == 1
        assert result[2][0].task_name == "Summarizer"


class TestDashboardUI:
    """Tests for dashboard UI components and interaction flows in app.py."""

    @pytest.fixture(autouse=True)
    def isolated_db(self, tmp_path, monkeypatch):
        """Point app.py at an empty temp database instead of ./file_catalog.db."""
        import asyncio

        import streamlit as st
        from sqlalchemy.pool import NullPool

        import src.db.engine as db_engine

        # NullPool: app.py opens a fresh event loop per query via asyncio.run()
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'test_catalog.db'}", poolclass=NullPool
        )
        monkeypatch.setattr(db_engine, "engine", engine)
        monkeypatch.setattr(
            db_engine,
            "async_session_maker",
            sessionmaker(engine, class_=AsyncSession, expire_on_commit=False),
        )
        asyncio.run(db_engine.init_db())
        st.cache_data.clear()
        yield
        st.cache_data.clear()

    def test_refresh_cache_toast_flow(self):
        """Verify that clicking Refresh Cache triggers a toast notification and clears session state flag."""
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py")
        at.run(timeout=10)
        assert len(at.toast) == 0

        refresh_button = next(
            (b for b in at.sidebar.button if "Refresh Cache" in b.label), None
        )
        assert refresh_button is not None
        refresh_button.click().run(timeout=10)

        assert len(at.toast) == 1
        assert "Cache refreshed successfully!" in at.toast[0].value
        assert at.session_state["_show_toast"] is False

    def test_toast_displays_when_session_state_flag_set(self):
        """Verify that when _show_toast is set in session state, toast is displayed and flag reset."""
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py")
        at.session_state["_show_toast"] = True
        at.run(timeout=10)

        assert len(at.toast) == 1
        assert "Cache refreshed successfully!" in at.toast[0].value
        assert at.session_state["_show_toast"] is False

    def test_document_index_rendered_in_main_view(self):
        """Verify Document Index dataframe is placed in main layout rather than sidebar."""
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py")
        at.run(timeout=10)

        assert "Document Index" in [s.value for s in at.subheader]
        assert "Document Index" not in [s.value for s in at.sidebar.subheader]
        assert len(at.sidebar.dataframe) == 0

    def test_empty_documents_shows_warning(self):
        """Verify warning message is displayed when filtering yields no documents."""
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py")
        at.run(timeout=10)

        search_input = next(
            t for t in at.sidebar.text_input if "Search path" in t.label
        )
        search_input.input("nonexistent_filter_xyz_123").run(timeout=10)

        warnings = [w.value for w in at.warning]
        assert any(
            "No documents found matching your filters. Try adjusting your criteria in the sidebar."
            in w
            for w in warnings
        )

    def test_unselected_status_shows_info(self):
        """Verify warning message is displayed when no document status is selected."""
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py")
        at.run(timeout=10)

        status_ms = next(
            ms
            for ms in at.sidebar.multiselect
            if "Filter by Document Status" in ms.label
        )
        for s in list(status_ms.value):
            status_ms.unselect(s)
        status_ms.run(timeout=10)

        warnings = [w.value for w in at.warning]
        assert any(
            "All documents are hidden because no Document Status is selected." in w
            for w in warnings
        )

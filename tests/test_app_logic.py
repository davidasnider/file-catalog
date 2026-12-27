import io
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel

from src.db.fts import FTS_HL_END, FTS_HL_START
from sqlalchemy import text
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.ui.snippets import plain, render_snippet, safe_markdown
from src.ui.status import load_result, task_state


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


def test_text_from_files_is_not_formatted():
    assert plain("a_b*[x](y).pdf") == r"a\_b\*\[x\]\(y\)\.pdf"
    assert safe_markdown("**$5** ![x](http://a)") == r"**\$5** !\[x](http://a)"


@pytest.mark.parametrize(
    ("status", "result", "expected"),
    [
        (TaskStatus.COMPLETED, '{"skipped": true}', "skipped"),
        (TaskStatus.COMPLETED, '{"extracted": false}', "nothing found"),
        (TaskStatus.COMPLETED, '{"extracted": true}', "done"),
        (TaskStatus.COMPLETED, "{not valid json", "done"),
        (TaskStatus.FAILED, None, "failed"),
        (TaskStatus.PENDING, None, "waiting"),
    ],
)
def test_task_state(status, result, expected):
    task = AnalysisTask(document_id=1, task_name="X", status=status, result_data=result)
    assert task_state(task, load_result(task)) == expected


def _task(name, result, status=TaskStatus.COMPLETED, error=None):
    return AnalysisTask(
        id=hash(name) % 10**6,
        document_id=1,
        task_name=name,
        status=status,
        result_data=result,
        error_message=error,
    )


def _details(monkeypatch, tasks, tab="Overview", document=None):
    """Render the details of a document that has these tasks."""
    from streamlit.testing.v1 import AppTest

    from src.ui import details

    def script(document, tab):
        import streamlit as st

        from src.ui.details import render_details

        st.session_state["details_tabs"] = tab
        render_details(document, "")

    monkeypatch.setattr(details, "fetch_document_tasks", lambda _id: tasks)
    document = document or Document(
        id=1, path="/a/b.txt", status=DocumentStatus.COMPLETED
    )
    at = AppTest.from_function(script, args=(document, tab)).run(timeout=10)
    assert not at.exception
    return at


SHORT = _task("Summarizer", '{"summary": "short", "model": "m"}')


@pytest.mark.parametrize(
    ("deep", "expected"),
    [
        (_task("DeepSummarizer", '{"extensive_summary": "deep"}'), "deep"),
        (_task("DeepSummarizer", '{"skipped": true}'), "short"),
        (_task("DeepSummarizer", None, TaskStatus.FAILED, "x"), "short"),
        (_task("DeepSummarizer", None, TaskStatus.PENDING), "short"),
    ],
)
def test_details_prefer_a_usable_deep_summary(monkeypatch, deep, expected):
    at = _details(monkeypatch, [SHORT, deep])
    assert expected in [m.value for m in at.markdown]


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (0, "0 bytes"),
        (999, "999 bytes"),
        (1500, "1.5 KB"),
        # Must not print "1000 KB" at the unit boundary
        (999_950, "1.0 MB"),
        (999_950_000, "1.0 GB"),
    ],
)
def test_format_size(size, expected):
    from src.ui.details import _format_size

    assert _format_size(size) == expected


def test_choose_summary():
    from src.core.analyzer_names import DEEP_SUMMARIZER_NAME, SUMMARIZER_NAME
    from src.ui.details import _choose_summary

    short = _task(SUMMARIZER_NAME, '{"summary": "short"}')
    deep = _task(DEEP_SUMMARIZER_NAME, '{"extensive_summary": "deep"}')
    parsed = {
        short.id: {"summary": "short"},
        deep.id: {"extensive_summary": "deep"},
    }
    assert _choose_summary([short, deep], parsed) is deep

    skipped = _task(DEEP_SUMMARIZER_NAME, '{"skipped": true}')
    assert (
        _choose_summary(
            [short, skipped],
            {short.id: parsed[short.id], skipped.id: {"skipped": True}},
        )
        is short
    )

    failed = _task(DEEP_SUMMARIZER_NAME, None, TaskStatus.FAILED, "out of memory")
    assert _choose_summary([failed], {failed.id: None}) is None


def test_load_picture_rejects_truncated_image(tmp_path):
    from PIL import Image

    from src.ui.previews import load_picture

    good = tmp_path / "good.jpg"
    Image.new("RGB", (200, 200), "red").save(good)
    assert load_picture(str(good)) == str(good)

    # A valid header but cut-off data must not reach st.image as a raw path:
    # Image.open succeeds here, only decoding the pixels reveals the damage.
    broken = tmp_path / "broken.jpg"
    data = good.read_bytes()
    broken.write_bytes(data[: len(data) // 2])
    with Image.open(broken) as image:
        assert image.format == "JPEG"
        with pytest.raises(OSError):
            image.load()
    assert load_picture(str(broken)) is None


def test_details_show_problems(monkeypatch, tmp_path):
    failed = _task("Summarizer", None, TaskStatus.FAILED, "out of memory")
    at = _details(monkeypatch, [failed])
    assert "out of memory" in at.error[1].value

    damaged = tmp_path / "damaged.jpg"
    for content, message in ((None, "not on disk"), (b"x", "may be damaged")):
        if content:
            damaged.write_bytes(content)
        image = Document(id=1, path=str(damaged), mime_type="image/jpeg")
        assert (
            message in _details(monkeypatch, [SHORT], document=image).warning[0].value
        )


def test_details_all_results(monkeypatch):
    tasks = [
        SHORT,
        _task("Router", None, TaskStatus.FAILED, "no model"),
        _task("VideoAnalyzer", '{"skipped": true, "reason": "not a video"}'),
        _task("EmailParser", "{not valid json"),
        _task("TextExtractor", '{"text": "hello", "extracted": true}'),
    ]
    at = _details(monkeypatch, tasks, "All results")
    labels = [expander.label for expander in at.expander]
    assert ["TextExtractor" in labels[0], "1 skipped" in labels[-1]] == [True, True]
    assert at.error[0].value == "no model"
    assert "not a video" in at.markdown[-1].value
    assert "{not valid json" in [code.value for code in at.code]
    assert _details(monkeypatch, tasks, "Text").code[0].value == "hello"

    # An email's own text is used when the text extraction failed
    email = _task("EmailParser", '{"emails": [{"body_text": "hi there"}]}')
    failed = _task("TextExtractor", None, TaskStatus.FAILED)
    at = _details(monkeypatch, [email, failed], "Text")
    assert at.code[0].value == "hi there"


@pytest.mark.parametrize(
    ("rows", "cells", "expected_rows"),
    [
        ([], [(3, "File")], [3]),
        # The clicked cell wins over a row that was selected before
        ([5], [(3, "Status")], [3]),
        ([5], [], [5]),
        ([], [], []),
    ],
)
def test_select_clicked_row(monkeypatch, rows, cells, expected_rows):
    from streamlit.typing import DataframeState

    from src.ui import toolbar

    selection = {"rows": rows, "columns": [], "cells": cells}
    state = {"table": DataframeState({"selection": selection})}
    monkeypatch.setattr(toolbar.st, "session_state", state)

    toolbar.select_clicked_row("table")

    assert state["table"]["selection"]["rows"] == expected_rows
    assert not state["table"]["selection"].get("cells")


class TestDashboardQueries:
    """Tests for the dashboard's document index and filter queries."""

    @pytest.fixture(autouse=True)
    def catalog(self, tmp_path, monkeypatch):
        """Point app.py at a small catalog and return nothing cached between tests."""
        import asyncio

        import streamlit as st
        from sqlalchemy.pool import NullPool

        import src.db.engine as db_engine

        # NullPool: app.py opens a fresh event loop per query via asyncio.run()
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'catalog.db'}", poolclass=NullPool
        )
        maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        completed, failed = TaskStatus.COMPLETED, TaskStatus.FAILED
        tasks = [
            (1, "EstateAnalyzer", completed, '{"is_estate_document": true}'),
            (1, "PasswordExtractor", completed, '{"passwords": ["x"]}'),
            (2, "EstateAnalyzer", completed, '{"is_estate_document": false}'),
            (2, "PIIHarvester", completed, '{"pii": {"secrets": ["x"]}}'),
            (
                2,
                "VisionAnalyzer",
                completed,
                '{"is_sfw": false, "adult_content_score": 5.0}',
            ),
            # Failed analyses are saved as not SFW, but they aren't NSFW matches
            (
                1,
                "VisionAnalyzer",
                completed,
                '{"is_sfw": false, "adult_content_score": 0}',
            ),
            (4, "VisionAnalyzer", completed, '{"is_sfw": false, "parse_error": true}'),
            (3, "EstateAnalyzer", failed, "{not valid json"),
            (3, "PasswordExtractor", completed, '{"passwords": []}'),
            (3, "PIIHarvester", completed, '{"pii": {"passwords": []}}'),
            (
                3,
                "VisionAnalyzer",
                completed,
                '{"is_sfw": true, "adult_content_score": 4}',
            ),
            (4, "VisionAnalyzer", completed, '{"skipped": true}'),
            (4, "EstateAnalyzer", completed, None),
            (3, "LockDetector", completed, '{"lock": "suspected"}'),
            (4, "LockDetector", completed, '{"lock": ""}'),
        ]

        async def init():
            async with engine.begin() as conn:
                await conn.run_sync(SQLModel.metadata.create_all)
                await conn.execute(
                    text(
                        "CREATE VIRTUAL TABLE document_fts USING fts5("
                        "document_id UNINDEXED, path, content, summary)"
                    )
                )
                # Document 3 repeats the word most, so it is the best match
                for doc_id, content in ((1, "tax form"), (3, "tax tax tax"), (4, "x")):
                    await conn.execute(
                        text(
                            "INSERT INTO document_fts(rowid, document_id, content) "
                            "VALUES (:id, :id, :content)"
                        ),
                        {"id": doc_id, "content": content},
                    )
            async with maker() as session:
                for doc_id in (1, 2, 3, 4):
                    session.add(
                        Document(
                            id=doc_id,
                            path=f"/docs/{doc_id % 2}/{doc_id}_100%.txt",
                            mime_type="application/pdf" if doc_id == 1 else None,
                            file_size=10,
                            mtime=0,
                            status=DocumentStatus.FAILED
                            if doc_id == 3
                            else DocumentStatus.COMPLETED,
                        )
                    )
                await session.flush()
                for doc_id, name, status, result in tasks:
                    session.add(
                        AnalysisTask(
                            document_id=doc_id,
                            task_name=name,
                            status=status,
                            result_data=result,
                            error_message="Bad 50% scan" if status == failed else None,
                        )
                    )
                await session.commit()

        asyncio.run(init())
        monkeypatch.setattr(db_engine, "async_session_maker", maker)
        st.cache_data.clear()
        yield
        st.cache_data.clear()

    @pytest.mark.parametrize(
        ("filters", "expected"),
        [
            ({}, [4, 3, 2, 1]),
            ({"document_statuses": ("FAILED",)}, [3]),
            ({"path": "2_100%"}, [2]),
            ({"path": "nope"}, []),
            ({"kinds": ("PDF",)}, [1]),
            ({"kinds": ("Other",)}, [4, 3, 2]),
            ({"smart": ("Estate",)}, [1]),
            ({"smart": ("NSFW",)}, [2]),
            ({"smart": ("Passwords",)}, [2, 1]),
            ({"smart": ("Locked",)}, [3]),
            ({"smart": ("Estate", "Passwords")}, [1]),
            ({"task_statuses": ("FAILED",)}, [3]),
            ({"task_statuses": ("FAILED",), "smart": ("Estate",)}, []),
            ({"failed_task": "EstateAnalyzer", "error": "50%"}, [3]),
            ({"failed_task": "VisionAnalyzer"}, []),
            ({"content": "tax"}, [3, 1]),
            ({"content": 'tax" form'}, [1]),
        ],
    )
    def test_fetch_files_filters_and_orders(self, filters, expected):
        from src.ui.queries import FileFilters, fetch_files

        files, total = fetch_files(FileFilters(**filters))
        assert list(files["id"]) == expected
        assert total == len(expected)

    def test_fetch_files_columns(self):
        from src.ui.queries import FileFilters, fetch_files

        files, _ = fetch_files(FileFilters(document_statuses=("FAILED", "COMPLETED")))
        assert list(files["Status"]) == ["", "Failed", "", ""]
        assert list(files["Folder"]) == ["0", "1", "0", "1"]
        assert files["Name"][0] == "4_100%.txt"

    def test_content_search_filters_before_it_limits(self, monkeypatch):
        """A match ranked below the limit must still be found when a filter is set."""
        from src.ui import queries

        monkeypatch.setattr(queries, "MAX_CONTENT_MATCHES", 1)
        files, total = queries.fetch_files(queries.FileFilters(content="tax"))
        assert (list(files["id"]), total) == ([3], 2)
        files, total = queries.fetch_files(
            queries.FileFilters(content="tax", smart=("Estate",))
        )
        assert (list(files["id"]), total) == ([1], 1)

    def test_smart_filter_counts(self):
        from src.ui.queries import fetch_smart_filter_counts

        assert fetch_smart_filter_counts() == {
            "Estate": 1,
            "NSFW": 1,
            "Passwords": 2,
            "Locked": 1,
        }

    def test_processing_queries(self):
        from src.ui import queries

        failures = queries.fetch_failures()
        assert failures.to_dict("records") == [
            {"step": "EstateAnalyzer", "error": "Bad 50% scan", "files": 1}
        ]
        steps = queries.fetch_step_counts().set_index("step")
        assert dict(steps.loc["EstateAnalyzer"]) == {
            "PENDING": 0,
            "IN_PROGRESS": 0,
            "COMPLETED": 3,
            "FAILED": 1,
            "RETRIES": 0,
        }


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("No text extracted (MIME: text/html)", "No text extracted"),
        ("Can't open: '/a/b.jpg'", "Can't open"),
        ("not an OLE2 file\nmore", "not an OLE2 file"),
        ("No /Root object!", "No /Root object!"),
        (None, "(no message)"),
    ],
)
def test_error_group(message, expected):
    from src.ui.queries import error_group

    assert error_group(message) == expected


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

    def test_empty_catalog(self):
        from streamlit.testing.v1 import AppTest

        at = AppTest.from_file("../app.py").run(timeout=10)
        assert not at.exception
        assert "The catalog is empty" in at.warning[0].value

        at.button(key="refresh").click().run(timeout=10)
        assert at.toast[0].value == "Showing the latest data"

    def test_filters_combine_and_clear(self):
        import asyncio

        import src.db.engine as db_engine
        from streamlit.testing.v1 import AppTest

        async def add_files():
            async with db_engine.async_session_maker() as session:
                session.add(Document(path="/a/one.pdf", status=DocumentStatus.FAILED))
                session.add(Document(path="/a/two.pdf"))
                await session.commit()

        asyncio.run(add_files())
        at = AppTest.from_file("../app.py").run(timeout=10)
        assert len(at.dataframe[0].value) == 2

        at.text_input(key="path").input("pdf")
        at.pills(key="status").set_value(["FAILED"]).run(timeout=10)
        assert list(at.dataframe[0].value["Name"]) == ["one.pdf"]

        at.text_input(key="search").input("nothing has this").run(timeout=10)
        assert "No files match" in at.warning[0].value

        at.button(key="clear_filters").click().run(timeout=10)
        assert not at.exception
        assert len(at.dataframe[0].value) == 2

        at.text_input(key="path").input("one").run(timeout=10)
        at.switch_page("app_pages/processing.py").run(timeout=10)
        assert [metric.value for metric in at.metric] == ["2", "0", "1", "0", "1"]

        # A click replaces the filters that were set before
        at.button(key="show_Estate").click().run(timeout=10)
        assert not at.exception
        assert at.pills(key="quick").value == ["Estate"]
        assert at.text_input(key="path").value == ""


def test_thumbnail_is_small_and_upright(tmp_path):
    from PIL import Image

    from src.ui.previews import load_thumbnail

    path = tmp_path / "wide.png"
    Image.new("RGB", (900, 300)).save(path)
    with Image.open(io.BytesIO(load_thumbnail(str(path)))) as thumbnail:
        assert thumbnail.size == (320, 320)

    svg = tmp_path / "icon.svg"
    svg.write_text("<!-- icon --><svg/>")
    assert load_thumbnail(str(svg)).startswith("data:image/svg+xml;base64,")
    assert load_thumbnail(str(tmp_path / "missing.png")) is None


def test_gallery_hides_flagged_images_until_asked(monkeypatch):
    import pandas as pd
    from streamlit.testing.v1 import AppTest

    from src.ui import gallery

    def script():
        import pandas as pd

        from src.ui.gallery import render_gallery
        from src.ui.queries import FileFilters

        files = pd.DataFrame({"id": [1, 2, 3], "Type": ["Image", "Image", "PDF"]})
        render_gallery(files, FileFilters(), 600)

    flagged = pd.DataFrame({"id": [2]})
    monkeypatch.setattr(gallery, "fetch_files", lambda _filters: (flagged, 1))
    monkeypatch.setattr(
        gallery, "fetch_paths", lambda ids: {i: f"/gone/{i}_a.jpg" for i in ids}
    )
    at = AppTest.from_function(script).run(timeout=10)
    assert [button.key for button in at.button] == ["open_1"]
    at.toggle(key="show_nsfw").set_value(True).run(timeout=10)
    assert [button.key for button in at.button] == ["open_1", "open_2"]
    at.button(key="open_2").click().run(timeout=10)
    assert not at.exception
    assert at.session_state.open_file == 2

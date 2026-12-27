"""The Files page: search and filters, the list of files, and the selected file."""

import hashlib

import streamlit as st

from src.core.analyzer_names import ANALYZER_NAMES
from src.db.models import DocumentStatus, TaskStatus
from src.ui.details import render_details
from src.ui.file_types import FILE_KINDS
from src.ui.gallery import render_gallery
from src.ui.queries import (
    MAX_CONTENT_MATCHES,
    SMART_FILTERS,
    FileFilters,
    fetch_document,
    fetch_document_status_counts,
    fetch_files,
)
from src.ui.status import DOCUMENT_STATUS_LABELS, TASK_STATUS_LABELS
from src.ui.toolbar import (
    MORE_FILTERS,
    clear_filters,
    refresh_button,
    select_clicked_row,
)

PANE_HEIGHT = 680


def filter_bar() -> FileFilters:
    """Draw the search box and filters, and return what they are set to."""
    with st.container(horizontal=True, vertical_alignment="center"):
        content = st.text_input(
            "Search file contents",
            key="search",
            type="search",
            placeholder="Search the text, summaries and descriptions of your files",
            label_visibility="collapsed",
            persist_state="session",
        )
        refresh_button()

    with st.container(horizontal=True, vertical_alignment="center"):
        smart = st.pills(
            "Quick filters",
            list(SMART_FILTERS),
            key="quick",
            selection_mode="multi",
            size="large",
            label_visibility="collapsed",
            help="Files the analysis flagged. Passwords: files that contain some. "
            "Locked: files that need a password to open, or may need one.",
            bind="query-params",
        )
        kinds = st.multiselect(
            "File type",
            FILE_KINDS,
            key="type",
            placeholder="All file types",
            label_visibility="collapsed",
            width=280,
            bind="query-params",
        )
        active = sum(bool(st.session_state.get(key)) for key in MORE_FILTERS)
        with st.popover(
            f"More filters ({active})" if active else "More filters",
            icon=":material/tune:",
            key="more_filters",
        ):
            path = st.text_input(
                "File name or folder contains",
                key="path",
                placeholder="For example report.pdf or /docs/",
                bind="query-params",
            )
            document_statuses = st.pills(
                "File status",
                [status.name for status in DocumentStatus],
                key="status",
                format_func=DOCUMENT_STATUS_LABELS.get,
                selection_mode="multi",
                help="Missing files were cataloged before but are no longer on disk.",
                bind="query-params",
            )
            task_statuses = st.pills(
                "Has an analysis step that is",
                [status.name for status in TaskStatus],
                key="task_status",
                format_func=TASK_STATUS_LABELS.get,
                selection_mode="multi",
                bind="query-params",
            )
            failed_task = st.selectbox(
                "Failed in",
                ANALYZER_NAMES,
                key="failed_task",
                index=None,
                placeholder="Any analysis step",
                bind="query-params",
            )
            error = st.text_input(
                "Error message contains", key="error", bind="query-params"
            )
        if active or content or smart or kinds:
            st.button(
                "Clear filters",
                key="clear_filters",
                icon=":material/close:",
                type="tertiary",
                on_click=clear_filters,
            )

    return FileFilters(
        content=content.strip(),
        path=path.strip(),
        kinds=tuple(kinds),
        smart=tuple(smart),
        document_statuses=tuple(document_statuses),
        task_statuses=tuple(task_statuses),
        failed_task=failed_task,
        error=error.strip(),
    )


def file_list(files) -> int | None:
    """Draw the list and return the ID of the selected file."""
    # The selection is a row number, so a different list of files needs a new key;
    # otherwise the same number would open another file.
    ids = files["id"].to_numpy()
    table_key = f"files_{hashlib.sha256(ids.tobytes()).hexdigest()}"
    # Drop the widget state of the previous result set, so session state does
    # not grow with every search or filter change.
    prev = st.session_state.get("_files_table_key")
    if prev and prev != table_key:
        st.session_state.pop(prev, None)
    st.session_state["_files_table_key"] = table_key
    if table_key not in st.session_state:
        # Keep the open file selected when it is also in the new list.
        rows = (ids == st.session_state.get("open_file", -1)).nonzero()[0]
        if len(rows):
            st.session_state[table_key] = {"selection": {"rows": [int(rows[0])]}}

    event = st.dataframe(
        files.drop(columns="id"),
        height=PANE_HEIGHT,
        hide_index=True,
        alt="Files that match the search and filters",
        column_config={
            "Name": st.column_config.TextColumn(width=230),
            "Status": st.column_config.TextColumn(
                width=70, help="Blank when the analysis is complete"
            ),
            "Type": st.column_config.TextColumn(width=90),
            "Modified": st.column_config.DateColumn(format="MMM D, YYYY", width=100),
            "Size": st.column_config.NumberColumn(format="bytes", width=75),
            "Folder": st.column_config.TextColumn(
                width=300, help="Inside the folder that holds the whole catalog"
            ),
        },
        key=table_key,
        on_select=lambda: select_clicked_row(table_key),
        selection_mode=["single-row", "single-cell"],
    )
    rows = event.selection.rows
    st.session_state.open_file = int(ids[rows[0]]) if rows else None
    return st.session_state.open_file


filters = filter_bar()

files, total = None, 0
try:
    with st.spinner("Loading files...", show_time=False):
        files, total = fetch_files(filters)
except Exception as e:  # noqa: BLE001 - show any database error instead of "no results"
    st.error(str(e), title="The search failed", icon=":material/error:")

if files is not None:
    catalog_size = sum(fetch_document_status_counts().values())
    order = "best match first" if filters.content else "last added first"
    with st.container(
        horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"
    ):
        if filters == FileFilters():
            st.markdown(f"**{total:,} files**, {order}", width="content")
        else:
            st.markdown(
                f"**{total:,} matches** of {catalog_size:,} files, {order}",
                width="content",
            )
        view = st.segmented_control(
            "View",
            ["List", "Gallery"],
            key="view",
            default="List",
            required=True,
            label_visibility="collapsed",
            bind="query-params",
        )
    if total > len(files):
        st.caption(
            f"Showing the best {MAX_CONTENT_MATCHES:,}. Add a filter or a longer phrase "
            "to narrow the search."
        )

    if files.empty and catalog_size:
        st.warning("No files match. Try a shorter phrase, or clear a filter.")
    elif files.empty:
        st.warning(
            "The catalog is empty. Scan a folder first: "
            "`python src/scanner.py /path/to/your/files`"
        )
    else:
        list_column, details_column = st.columns([11, 10])
        with list_column:
            if view == "Gallery":
                render_gallery(files, filters, PANE_HEIGHT)
                open_file = st.session_state.get("open_file")
            else:
                open_file = file_list(files)
        with details_column, st.container(border=True, height=PANE_HEIGHT):
            document = fetch_document(open_file) if open_file else None
            if document:
                render_details(document, filters.content)
            else:
                st.warning("Select a file to see what was found in it.")

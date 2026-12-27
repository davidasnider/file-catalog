"""The Processing page: what the catalog holds, analysis progress, and failures."""

import streamlit as st

from src.db.models import DocumentStatus
from src.ui.file_types import file_kind
from src.ui.queries import (
    fetch_document_status_counts,
    fetch_failures,
    fetch_mime_type_counts,
    fetch_smart_filter_counts,
    fetch_step_counts,
)
from src.ui.status import TASK_STATUS_LABELS
from src.ui.toolbar import refresh_button, show_files

with st.container(
    horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"
):
    st.title("Processing", anchor=False)
    refresh_button()

statuses = fetch_document_status_counts()
total = sum(statuses.values())
completed = statuses.get(DocumentStatus.COMPLETED, 0)
failed = statuses.get(DocumentStatus.FAILED, 0)
missing = statuses.get(DocumentStatus.NOT_PRESENT, 0)

with st.grid(5):
    st.metric("Files", f"{total:,}", border=True)
    st.metric(
        "Completed", f"{completed:,}", help="Every analysis step finished", border=True
    )
    st.metric(
        "Failed", f"{failed:,}", help="At least one step gave up on them", border=True
    )
    st.metric(
        "Missing",
        f"{missing:,}",
        help="Cataloged before, but no longer on disk",
        border=True,
    )
    st.metric(
        "In progress",
        f"{total - completed - failed - missing:,}",
        help="Waiting, or being analyzed now",
        border=True,
    )

if not total:
    st.warning(
        "The catalog is empty. Scan a folder first: "
        "`python src/scanner.py /path/to/your/files`"
    )
    st.stop()

failures_column, contents_column = st.columns([3, 2], gap="medium")

with failures_column:
    st.subheader("Failures", anchor=False)
    st.caption("Click a row to see the files.")
    with st.skeleton(height=390):
        failures = fetch_failures()
        if failures.empty:
            st.warning("No analysis step has failed.", icon=":material/check:")
        else:
            event = st.dataframe(
                failures,
                height=390,
                hide_index=True,
                alt="Failed analysis steps, grouped by error",
                column_config={
                    "step": st.column_config.TextColumn("Step", width="small"),
                    "error": st.column_config.TextColumn("Error", width="large"),
                    "files": st.column_config.NumberColumn(
                        "Files", format="localized", width="small"
                    ),
                },
                key="failures",
                on_select="rerun",
                selection_mode=["single-row", "single-cell"],
            )
            rows = event.selection.rows or [
                row for row, _column in event.selection.cells
            ]
            if rows:
                failure = failures.iloc[rows[0]]
                show_files(failed_task=failure["step"], error=failure["error"])

with contents_column:
    st.subheader("In the catalog", anchor=False)
    st.caption("Click a type or label to see the files.")
    with st.skeleton(height=390):
        kinds: dict[str, int] = {}
        for mime_type, count in fetch_mime_type_counts().items():
            kind = file_kind(mime_type)
            kinds[kind] = kinds.get(kind, 0) + count
        with st.container(height=390, border=False):
            st.markdown("**Flagged by the analysis**")
            with st.container(horizontal=True, gap="xsmall"):
                for name, count in fetch_smart_filter_counts().items():
                    if st.button(f"{name} · {count:,}", key=f"show_{name}"):
                        show_files(quick=[name])
            st.markdown("**File types**")
            with st.container(horizontal=True, gap="xsmall"):
                for kind, count in sorted(kinds.items(), key=lambda item: -item[1]):
                    if st.button(f"{kind} · {count:,}", key=f"show_{kind}"):
                        show_files(type=[kind])

with st.expander("Progress of each analysis step", on_change="rerun") as steps:
    if steps.open:
        st.dataframe(
            fetch_step_counts(),
            hide_index=True,
            alt="Number of files per analysis step and status",
            column_config={
                "step": "Step",
                **{
                    status: st.column_config.NumberColumn(label, format="localized")
                    for status, label in TASK_STATUS_LABELS.items()
                },
            },
        )

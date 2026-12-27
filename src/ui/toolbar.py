"""Controls shared by the dashboard's pages."""

import streamlit as st

# Session State keys of the filters. All but the search text are kept in the page address,
# so a filtered list can be bookmarked. The text stays out of the browser's history.
MORE_FILTERS = {
    "path": "",
    "status": [],
    "task_status": [],
    "failed_task": None,
    "error": "",
}
ALL_FILTERS = {"search": "", "quick": [], "type": [], **MORE_FILTERS}


def clear_filters() -> None:
    for key, empty in ALL_FILTERS.items():
        st.session_state[key] = empty


def show_files(**filters) -> None:
    """Open the Files page with only these filters set."""
    clear_filters()
    # The filters read their values from the page address. Empty ones must be left out.
    st.switch_page(
        "app_pages/files.py",
        query_params={key: value for key, value in filters.items() if value},
    )


def _refresh() -> None:
    st.cache_data.clear()
    st.toast("Showing the latest data", icon=":material/check:")


def refresh_button() -> None:
    """Button that reloads everything from the database."""
    st.button(
        "Refresh",
        key="refresh",
        icon=":material/refresh:",
        help="Reload everything from the database",
        on_click=_refresh,
    )


def select_clicked_row(table_key: str) -> None:
    """Turn a click on any cell into a selection of its whole row."""
    cells = st.session_state[table_key].selection.cells
    if cells:
        row_index, _column = cells[0]
        # Dropping the cell also keeps an older row from staying selected instead.
        st.session_state[table_key] = {"selection": {"rows": [row_index]}}

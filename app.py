"""Entry point of the dashboard. Run it with `streamlit run app.py`."""

import streamlit as st
from setproctitle import setproctitle

setproctitle("file-catalog dashboard")

page = st.navigation(
    [
        st.Page(
            "app_pages/files.py",
            title="Files",
            icon=":material/folder_open:",
            default=True,
            help="Search and filter every cataloged file, and see what was found in it.",
        ),
        st.Page(
            "app_pages/processing.py",
            title="Processing",
            icon=":material/monitoring:",
            help="What the catalog holds, how far the analysis is, and what failed.",
        ),
    ],
    position="top",
)
st.set_page_config(
    page_title=f"{page.title} · File catalog",
    page_icon=":material/folder_open:",
    layout="wide",
)
page.run()

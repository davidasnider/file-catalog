"""The Gallery view of the Files page."""

import os

import pandas as pd
import streamlit as st

from src.ui.previews import load_thumbnail
from src.ui.queries import FileFilters, fetch_files, fetch_paths
from src.ui.snippets import plain

PAGE_SIZE = 24


def _open_file(document_id: int) -> None:
    st.session_state.open_file = document_id


def render_gallery(files: pd.DataFrame, filters: FileFilters, height: int) -> None:
    """Show the images in a list of files. A click opens one in the details."""
    images = files[files["Type"] == "Image"]
    if "NSFW" not in filters.smart:
        flagged = fetch_files(FileFilters(smart=("NSFW",)))[0]["id"]
        is_flagged = images["id"].isin(flagged)
        if hidden := int(is_flagged.sum()):
            show = st.toggle(
                f"Show {hidden:,} flagged as NSFW",
                key="show_nsfw",
                help="Images the analysis could not rate are always shown.",
            )
            if not show:
                images = images[~is_flagged]

    with st.container(border=True, height=height):
        if images.empty:
            st.warning("There are no images in this list. Try another filter.")
            return
        pages = -(-len(images) // PAGE_SIZE)
        # A shorter list can have fewer pages than the one that was open before
        if st.session_state.get("gallery_page", 1) > pages:
            st.session_state.gallery_page = 1
        page = st.pagination(pages, key="gallery_page") if pages > 1 else 1
        shown = images["id"].iloc[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
        paths = fetch_paths(tuple(int(document_id) for document_id in shown))
        with st.grid("auto", min_column_width=130, gap="small") as grid:
            for document_id in shown:
                path = paths.get(document_id)
                if not path:
                    continue
                name = os.path.basename(path)
                with grid.cell():
                    if thumbnail := load_thumbnail(path):
                        st.image(thumbnail, width="stretch", alt=name)
                    else:
                        st.caption(":material/broken_image: No preview")
                    st.button(
                        plain(name),
                        key=f"open_{document_id}",
                        type="tertiary",
                        width="stretch",
                        wrap=False,
                        on_click=_open_file,
                        args=(int(document_id),),
                    )

"""Previews of files on disk, which may be missing, damaged or very large."""

import base64
import io
import os

import streamlit as st
from PIL import Image, ImageOps

from src.ui.media import load_playable

# Formats every browser shows. Others, and very large pictures, are converted first.
WEB_FORMATS = {"JPEG", "PNG", "GIF", "WEBP"}
MAX_PIXELS = 16_000_000
MAX_SIDE = 2000
THUMBNAIL_SIDE = 320
MAX_SVG_BYTES = 5_000_000
# The players hold the whole file in memory.
MAX_PLAYER_BYTES = 200_000_000


@st.cache_data(ttl=600, max_entries=50, show_spinner=False)
def load_picture(path: str) -> str | bytes | None:
    """Return a path or image data for st.image, or None if the file can't be shown."""
    # Damaged files raise many kinds of errors, and none of them should break the page.
    try:
        if path.lower().endswith(".svg"):
            return _load_svg(path)
        with Image.open(path) as image:
            is_small = image.width * image.height <= MAX_PIXELS
            if image.format in WEB_FORMATS and is_small:
                # Opening only parses the header. A second open that decodes every
                # pixel catches files whose data is truncated or corrupt.
                with Image.open(path) as check:
                    check.load()
                return path
            image.draft("RGB", (MAX_SIDE, MAX_SIDE))
            image.thumbnail((MAX_SIDE, MAX_SIDE))
            return _to_jpeg(image)
    except Exception:  # noqa: BLE001
        return None


@st.cache_data(ttl=3600, max_entries=1000, show_spinner=False)
def load_thumbnail(path: str) -> str | bytes | None:
    """Return a small square picture, or None if the file can't be shown."""
    side = THUMBNAIL_SIDE
    try:
        if path.lower().endswith(".svg"):
            return _load_svg(path)
        with Image.open(path) as image:
            image.draft("RGB", (side * 2, side * 2))
            upright = ImageOps.exif_transpose(image)
            return _to_jpeg(ImageOps.fit(upright.convert("RGB"), (side, side)))
    except Exception:  # noqa: BLE001
        return None


def _load_svg(path: str) -> str | None:
    """Return a data URL. Browsers don't run scripts in a picture that is shown this way."""
    with open(path, "rb") as file:
        content = file.read(MAX_SVG_BYTES + 1)
    if b"<svg" not in content or len(content) > MAX_SVG_BYTES:
        return None
    return f"data:image/svg+xml;base64,{base64.b64encode(content).decode()}"


def _to_jpeg(image: Image.Image) -> bytes:
    data = io.BytesIO()
    image.convert("RGB").save(data, "JPEG", quality=85)
    return data.getvalue()


def render_preview(path: str, mime_type: str | None) -> None:
    """Show a picture, PDF, recording or video. Other files have no preview."""
    kind = "pdf" if mime_type == "application/pdf" else (mime_type or "").split("/")[0]
    if kind not in ("image", "pdf", "audio", "video"):
        return
    name = os.path.basename(path)
    if not os.path.exists(path):
        st.warning(
            "The file is not on disk. It may have been moved or deleted.",
            icon=":material/image_not_supported:",
        )
    elif kind == "image":
        if picture := load_picture(path):
            st.image(picture, alt=f"Preview of {name}")
        else:
            st.warning(
                "This image can't be shown. It may be damaged, or in a format that has "
                "no preview.",
                icon=":material/broken_image:",
            )
    elif os.path.getsize(path) > MAX_PLAYER_BYTES:
        st.warning("This file is too large to preview.", icon=":material/warning:")
    else:
        label = {
            "pdf": "Show the PDF",
            "audio": "Play the recording",
            "video": "Play the video",
        }[kind]
        # Read the file only when it is asked for
        with st.expander(
            label,
            icon=":material/visibility:",
            key=f"open_{kind}_{path}",
            on_change="rerun",
        ) as preview:
            if preview.open and kind == "pdf":
                st.pdf(path, height=560, alt=f"Pages of {name}")
            elif preview.open:
                _render_player(path, kind, mime_type, name)


def _render_player(path: str, kind: str, mime_type: str | None, name: str) -> None:
    media = load_playable(path)
    if media is None:
        st.warning(
            "This file can't be played. It may be damaged, copy-protected or empty.",
            icon=":material/warning:",
        )
        return
    # A video in a QuickTime file plays as MP4 in every browser. A copy is always MP4.
    is_copy = isinstance(media, bytes)
    if kind == "video":
        st.video(media, format="video/mp4", alt=f"Video {name}")
    else:
        format_ = "audio/mp4" if is_copy else mime_type or "audio/mpeg"
        st.audio(media, format=format_, alt=f"Recording {name}")
    if is_copy:
        st.caption("Converted for playback. The original file is unchanged.")

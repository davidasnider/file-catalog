"""Open pictures, including formats and damaged files that Pillow can't read."""

import io
import logging
import os
import re
import struct
from itertools import islice

from PIL import Image

logger = logging.getLogger(__name__)

PSD_SIGNATURE = b"8BPS"
JPEG_SIGNATURE = b"\xff\xd8\xff"
CANON_RAW_SIGNATURE = b"HEAPCCDR"  # Starts at byte 6
PICT_VERSION_2 = b"\x00\x11\x02\xff"  # Starts at byte 522, after an empty header
EMF_SIGNATURE = b" EMF"  # Starts at byte 40
EMF_BITMAP = 81  # The record that draws a bitmap
SVG_SIDE = 1024
# The other readers hold the whole file in memory
MAX_BYTES = 256 * 1024 * 1024
MAX_PREVIEWS = 50


def load_image(path: str) -> Image.Image:
    """Return the decoded picture, or raise Pillow's error if nothing can read the file."""
    try:
        with Image.open(path) as image:
            # Decode now, because a damaged file often fails only here
            image.load()
            return image.copy()
    except Image.DecompressionBombError:
        raise
    except Exception as error:
        try:
            picture = _load_other(path)
        except Exception as e:
            logger.warning(f"No other reader could open {path}: {e}")
            picture = None
        if picture is None:
            raise error
        return picture


def _load_other(path: str) -> Image.Image | None:
    if os.path.getsize(path) > MAX_BYTES:
        return None
    with open(path, "rb") as file:
        data = file.read()
    if b"<svg" in data[:4096]:
        return _draw_svg(data)
    if data.startswith(PSD_SIGNATURE) or data[522:526] == PICT_VERSION_2:
        return _decode_frame(data)
    if data.startswith(JPEG_SIGNATURE):
        try:
            return _decode_frame(data)
        except Exception:
            return _largest_embedded_jpeg(data)
    if data[40:44] == EMF_SIGNATURE:
        return _largest_emf_bitmap(data)
    if data[6:14] == CANON_RAW_SIGNATURE:
        return _largest_embedded_jpeg(data)
    return None


def _draw_svg(data: bytes) -> Image.Image:
    import resvg_py

    text = data.decode("utf-8", errors="replace")
    # The drawing keeps its shape and fits inside these limits
    png = resvg_py.svg_to_bytes(svg_string=text, width=SVG_SIDE, height=SVG_SIDE)
    with Image.open(io.BytesIO(bytes(png))) as image:
        drawing = image.convert("RGBA")
    for background in ("white", "gray"):
        picture = Image.new("RGB", drawing.size, background)
        picture.paste(drawing, mask=drawing)
        # A white drawing can't be seen on white. An empty one has no box.
        if picture.getcolors(1) is None or not drawing.getbbox():
            break
    return picture


def _decode_frame(data: bytes) -> Image.Image:
    import av

    # Pass the data, not the path: FFmpeg treats a % in a path as a pattern
    with av.open(io.BytesIO(data)) as container:
        return next(container.decode(video=0)).to_image()


def _largest_embedded_jpeg(data: bytes) -> Image.Image | None:
    """Return the biggest complete JPEG inside a file, such as a camera's preview."""
    largest = None
    # Each try copies the rest of the file, so limit how many there are
    for match in islice(re.finditer(re.escape(JPEG_SIGNATURE), data), MAX_PREVIEWS):
        try:
            with Image.open(io.BytesIO(data[match.start() :])) as image:
                if (
                    largest
                    and image.width * image.height <= largest.width * largest.height
                ):
                    continue
                image.load()
                largest = image.copy()
        except Exception:  # noqa: BLE001
            continue  # Not a picture, or an incomplete one
    return largest


def _largest_emf_bitmap(data: bytes) -> Image.Image | None:
    """Return the biggest bitmap in a Windows metafile, such as a pasted screenshot."""
    largest = None
    at = 0
    while at + 8 <= len(data):
        kind, size = struct.unpack_from("<II", data, at)
        if size < 8:
            break
        if kind == EMF_BITMAP and at + 64 <= len(data):
            header, header_size, bits, bits_size = struct.unpack_from(
                "<4I", data, at + 48
            )
            info = data[at + header : at + header + header_size]
            pixels = data[at + bits : at + bits + bits_size]
            start = 14 + len(info)
            file_header = struct.pack("<2sIII", b"BM", start + len(pixels), 0, start)
            try:
                with Image.open(io.BytesIO(file_header + info + pixels)) as image:
                    if (
                        not largest
                        or image.width * image.height > largest.width * largest.height
                    ):
                        image.load()
                        largest = image.copy()
            except Exception as e:
                logger.warning(f"Skipping a bitmap in a metafile: {e}")
        at += size
    return largest

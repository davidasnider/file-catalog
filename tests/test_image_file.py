import io
import struct

import pytest
from PIL import Image

from src.core.file_type import correct_mime_type, detect_file_type
from src.core.image_file import SVG_SIDE, load_image
from src.llm.vision_utils import widen_thin_image


def _jpeg(size: tuple[int, int], color: str = "red") -> bytes:
    data = io.BytesIO()
    Image.new("RGB", size, color).save(data, "JPEG")
    return data.getvalue()


def _svg(width: int, height: int, fill: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}">'
        f'<rect width="{width / 2}" height="{height}" fill="{fill}"/></svg>'
    ).encode()


def _load(tmp_path, name: str, data: bytes) -> Image.Image:
    path = tmp_path / name
    path.write_bytes(data)
    return load_image(str(path))


@pytest.mark.parametrize(
    ("fill", "expected"),
    [("red", {(255, 0, 0), (255, 255, 255)}), ("white", {(255,) * 3, (128,) * 3})],
)
def test_svg_drawing_stands_out_from_its_background(tmp_path, fill, expected):
    image = _load(tmp_path, "a.svg", _svg(20, 10, fill))
    assert image.size == (SVG_SIDE, SVG_SIDE // 2)
    assert {color for _, color in image.getcolors()} == expected


def test_tall_svg_stays_small(tmp_path):
    assert max(_load(tmp_path, "a.svg", _svg(2, 50000, "red")).size) == SVG_SIDE


def test_photoshop_file_with_16_bit_colors(tmp_path):
    header = struct.pack(">4sH6xHIIHH", b"8BPS", 1, 3, 4, 6, 16, 3)
    pixels = b"\xff\xff" * 24 + b"\0\0" * 48
    image = _load(tmp_path, "a.psd", header + bytes(12) + b"\0\0" + pixels)
    assert image.size == (6, 4)
    assert image.convert("RGB").getpixel((0, 0)) == (255, 0, 0)


def test_truncated_jpeg_keeps_its_size(tmp_path):
    data = io.BytesIO()
    Image.effect_noise((200, 200), 80).save(data, "JPEG")
    full = data.getvalue()
    assert _load(tmp_path, "a%d.jpg", full[: len(full) // 2]).size == (200, 200)


def test_canon_raw_uses_its_largest_preview(tmp_path):
    header = b"II\x1a\0\0\0HEAPCCDR"
    data = header + _jpeg((16, 16)) + b"\xff\xd8\xff bad" + _jpeg((64, 48))
    assert _load(tmp_path, "a.crw", data + _jpeg((32, 32))).size == (64, 48)


def test_metafile_uses_its_largest_bitmap(tmp_path):
    records = struct.pack("<II", 1, 88).ljust(40, b"\0") + b" EMF".ljust(48, b"\0")
    for size, color in ((2, "blue"), (6, "red")):
        data = io.BytesIO()
        Image.new("RGB", (size, size), color).save(data, "BMP")
        info, pixels = data.getvalue()[14:54], data.getvalue()[54:]
        offsets = struct.pack("<4I", 80, len(info), 80 + len(info), len(pixels))
        body = bytes(40) + offsets + bytes(16) + info + pixels
        records += struct.pack("<II", 81, 8 + len(body)) + body
    image = _load(tmp_path, "a.emf", records)
    assert image.size == (6, 6)
    assert image.getpixel((0, 0)) == (255, 0, 0)


def test_unreadable_file_raises_the_first_error(tmp_path):
    with pytest.raises(Image.UnidentifiedImageError):
        _load(tmp_path, "a.jpg", b"\xff\xd8\xff not a picture")


def test_huge_file_is_not_read_into_memory(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.image_file.MAX_BYTES", 10)
    with pytest.raises(Image.UnidentifiedImageError):
        _load(tmp_path, "a.svg", _svg(20, 10, "red"))


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        ((800, 1), (800, 8)),
        ((6, 1400), (14, 1400)),
        ((300, 200), (300, 200)),
        ((1, 60000), (100, 10000)),
    ],
)
def test_thin_images_are_widened(size, expected):
    assert widen_thin_image(Image.new("RGB", size), 1_000_000).size == expected


@pytest.mark.parametrize("extension", ["png", "doc"])
def test_text_with_a_wrong_extension_is_text(tmp_path, extension):
    fake, real = tmp_path / f"fake.{extension}", tmp_path / "real.png"
    fake.write_text("show(" + "1, " * 50 + "2)")
    Image.new("RGB", (4, 4)).save(real)
    assert detect_file_type(str(fake)) == "text/plain"
    assert correct_mime_type(str(real), "image/png") == "image/png"

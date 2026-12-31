import io
import struct
import zipfile
import zlib

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.modes import ECB

from src.core import legacy_text
from src.core.legacy_text import ITUNES_KEY, read_legacy_file
from src.plugins.text_extractor import TextExtractorPlugin


def sticky_notes() -> bytes:
    def note(title: bytes, body: bytes) -> bytes:
        rtf = rb"{\rtf1\ansi\ansicpg0 " + body + b"}"
        head = b"\xfe\xff\xff\xff".ljust(41, b"\0")
        sizes = struct.pack("<II", len(title), len(rtf))
        return head + sizes + bytes(8) + title + rtf + bytes(65)

    return b"BSNW" + note(b"To do", rb"Don\'92t forget") + note(b"Shop", b"Milk")


def itunes_library(compress: bool = True, limit: int = 0) -> bytes:
    def record(tag: bytes, order: str, field: int, encoding: int, text: bytes):
        sizes = struct.pack(order + "III", 24, 40 + len(text), field)
        return tag + sizes + bytes(8) + struct.pack(order + "IIQ", encoding, len(text), 0) + text  # fmt: skip

    body = b"".join(
        (
            record(b"hohm", ">", 2, 1, "Señor".encode("utf-16-be")),
            record(b"mhoh", "<", 4, 1, "Björk".encode("utf-16-le")),
            record(b"mhoh", "<", 4, 1, "Björk".encode("utf-16-le")),
            record(b"mhoh", "<", 3, 3, b"Caf\xe9"),
            record(b"mhoh", "<", 11, 2, b"file://private"),
        )
    )
    if compress:
        body = zlib.compress(body)
    size = limit or len(body) - len(body) % 16
    encryptor = Cipher(algorithms.AES(ITUNES_KEY), ECB()).encryptor()
    header = (b"hdfm" + struct.pack(">I", 144)).ljust(92, b"\0")
    header += struct.pack(">I", limit).ljust(52, b"\0")
    return header + encryptor.update(body[:size]) + body[size:]


def keyboard_macros() -> bytes:
    macro = (b"\x05Hello".ljust(95, b"\0") + b"Dear Sir\0old text").ljust(5207, b"\0")
    return b"KE".ljust(18, b"\0") + macro


def eudora_index() -> bytes:
    fields = (b"09:15 AM 1/2/2003", 32), (b"Ann", 64), (b"Lunch", 64)
    text = b"".join(value.ljust(size, b"\0") for value, size in fields)
    return b"1\0".ljust(104, b"\0") + (bytes(18) + text).ljust(218, b"\0")


def movie_catalog() -> bytes:
    picture = b"\xff\xd8\xff" + struct.pack("<I", 5) + b"noise"
    values = (b"Matrix, The", b"", b"1999 film", b".jpg", picture, b"BMX race")
    strings = b"".join(struct.pack("<I", len(value)) + value for value in values)
    return b" AMC_3.5 Ant Movie Catalog".ljust(65, b"\0") + bytes(7) + strings


def family_tree(backup: bool = False) -> bytes:
    texts = (b"Ann /Caf\xe9/", b"ADDR", b"Ann /Caf\xe9/", b"/Salem, Ohio|//", b"a\1 b")
    records = b"".join(
        struct.pack("<HHHHH", 8, len(text) + 11, 0, 1, 0) + text + b"\0"
        for text in texts
    )
    data = b"\x04\0\x03\0" + bytes(60) + records
    if not backup:
        return data
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("tree.FTM", data)
    return file.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("a.nwn", sticky_notes(), "To do\nDon’t forget\n\nShop\nMilk"),
        ("a.ITL", itunes_library(), "Señor\nBjörk\nCafé"),
        ("a.tmp", itunes_library(compress=False), "Señor\nBjörk\nCafé"),
        ("a.itl", itunes_library(limit=32), "Señor\nBjörk\nCafé"),
        ("a.~kex", keyboard_macros(), "Hello\nDear Sir"),
        ("a.001", eudora_index(), "09:15 AM 1/2/2003 Ann Lunch"),
        ("a.bak", movie_catalog(), "Matrix, The\n1999 film\nBMX race"),
        ("a.ftm", family_tree(), "Ann Café\nSalem, Ohio"),
        ("a.ftmb", family_tree(backup=True), "Ann Café\nSalem, Ohio"),
    ],
)
async def test_reads_format(tmp_path, name, data, expected):
    path = tmp_path / name
    path.write_bytes(data)
    result = await TextExtractorPlugin().analyze(
        str(path), "application/octet-stream", {}
    )
    assert result["text"] == expected


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.bak", b"Some other backup"),
        ("a.tmp", b""),
        ("a.toc", b"1\0 not a Eudora index"),
        ("a.002", b"MDMP" + bytes(318)),
    ],
)
async def test_other_content_has_nothing_to_read(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    result = await TextExtractorPlugin().analyze(
        str(path), "application/octet-stream", {}
    )
    assert result["text"] == ""


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.itl", b"hdfm"),
        ("a.itl", itunes_library()[:90]),
        ("a.amc", eudora_index()),
    ],
)
async def test_damaged_file_still_fails(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    with pytest.raises(ValueError, match="No text extracted"):
        await TextExtractorPlugin().analyze(str(path), "application/octet-stream", {})


def test_oversized_family_tree_is_not_read(tmp_path, monkeypatch):
    # The file is never loaded into memory when it exceeds the limit.
    monkeypatch.setattr(legacy_text, "MAX_FAMILY_TREE_BYTES", 32)
    path = tmp_path / "a.ftm"
    path.write_bytes(family_tree())
    assert read_legacy_file(str(path)) == ""


def test_oversized_family_tree_backup_is_not_read(tmp_path, monkeypatch):
    # The backup is never loaded into memory when it exceeds the limit.
    monkeypatch.setattr(legacy_text, "MAX_FAMILY_TREE_BYTES", 32)
    path = tmp_path / "a.ftmb"
    path.write_bytes(family_tree(backup=True))
    assert read_legacy_file(str(path)) == ""


def test_oversized_family_tree_member_is_not_read(monkeypatch):
    monkeypatch.setattr(legacy_text, "MAX_FAMILY_TREE_BYTES", 32)
    assert legacy_text._read_family_tree(family_tree()) == ""

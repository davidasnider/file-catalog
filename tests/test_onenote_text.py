import struct

import pytest

from src.core.onenote_text import ONENOTE_MIME
from src.plugins.text_extractor import TextExtractorPlugin

RICH_TEXT, PLAIN_TEXT, NUMBER = 0x1C001C22, 0x1C001C40, 0x14001C00
CHILD_LIST, OBJECT = 2, 1
LAST = (1 << 64) - 1


def object_data(*properties: tuple[int, bytes]) -> bytes:
    """An object with an empty list of references, then its property set."""
    ids = b"".join(struct.pack("<I", prop) for prop, _ in properties)
    values = b"".join(
        value if prop == NUMBER else struct.pack("<I", len(value)) + value
        for prop, value in properties
    )
    return struct.pack("<IH", 1 << 31, len(properties)) + ids + values


def section(*objects: bytes, node: int = 0xA4) -> bytes:
    """A section whose first list points to a list split into one fragment per object."""

    def fragment(kind: int, points_to: int, target: tuple, following: tuple) -> bytes:
        head = kind | 16 << 10 | points_to << 27
        entry = struct.pack("<IQI", head, *target)
        return bytes(16) + entry + struct.pack("<QI", *following) + bytes(8)

    size = len(fragment(0, 0, (0, 0), (0, 0)))
    first = 1024 + size
    at = first + size * len(objects)
    data = b""
    for number, content in enumerate(objects, 1):
        following = (
            (first + size * number, size) if number < len(objects) else (LAST, 0)
        )
        data += fragment(node, OBJECT, (at, len(content)), following)
        at += len(content)
    header = bytes.fromhex("e4525c7b").ljust(172, b"\0") + struct.pack(
        "<QI", 1024, size
    )
    root = fragment(0x10, CHILD_LIST, (first, size), (LAST, 0))
    return header.ljust(1024, b"\0") + root + data + b"".join(objects)


async def read(tmp_path, data: bytes) -> str:
    path = tmp_path / "notes.one"
    path.write_bytes(data)
    return (await TextExtractorPlugin().analyze(str(path), ONENOTE_MIME, {}))["text"]


async def test_reads_each_text_once(tmp_path):
    note = object_data((NUMBER, bytes(4)), (RICH_TEXT, "Café\0".encode("utf-16-le")))
    binary = object_data((PLAIN_TEXT, b"\x01\x02picture"))
    plain = object_data((PLAIN_TEXT, b"Second note"))
    damaged = struct.pack("<I", 0xFFFFFF)
    data = section(note, binary, note, damaged, plain)
    assert await read(tmp_path, data) == "Café\nSecond note"


async def test_reads_by_extension_when_mime_is_unknown(tmp_path):
    # libmagic often reports .one files as application/octet-stream.
    note = object_data((NUMBER, bytes(4)), (RICH_TEXT, "Café\0".encode("utf-16-le")))
    path = tmp_path / "notes.one"
    path.write_bytes(section(note))
    result = await TextExtractorPlugin().analyze(
        str(path), "application/octet-stream", {}
    )
    assert result["text"] == "Café"


def deep_chain(note: bytes, depth: int = 2000) -> bytes:
    """A section with one text, then a chain of nested lists deeper than the stack."""

    size, first = 52, 1024

    def body(head: int, target: tuple, following: tuple) -> bytes:
        return (
            bytes(16)
            + struct.pack("<IQI", head, *target)
            + struct.pack("<QI", *following)
            + bytes(8)
        )

    object_head = 0xA4 | 16 << 10 | OBJECT << 27
    data = body(object_head, (first + size * depth, len(note)), (first + size, size))
    for i in range(1, depth):
        target = (first + size * (i + 1), size) if i < depth - 1 else (0, 0)
        data += body(0x10 | 16 << 10 | CHILD_LIST << 27, target, (LAST, 0))
    data += note
    header = bytes.fromhex("e4525c7b").ljust(172, b"\0") + struct.pack(
        "<QI", first, size
    )
    return header.ljust(1024, b"\0") + data


async def test_deep_damaged_list_keeps_text_found_before_it(tmp_path):
    # A RecursionError loses only the damaged list, not the text read so far.
    note = object_data((RICH_TEXT, "Café\0".encode("utf-16-le")))
    assert await read(tmp_path, deep_chain(note)) == "Café"


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (section(b"", node=0x7C), "password"),
        (section(object_data()), "No text extracted"),
        (section(object_data())[:600], "No text extracted"),
    ],
)
async def test_unread_section_fails(tmp_path, data, reason):
    with pytest.raises(ValueError, match=reason):
        await read(tmp_path, data)

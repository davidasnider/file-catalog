import struct
import zlib

import pytest

from src.core import dbase_text
from src.plugins.text_extractor import TextExtractorPlugin

ID = ("ASSET_ID", "B", 8)
TS = ("TS", "7", 8)


def write_table(path, columns, rows, version=0x31):
    """Write a table. A row that starts with None is deleted."""
    header = b""
    for name, kind, size in columns:
        header += struct.pack(
            "<11sc4xH14x", name.encode(), kind.encode(), size
        )  # Two-byte size
    start = 32 + len(header) + 1
    width = 1 + sum(size for *_, size in columns)
    data = struct.pack("<B3xIHH20x", version, len(rows), start, width) + header + b"\r"
    for row in rows:
        deleted = row[0] is None
        data += b"*" if deleted else b" "
        for value, (*_, size) in zip(row[deleted:], columns, strict=True):
            data += (
                value.ljust(size, b" ")
                if isinstance(value, bytes)
                else (value.to_bytes(size, "little"))
            )
    path.write_bytes(data)


def write_memos(path, *memos):
    """Write one memo in each 512-byte block, starting at block 1."""
    data = struct.pack(">IHH", 0, 0, 512).ljust(512, b"\0")
    for kind, memo in memos:
        data += (struct.pack(">II", kind, len(memo)) + memo).ljust(512, b"\0")
    path.write_bytes(data)


async def extract(path, mime_type="application/octet-stream"):
    return (await TextExtractorPlugin().analyze(str(path), mime_type, {}))["text"]


@pytest.fixture
def catalog(tmp_path):
    long_name = b"beach " * 50 + b"\xc3\xa9.jpg"
    write_table(
        tmp_path / "Asset.dbf",
        [("NAME", "C", 780), ("CAPTION", "M", 4), ID, TS],
        [
            (long_name, 1, 1, 0),
            (b"b.jpg", 2, 2, 0),
            (b"c.jpg", 2, 3, 0),
            (b"c.jpg", 0, 4, 0),
            (None, b"gone.jpg", 3, 5, 0),
        ],
    )
    text = b"Caf\xe9 at night"
    write_memos(
        tmp_path / "Asset.fpt",
        (1, b"Sunset"),
        (3, struct.pack("<I", len(text)) + zlib.compress(text)),
        (1, b"Deleted caption"),
    )
    return tmp_path


async def test_long_names_are_whole_and_deleted_rows_are_skipped(catalog):
    assert await extract(catalog / "Asset.dbf") == f"{'beach ' * 50}é.jpg\nb.jpg\nc.jpg"


async def test_captions_are_joined_to_file_names(catalog):
    text = await extract(catalog / "Asset.fpt", "application/x-adobe-aco")
    assert text == f"{'beach ' * 50}é.jpg: Sunset\nb.jpg, c.jpg: Café at night"


async def test_iptc_text_takes_file_names_from_the_asset_table(catalog):
    columns = [("COL00365", "M", 4), ID, TS]
    write_table(catalog / "assetiptc.dbf", columns, [(1, 3, 0), (9, 2, 0)])
    write_memos(catalog / "assetiptc.fpt", (1, b"Grandma's house"))
    assert await extract(catalog / "assetiptc.fpt") == "c.jpg: Grandma's house"


async def test_plain_dbase_table_is_read_by_row(tmp_path):
    columns = [("ADDRESS", "C", 20), ("VISITS", "N", 6), ("TITLE", "C", 20)]
    write_table(tmp_path / "list.dbf", columns, [(b"a.com", b"3", b"News")], 0x03)
    assert await extract(tmp_path / "list.dbf", "application/x-dbf") == "a.com | News"


@pytest.mark.parametrize(
    "name", ["ftswordtable.dbf", "asset.dbf", "asset.fpt", "a.aco"]
)
async def test_other_files_still_fail(tmp_path, name):
    # The asset table lacks the column that every ACDSee table has.
    path = tmp_path / name
    write_table(path, [("NAME", "C", 20)], [(b"word",)])
    with pytest.raises(ValueError, match="No text extracted"):
        await extract(path, "application/x-adobe-aco")


def test_long_text_is_cut_with_a_notice(catalog, monkeypatch):
    monkeypatch.setattr(dbase_text, "MAX_CHARS", 10)
    text = dbase_text.read_dbase(str(catalog / "Asset.dbf"))
    assert text == f"beach beac\n{dbase_text.CUT_NOTICE}"

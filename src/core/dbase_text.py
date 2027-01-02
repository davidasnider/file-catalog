"""Reader for dBASE tables (.dbf) and FoxPro memo files (.fpt), mainly from ACDSee photo catalogs."""

import struct
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

from src.core.file_text import decode_text

DBASE_EXTENSIONS = (".dbf", ".fpt")
# The other ACDSee tables hold links, camera data, or an index of the words in these.
ACDSEE_TABLES = {"asset", "assetiptc", "category", "folder"}
DBASE3_VERSION = 0x03
FOXPRO_VERSION = 0x31
BINARY_FLAG = 4
PLAIN_MEMO = 1
COMPRESSED_MEMO = 3
MAX_CHARS = 1_000_000
CUT_NOTICE = "[Text was cut here because the table is too large.]"


class Table(NamedTuple):
    path: Path
    row_count: int
    start: int
    width: int
    columns: dict[str, tuple[str, slice]]  # Type and position in the row

    def rows(self) -> Iterator[bytes]:
        """Yield each row that isn't deleted."""
        with open(self.path, "rb") as file:
            file.seek(self.start)
            for _ in range(self.row_count):
                row = file.read(self.width)
                if len(row) < self.width:
                    return
                if not row.startswith(b"*"):
                    yield row

    def positions(self, kind: str) -> list[slice]:
        return [where for column, where in self.columns.values() if column == kind]


def _open_table(path: Path) -> Table | None:
    """Read the layout of a table, or return None if its text isn't worth reading."""
    with open(path, "rb") as file:
        header = file.read(32)
        if len(header) < 32:
            return None
        version, row_count, start, width = struct.unpack_from("<B3xIHH", header)
        columns = {}
        offset = 1  # The first byte of a row marks it as deleted.
        while len(column := file.read(32)) == 32 and column[0] != 0x0D:
            name = column[:11].split(b"\0")[0].decode("latin-1")
            kind = chr(column[11])
            # A long text column keeps the high byte of its size where numbers keep their decimals.
            size = column[16] + (column[17] << 8 if kind == "C" else 0)
            if not (kind == "C" and column[18] & BINARY_FLAG):
                columns[name] = (kind, slice(offset, offset + size))
            offset += size

    if offset != width:
        return None
    # Every ACDSee table has a TS (timestamp) column.
    is_acdsee = (
        version == FOXPRO_VERSION
        and path.stem.lower() in ACDSEE_TABLES
        and "TS" in columns
    )
    if not (is_acdsee or version == DBASE3_VERSION):
        return None
    return Table(path, row_count, start, width, columns)


def _open_beside(path: Path, name: str) -> Table | None:
    """Open a table in the same folder, whatever the case of its name."""
    found = next(path.parent.glob(name, case_sensitive=False), None)
    return _open_table(found) if found else None


def _clean(value: bytes) -> str:
    """Decode a value, or return "" if it is binary."""
    text = decode_text(value.strip(b" \0")).strip()
    return "" if any(c < " " and c not in "\t\r\n" for c in text) else text


def _join_lines(lines: Iterable[str]) -> str:
    """Join the lines without repeats, up to the size limit."""
    kept: dict[str, None] = {}
    size = 0
    for line in lines:
        if not line or line in kept:
            continue
        kept[line[: MAX_CHARS - size]] = None
        size += len(line) + 1
        if size > MAX_CHARS:
            kept[CUT_NOTICE] = None
            break
    return "\n".join(kept)


def read_dbf(file_path: str) -> str:
    """Read the text columns of a table, one line per row. Its memos are read from the .fpt file."""
    table = _open_table(Path(file_path))
    if not table:
        return ""
    columns = table.positions("C")
    return _join_lines(
        " | ".join(filter(None, (_clean(row[column]) for column in columns)))
        for row in table.rows()
    )


def _read_memo(memos: bytes, position: int) -> bytes:
    if position + 8 > len(memos):
        return b""
    kind, size = struct.unpack_from(">II", memos, position)
    memo = memos[position + 8 : position + 8 + size]
    if kind == PLAIN_MEMO:
        return memo
    if kind == COMPRESSED_MEMO:
        try:
            # The size of the full text comes first.
            return zlib.decompressobj().decompress(memo[4:], MAX_CHARS)
        except zlib.error:
            pass
    return b""


def read_fpt(file_path: str) -> str:
    """Read the captions and notes of an ACDSee table, each after the names of its photos."""
    path = Path(file_path)
    if path.stem.lower() not in ACDSEE_TABLES:
        return ""
    table = _open_beside(path, f"{path.stem}.dbf")
    assets = _open_beside(path, "asset.dbf")
    memos = path.read_bytes()
    if not table or len(memos) < 8:
        return ""
    block_size = struct.unpack_from(">H", memos, 6)[0] or 1

    captions: dict[bytes, list[bytes]] = {}  # The photo IDs of each caption
    photo_id = table.columns["ASSET_ID"][1] if "ASSET_ID" in table.columns else slice(0)
    memo_columns = table.positions("M")  # Compute the slices once, not for every row
    for row in table.rows():
        for column in memo_columns:
            if block := int.from_bytes(row[column], "little"):
                memo = _read_memo(memos, block * block_size)
                captions.setdefault(memo, []).append(row[photo_id])

    names: dict[bytes, str] = {}
    if assets and {"ASSET_ID", "NAME"} <= assets.columns.keys():
        wanted = {photo for photos in captions.values() for photo in photos}
        id_column, name_column = (assets.columns[c][1] for c in ("ASSET_ID", "NAME"))
        names = {
            row[id_column]: _clean(row[name_column])
            for row in assets.rows()
            if row[id_column] in wanted
        }

    def lines() -> Iterator[str]:
        for memo, photos in captions.items():
            if caption := _clean(memo):
                photo_names = dict.fromkeys(names.get(photo, "") for photo in photos)
                label = ", ".join(filter(None, photo_names))
                yield f"{label}: {caption}" if label else caption

    return _join_lines(lines())


def read_dbase(file_path: str) -> str:
    """Read a .dbf or .fpt file, or return "" if it has no text worth searching."""
    is_memo_file = file_path.lower().endswith(".fpt")
    return read_fpt(file_path) if is_memo_file else read_dbf(file_path)

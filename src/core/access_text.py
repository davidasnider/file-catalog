"""Text extraction for Microsoft Access and Microsoft Money files.

The tables are read by mdbtools, and Money backups are unpacked by 7-Zip. Both run as
separate programs. No password is ever tried. An Access password often only asks programs
to keep out, so the tables can be read without it.
"""

import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from src.core.file_lock import _access_lock, _rc4, find_lock

DATABASE_EXTENSIONS = (".mdb", ".accdb", ".mny", ".mbf")

FILE_TIMEOUT_SECONDS = 120
MAX_TEXT_BYTES = 5_000_000
MAX_MONEY_BYTES = 200_000_000
CUT_NOTE = f"[The text was cut after {MAX_TEXT_BYTES:,} bytes of table data.]"

_CAB_SIGNATURE = b"MSCF"
_MONEY_SIGNATURE = b"MSISAM Database"
_ACCESS_SIGNATURES = (b"Standard Jet DB", b"Standard ACE DB")
_PAGE_SIZE = 4096
_LAST_SCRAMBLED_PAGE = 14
_HEADER_KEY = bytes.fromhex("c7da396b")  # The same in every Access and Money file

# Characters that don't occur in text, so that values need no quotes.
_CELL_END, _ROW_END = "\x1f", "\x1e"
_WORD = re.compile(r"[^\W\d_]{3}")
_GUID = re.compile(r"\{[0-9A-Fa-f-]{36}\}")


def read_database(file_path: str) -> str:
    """Read the tables of an Access database, a Money file or a Money backup."""
    deadline = time.monotonic() + FILE_TIMEOUT_SECONDS
    with open(file_path, "rb") as file:
        start = file.read(_PAGE_SIZE)
    if start.startswith(_CAB_SIGNATURE):
        data, too_large = _run(
            ("7zz", "7z"),
            ["e", "-so", "-p", "--", file_path],
            MAX_MONEY_BYTES,
            deadline,
        )
        if too_large:
            raise ValueError("The Money backup is too large to unpack")
        pages = bytearray(data)
        del data  # The packed bytes are freed; only the unscrambled copy remains.
        return _read_money(pages, deadline)
    if start[4:19] == _MONEY_SIGNATURE:
        if Path(file_path).stat().st_size > MAX_MONEY_BYTES:
            raise ValueError("The Money file is too large to read")
        # The temporary bytes are freed as soon as the bytearray copy is made.
        return _read_money(bytearray(Path(file_path).read_bytes()), deadline)
    if start[4:19] not in _ACCESS_SIGNATURES:
        raise ValueError("Not an Access or Money file")
    try:
        text = _read_access(file_path, deadline)
    except ValueError:
        text = ""
        if not find_lock(file_path):
            raise
    if not text and (lock := find_lock(file_path)):
        raise ValueError(f"Not read: {lock[1]}")
    return text


def _run(
    names: tuple[str, ...], args: list[str], limit: int, deadline: float
) -> tuple[bytes, bool]:
    """Run the first installed program. Return its output and whether it was cut."""
    program = next(filter(None, map(shutil.which, names)), None)
    if not program:
        raise RuntimeError(f"'{names[0]}' is not installed or not on the PATH")
    with subprocess.Popen(
        [program, *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        timer = threading.Timer(max(deadline - time.monotonic(), 0), process.kill)
        timer.start()
        try:
            output = process.stdout.read(limit + 1)
            if len(output) > limit:
                return output[:limit], True
            code = process.wait()
        finally:
            timer.cancel()
            process.kill()  # Does nothing if the program has ended
    if code and time.monotonic() >= deadline:
        raise TimeoutError(f"{names[0]} took too long")
    if code:
        raise ValueError(f"{names[0]} failed with exit code {code}")
    return output, False


def _export_tables(
    file_path: str, options: list[str], deadline: float
) -> Iterator[tuple[str, str, bool]]:
    """Yield each table's name, its rows as text, and whether they were cut."""
    names, _ = _run(("mdb-tables",), ["-1", file_path], MAX_TEXT_BYTES, deadline)
    remaining = MAX_TEXT_BYTES
    for name in filter(None, names.decode("utf-8", "replace").split("\n")):
        args = ["-b", "strip", *options, "--", file_path, name]
        rows, cut = _run(("mdb-export",), args, remaining, deadline)
        yield name, rows.decode("utf-8", "replace"), cut
        if cut:
            return
        remaining -= len(rows)


def _read_access(file_path: str, deadline: float) -> str:
    """Read every table that has rows as CSV."""
    dates = ["-D", "%Y-%m-%d", "-T", "%Y-%m-%d %H:%M:%S"]
    parts = []
    for name, rows, cut in _export_tables(file_path, dates, deadline):
        if rows.count("\n") > 1:  # The first line holds the column names.
            parts.append(f"Table: {name}\n{rows.strip()}")
        if cut:
            parts.append(CUT_NOTE)
    return "\n\n".join(parts)


def _read_money(data: bytearray, deadline: float) -> str:
    """Read each different value that has words, such as payees, accounts and memos.

    The other cells are IDs, dates and prices, which mean nothing on their own.
    """
    options = ["-H", "-Q", "-d", _CELL_END, "-R", _ROW_END]
    values: dict[str, None] = {}
    note = ""
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "money.mdb"
        _unscramble_money(data)  # Scrambled in place; `data` is the only copy.
        copy.write_bytes(data)
        for _, rows, cut in _export_tables(str(copy), options, deadline):
            for value in rows.replace(_ROW_END, _CELL_END).split(_CELL_END):
                value = value.strip()
                if _WORD.search(value) and not _GUID.fullmatch(value):
                    values.setdefault(value)
            if cut:
                note = CUT_NOTE
    return "\n".join(filter(None, [*values, note]))


def _unscramble_money(data: bytearray) -> None:
    """Turn a Money file without a password into an Access database, in place.

    Money scrambles the first pages of every file with a key stored in the header.
    """
    if data[4:19] != _MONEY_SIGNATURE or len(data) < _PAGE_SIZE:
        raise ValueError("Not a Money file, or a damaged one")
    if struct.unpack_from("<I", data, 0x298)[0] & 6:
        raise ValueError("Not read: Money file with an unsupported kind of encryption")
    header = bytearray(data[:_PAGE_SIZE])
    header[0x18:0x96] = _rc4(_HEADER_KEY, data[0x18:0x96])
    (created,) = struct.unpack_from("<d", header, 0x72)
    if not 0 <= created < 100_000:
        raise ValueError("The Money file has a damaged header")
    if _access_lock(data[:_PAGE_SIZE]):
        raise ValueError("Not read: Money file with a password")

    # The key mixes the creation date, a salt masked with that date, and the signature.
    mask = struct.pack("<i", int(created))
    salt = bytes(byte ^ mask[i % 4] for i, byte in enumerate(header[0x7E:0x92]))
    (key,) = struct.unpack_from("<I", header, 0x72)
    # The first 20 bytes are the empty password. The rest is every other salt byte.
    for part in (bytes(20) + header[0x6A:0x7E:2] + salt[::2], _MONEY_SIGNATURE):
        for i, byte in enumerate(part):
            key ^= (byte << (i % 24)) & 0xFFFFFFFF

    for page in range(1, _LAST_SCRAMBLED_PAGE + 1):
        area = slice(page * _PAGE_SIZE, (page + 1) * _PAGE_SIZE)
        data[area] = _rc4(struct.pack("<I", key ^ page), data[area])

    header[4:19] = _ACCESS_SIGNATURES[0]
    header[0x3E:0x42] = bytes(4)  # Tells mdbtools that the pages are plain
    header[0x18:0x96] = _rc4(_HEADER_KEY, bytes(header[0x18:0x96]))
    data[:_PAGE_SIZE] = header

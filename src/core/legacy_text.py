"""Readers for small personal file formats, such as notes, music, movies and family trees."""

import io
import os
import re
import struct
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
from cryptography.hazmat.primitives.ciphers.modes import ECB
from striprtf.striprtf import rtf_to_text

# Several of these are generic, so the content must match too.
LEGACY_EXTENSIONS = (
    ".nwn",
    ".itl",
    ".tmp",  # Temporary copies of iTunes libraries
    ".kex",
    ".~kex",
    ".toc",
    ".001",  # Numbered backups of Eudora indexes
    ".002",
    ".amc",
    ".bak",  # Backups of movie catalogs
    ".ftm",
    ".ftmb",
)

NOTE_MARK = b"\xfe\xff\xff\xff"
NOTE_HEADER = 57

# The same in every copy of iTunes. It isn't a user's password.
ITUNES_KEY = b"BHUILuilfghuila3"  # pragma: allowlist secret
MAX_ITUNES_BYTES = 200_000_000
# Name, album, artist, genre, kind, comment, composer, album artist, playlist, album lists
ITUNES_FIELDS = {2, 3, 4, 5, 6, 8, 12, 27, 100, 200, 300}

MACRO_HEADER, MACRO_RECORD, MACRO_KEYS = 18, 5207, 95
EUDORA_HEADER, EUDORA_RECORD = 104, 218

MOVIE_HEADER = 65
MAX_MOVIE_STRING = 60_000
PICTURE_MARKS = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM")

MAX_FAMILY_TREE_BYTES = 200_000_000
# Kind 8, length, 0, owner, 0, then text that starts with a printable character
FAMILY_TREE_TEXT = re.compile(rb"(?s)(?=\x08\0(..)\0\0..\0\0[\x20-\xff])")

CONTROL_CHARACTERS = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _text(data: bytes) -> str:
    """Decode text up to its first null byte."""
    return data.split(b"\0", 1)[0].decode("cp1252", errors="replace")


def _read_sticky_notes(data: bytes) -> str:
    """Read the title and RTF body of each note."""
    notes = []
    at = data.find(NOTE_MARK)
    while 0 <= at <= len(data) - NOTE_HEADER:
        title_size, body_size = struct.unpack_from("<II", data, at + 41)
        body = at + NOTE_HEADER + title_size
        end = body + body_size
        if end > len(data) or not data.startswith(b"{\\rtf", body):
            at = data.find(NOTE_MARK, at + 1)
            continue
        rtf = data[body:end].decode("cp1252", errors="replace")
        # Code page 0 means the system's default, which the RTF reader doesn't know.
        rtf = rtf.replace("\\ansicpg0", "\\ansicpg1252")
        title = _text(data[at + NOTE_HEADER : body])
        notes.append(f"{title}\n{rtf_to_text(rtf, errors='ignore').strip()}")
        at = data.find(NOTE_MARK, end)
    return "\n\n".join(notes)


def _read_itunes_library(data: bytes) -> str:
    """Read the names of songs, albums, artists and playlists, each one once."""
    header_size = int.from_bytes(data[4:8], "big")
    if len(data) < max(header_size, 8):
        return ""  # Cut off inside the header
    body = data[header_size:]
    encrypted = len(body) - len(body) % 16
    # Newer versions encrypt only the start, and give its size in a longer header.
    if header_size > 96 and (limit := struct.unpack_from(">I", data, 92)[0]):
        encrypted = min(encrypted, limit)
    decryptor = Cipher(algorithms.AES(ITUNES_KEY), ECB()).decryptor()
    body = decryptor.update(body[:encrypted]) + body[encrypted:]
    try:
        body = zlib.decompressobj().decompress(body, MAX_ITUNES_BYTES)
    except zlib.error:
        pass  # Old versions don't compress the library.

    names: dict[str, None] = {}
    for tag in re.finditer(rb"hohm|mhoh", body):
        at = tag.start()
        order = ">" if tag[0] == b"hohm" else "<"
        if at + 40 > len(body):
            break
        size, field = struct.unpack_from(order + "II", body, at + 8)
        encoding, length = struct.unpack_from(order + "II", body, at + 24)
        if field not in ITUNES_FIELDS or 40 + length > size:
            continue
        utf16 = "utf-16-be" if order == ">" else "utf-16-le"
        codec = {1: utf16, 2: "utf-8"}.get(encoding & 0xFF, "cp1252")
        name = body[at + 40 : at + 40 + length].decode(codec, errors="replace")
        names.setdefault(name.strip("\0 "))
    return "\n".join(filter(None, names))


def _read_keyboard_macros(data: bytes) -> str:
    """Read the title and keystrokes of each Keyboard Express macro."""
    if (len(data) - MACRO_HEADER) % MACRO_RECORD:
        return ""
    lines = []
    for at in range(MACRO_HEADER, len(data), MACRO_RECORD):
        record = data[at : at + MACRO_RECORD]
        title = record[1 : min(1 + record[0], MACRO_KEYS)]
        # Whatever follows the first null byte is left over from an older macro.
        lines += [_text(title), _text(record[MACRO_KEYS:])]
    return "\n".join(filter(None, lines))


def _read_eudora_index(data: bytes) -> str:
    """Read the date, person and subject of each message in a mailbox."""
    if (len(data) - EUDORA_HEADER) % EUDORA_RECORD:
        return ""
    return "\n".join(
        " ".join(
            _text(data[at + start : at + end])
            for start, end in ((18, 50), (50, 114), (114, 178))
        ).strip()
        for at in range(EUDORA_HEADER, len(data), EUDORA_RECORD)
    )


def _read_movie_catalog(data: bytes) -> str:
    """Read the strings of an Ant Movie Catalog, each stored after its length."""
    strings: list[str] = []
    at = MOVIE_HEADER
    while at + 4 < len(data):
        size = struct.unpack_from("<I", data, at)[0]
        start, end = at + 4, at + 4 + size
        at += 1
        if size < 2 or end > len(data):
            continue
        value = data[start:end] if size < MAX_MOVIE_STRING else b""
        # Check for text first, because a title can start with "BM" too.
        if value and not CONTROL_CHARACTERS.search(value):
            strings.append(value.decode("cp1252", errors="replace"))
            at = end
        elif data.startswith(PICTURE_MARKS, start):
            if strings and strings[-1].startswith("."):
                strings.pop()  # The picture's file extension
            at = end
    return "\n".join(strings)


def _read_family_tree(data: bytes) -> str:
    """Read the names and places in a Family Tree Maker file, each one once."""
    if len(data) > MAX_FAMILY_TREE_BYTES:
        return ""
    texts: dict[str, None] = {}
    for match in FAMILY_TREE_TEXT.finditer(data):
        start = match.start() + 10
        end = match.start() + int.from_bytes(match[1], "little")
        value = data[start:end].removesuffix(b"\0")
        if not value or CONTROL_CHARACTERS.search(value):
            continue
        text = value.decode("cp1252", errors="replace")
        # Single words are the program's own labels. Names look like "Ann /Lee/".
        if " " in text or "/" in text:
            texts.setdefault(" ".join(re.sub(r"[/|]", " ", text).split()))
    return "\n".join(filter(None, texts))


def _read_family_tree_backup(data: bytes) -> str:
    """Read the one family tree in a backup, which is a zip archive."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for member in archive.infolist():
            if (
                member.filename.lower().endswith(".ftm")
                and member.file_size <= MAX_FAMILY_TREE_BYTES
            ):
                return _read_family_tree(archive.read(member))
    return ""


# The extensions, first bytes and reader of each format
_FORMATS: tuple[tuple[tuple[str, ...], bytes, Callable[[bytes], str]], ...] = (
    ((".nwn",), b"BSNW", _read_sticky_notes),
    ((".itl", ".tmp"), b"hdfm", _read_itunes_library),
    ((".kex", ".~kex"), b"KE", _read_keyboard_macros),
    ((".toc", ".001", ".002"), b"1\0", _read_eudora_index),
    ((".amc", ".bak"), b" AMC_", _read_movie_catalog),
    ((".ftm",), b"\x04\0\x03\0", _read_family_tree),
    ((".ftmb",), b"PK", _read_family_tree_backup),
)


def read_legacy_file(file_path: str) -> str:
    """Read a file whose extension and first bytes match a known format, or return ""."""
    extension = os.path.splitext(file_path)[1].lower()
    for extensions, signature, reader in _FORMATS:
        if extension in extensions:
            with open(file_path, "rb") as f:
                if f.read(len(signature)) != signature:
                    return ""
            # A Family Tree Maker file or backup can be gigabytes; don't load one that is too big.
            if reader in (_read_family_tree, _read_family_tree_backup) and (
                os.path.getsize(file_path) > MAX_FAMILY_TREE_BYTES
            ):
                return ""
            return reader(Path(file_path).read_bytes())
    return ""

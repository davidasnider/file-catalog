"""Tell a file with nothing to read from one whose text couldn't be read."""

import logging
import re
import struct
import zipfile
from pathlib import Path

from src.core.access_text import DATABASE_EXTENSIONS
from src.core.file_lock import NEEDS_PASSWORD, find_lock
from src.core.office_text import XLSX_MIME

logger = logging.getLogger(__name__)

OLD_WORD_SIGNATURES = {0xA59B, 0xA5DB, 0xA5DC}
WORD_97 = 193

# Formats that hold documents. If one gives no text, it is damaged, protected or has no reader yet.
DOCUMENT_TYPES = {
    "application/epub+zip",
    "application/mbox",
    "application/msword",
    "application/onenote",
    "application/pdf",
    "application/vnd.lotus-1-2-3",
    "application/vnd.ms-excel",
    "application/vnd.ms-htmlhelp",
    "application/vnd.ms-office",
    "application/vnd.ms-outlook",
    "application/vnd.ms-powerpoint",
    "application/vnd.ms-tnef",
    "application/vnd.oasis.opendocument.presentation",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.visio",
    "application/vnd.wordperfect",
    "application/x-appleworks3",
    "application/x-mobipocket-ebook",
    "application/x-msaccess",
    "application/x-msmoney",
    "application/x-mspublisher",
    "application/x-mswrite",
    "application/x-ole-storage",
    "application/x-winhelp",
    "message/rfc822",
    "text/rtf",
}
# For files whose type is detected only as a generic one, such as application/octet-stream.
DOCUMENT_EXTENSIONS = DATABASE_EXTENSIONS + (
    ".amc",  # Movie catalog
    ".azw",
    ".azw3",
    ".chm",
    ".epub",
    ".ftm",  # Family Tree Maker
    ".ftmb",
    ".hlp",
    ".itl",  # iTunes library
    ".mobi",
    ".mrimg",  # Macrium disk image
    ".nwn",  # Sticky notes
    ".one",
    ".ost",
    ".pst",
    ".tib",  # Acronis disk image
    ".wtv",  # TV recording, with a description of the show
    ".zno",  # Zinio magazine
)
# Files that share a type with documents but hold only a program's own data.
PROGRAM_DATA_TYPES = {
    ".gid": "application/x-winhelp",  # Index that Windows makes for a help file
    ".mst": "application/vnd.ms-office",  # Installer settings
    ".onetoc2": "application/onenote",  # Index of a notebook
    ".opt": "application/x-ole-storage",  # Visual Studio window layout
    ".sst": "application/x-ole-storage",
}
TAX_RETURN_PREFIX = ".tax"  # .tax, then .tax2008 and later


def _is_empty_workbook(path: Path) -> bool:
    """Say whether an .xlsx file has no cell values, formulas, pictures or charts."""
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        sheets = [name for name in names if name.startswith("xl/worksheets/sheet")]
        others = ("xl/drawings/", "xl/media/", "xl/embeddings/", "xl/chartsheets/")
        return (
            bool(sheets)
            and not any(name.startswith(others) for name in names)
            and not any(
                re.search(rb"<(?:\w+:)?(?:v|f|is)[ />]", archive.read(name))
                for name in sheets
            )
        )


def _is_blank_word_file(path: Path) -> bool:
    """Say whether a file from Word 95 or earlier holds only line breaks."""
    import olefile

    data = path.read_bytes()
    if data.startswith(olefile.MAGIC):
        with olefile.OleFileIO(data) as ole:
            data = ole.openstream("WordDocument").read()
    signature, version = struct.unpack_from("<HH", data)
    encrypted = data[11] & 1
    if signature not in OLD_WORD_SIGNATURES or version >= WORD_97 or encrypted:
        return False
    start, end = struct.unpack_from("<II", data, 24)
    return start < end <= len(data) and not data[start:end].strip(b"\r\n")


def _has_nothing_to_read(path: Path, mime_type: str) -> bool:
    """Recognize documents that are complete but empty."""
    if PROGRAM_DATA_TYPES.get(path.suffix.lower()) == mime_type:
        return True
    check = {XLSX_MIME: _is_empty_workbook, "application/msword": _is_blank_word_file}
    try:
        return mime_type in check and check[mime_type](path)
    except Exception as e:
        logger.warning(f"Could not check whether {path} is empty: {e}")
        return False  # Damaged


def find_unread_reason(file_path: str, mime_type: str) -> str | None:
    """Say why a file that gave no text wasn't read, or return None if it has nothing to read."""
    path = Path(file_path)
    if path.stat().st_size == 0:
        return None
    if _has_nothing_to_read(path, mime_type):
        return None

    extension = path.suffix.lower()
    if (
        mime_type in DOCUMENT_TYPES
        or extension in DOCUMENT_EXTENSIONS
        or extension.startswith(TAX_RETURN_PREFIX)
    ):
        return "a document that is damaged, protected or in a format with no reader"

    try:
        lock = find_lock(file_path)
    except Exception as e:
        logger.warning(f"Could not check whether {file_path} is locked: {e}")
        return None
    return lock[1] if lock and lock[0] == NEEDS_PASSWORD else None

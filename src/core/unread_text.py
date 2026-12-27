"""Tell a file with nothing to read from one whose text couldn't be read."""

import logging
from pathlib import Path

from src.core.access_text import DATABASE_EXTENSIONS
from src.core.file_lock import NEEDS_PASSWORD, find_lock

logger = logging.getLogger(__name__)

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
    "image/x-pict",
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
TAX_RETURN_PREFIX = ".tax"  # .tax, then .tax2008 and later


def find_unread_reason(file_path: str, mime_type: str) -> str | None:
    """Say why a file that gave no text wasn't read, or return None if it has nothing to read."""
    path = Path(file_path)
    if path.stat().st_size == 0:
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

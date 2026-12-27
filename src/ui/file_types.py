"""Plain names for groups of MIME types."""

# The first group with a matching piece of the MIME type wins, so specific types come first.
_KINDS = [
    ("Email", ("message/", "ms-outlook", "application/mbox")),
    ("PDF", ("application/pdf",)),
    ("Spreadsheet", ("excel", "spreadsheet", "text/csv")),
    ("Presentation", ("powerpoint", "presentation")),
    ("Document", ("msword", "word", "rtf", "opendocument.text", "epub")),
    ("Web page", ("html",)),
    ("Text", ("text/plain", "text/markdown")),
    ("Image", ("image/",)),
    ("Audio", ("audio/",)),
    ("Video", ("video/",)),
    ("Code and data", ("text/x-", "javascript", "json", "xml", "sql", "java")),
]
OTHER_KIND = "Other"
FILE_KINDS = [name for name, _ in _KINDS] + [OTHER_KIND]


def file_kind(mime_type: str | None) -> str:
    """Return the plain name for a MIME type, for example "Email"."""
    for name, pieces in _KINDS:
        if mime_type and any(piece in mime_type for piece in pieces):
            return name
    return OTHER_KIND

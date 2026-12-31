"""Tests for find_unread_reason in src/core/unread_text.py."""

import io
import logging
import struct
import zipfile

import pytest

from src.core.file_lock import NEEDS_PASSWORD, SUSPECTED
from src.core.office_text import XLSX_MIME
from src.core.unread_text import find_unread_reason


def test_empty_file_has_no_reason(tmp_path, monkeypatch):
    """A zero-byte file has nothing to read, even if it is a document type."""
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")

    def fail(*args):
        raise AssertionError("find_lock must not run for an empty file")

    monkeypatch.setattr("src.core.unread_text.find_lock", fail)
    assert find_unread_reason(str(path), "application/pdf") is None


def test_document_mime_type_reports_damaged(tmp_path):
    """A non-empty file of a known document MIME type is reported as unreadable."""
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-1.4 garbage")

    reason = find_unread_reason(str(path), "application/pdf")
    assert (
        reason == "a document that is damaged, protected or in a format with no reader"
    )


def test_document_extension_with_generic_mime(tmp_path):
    """A generic MIME type still matches when the extension is a document one."""
    path = tmp_path / "book.azw"
    path.write_bytes(b"data")

    reason = find_unread_reason(str(path), "application/octet-stream")
    assert (
        reason == "a document that is damaged, protected or in a format with no reader"
    )


def test_database_extension_reports_damaged(tmp_path):
    """Database extensions from access_text.DATABASE_EXTENSIONS count as documents."""
    path = tmp_path / "family.mdb"
    path.write_bytes(b"\x00Standard Jet DB")

    reason = find_unread_reason(str(path), "application/octet-stream")
    assert reason is not None


def test_tax_return_extension_prefix(tmp_path):
    """Any .tax-prefixed extension (like .tax2015) counts as a document."""
    path = tmp_path / "return.tax2015"
    path.write_bytes(b"data")

    reason = find_unread_reason(str(path), "application/octet-stream")
    assert reason is not None


def test_extension_match_is_case_insensitive(tmp_path):
    """Uppercase extensions are matched the same as lowercase ones."""
    path = tmp_path / "BOOK.AZW"
    path.write_bytes(b"data")

    reason = find_unread_reason(str(path), "application/octet-stream")
    assert reason is not None


def test_plain_text_file_is_not_a_document(tmp_path):
    """A plain text file with no lock gives no reason."""
    path = tmp_path / "notes.txt"
    path.write_bytes(b"hello")

    assert find_unread_reason(str(path), "text/plain") is None


def test_password_locked_file_reports_lock(tmp_path, monkeypatch):
    """A non-document file that needs a password reports the lock reason."""
    path = tmp_path / "archive.bin"
    path.write_bytes(b"data")

    monkeypatch.setattr(
        "src.core.unread_text.find_lock",
        lambda p: (NEEDS_PASSWORD, "Password-protected 7z archive"),
    )
    reason = find_unread_reason(str(path), "application/octet-stream")
    assert reason == "Password-protected 7z archive"


def test_suspected_lock_is_not_reported(tmp_path, monkeypatch):
    """Only NEEDS_PASSWORD locks are reported; SUSPECTED ones give no reason."""
    path = tmp_path / "blob.bin"
    path.write_bytes(b"data")

    monkeypatch.setattr(
        "src.core.unread_text.find_lock",
        lambda p: (SUSPECTED, "The content looks encrypted"),
    )
    assert find_unread_reason(str(path), "application/octet-stream") is None


def test_no_lock_gives_no_reason(tmp_path, monkeypatch):
    """A non-document file without any lock has nothing to read."""
    path = tmp_path / "notes.txt"
    path.write_bytes(b"hello")

    monkeypatch.setattr("src.core.unread_text.find_lock", lambda p: None)
    assert find_unread_reason(str(path), "text/plain") is None


def test_lock_check_failure_is_swallowed(tmp_path, monkeypatch, caplog):
    """If find_lock raises, the reason is None and a warning is logged."""

    def boom(p):
        raise OSError("disk on fire")

    monkeypatch.setattr("src.core.unread_text.find_lock", boom)
    path = tmp_path / "x.bin"
    path.write_bytes(b"data")
    with caplog.at_level(logging.WARNING, logger="src.core.unread_text"):
        reason = find_unread_reason(str(path), "application/octet-stream")
    assert reason is None
    assert "Could not check" in caplog.text


def old_word(text: bytes, version: int = 45) -> bytes:
    """A Word 2 file, which gives the start and end of its text at byte 24."""
    head = struct.pack("<HH", 0xA5DB, version).ljust(24, b"\0")
    return head + struct.pack("<II", 32, 32 + len(text)) + text


def workbook(cell: str = "", extra: str = "") -> bytes:
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        sheet = f'<worksheet><row><c r="A1">{cell}</c></row></worksheet>'
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
        if extra:
            archive.writestr(extra, "data")
    return file.getvalue()


@pytest.mark.parametrize(
    ("name", "mime_type", "data", "is_empty"),
    [
        ("a.onetoc2", "application/onenote", b"index", True),
        ("a.one", "application/onenote", b"notes", False),
        ("a.gid", "application/x-winhelp", b"index", True),
        ("a.doc", "application/msword", old_word(b"\r\n"), True),
        ("a.doc", "application/msword", old_word(b"\1\r"), False),  # A picture
        ("a.doc", "application/msword", old_word(b"\r", 193), False),
        ("a.doc", "application/msword", b"cut", False),
        ("a.xlsx", XLSX_MIME, workbook(), True),
        ("a.xlsx", XLSX_MIME, workbook("<f>1+1</f>"), False),
        ("a.xlsx", XLSX_MIME, workbook(extra="xl/media/image1.png"), False),
        ("a.xlsx", XLSX_MIME, workbook()[:50], False),
    ],
)
def test_empty_documents_have_no_reason(tmp_path, name, mime_type, data, is_empty):
    path = tmp_path / name
    path.write_bytes(data)
    assert (find_unread_reason(str(path), mime_type) is None) is is_empty

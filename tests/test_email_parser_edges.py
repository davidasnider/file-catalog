"""Edge-case coverage for src/plugins/email_parser.py.

Complements tests/test_email_parser.py by covering the attachment
sanitisation/uniquification rules, the write-failure and empty-payload
branches of _extract_email_data, body-charset fallbacks, the mbox format
detection matrix and the wrapped error path of analyze().
"""

import asyncio
import email
import email.policy
import os

import pytest

from src.plugins.email_parser import EmailParserPlugin


def _multipart(filename_header: str, *, payload: bool = True) -> bytes:
    """Build a multipart/mixed email with one attachment part."""
    disposition = (
        f'Content-Disposition: attachment; filename="{filename_header}"\n'
        if filename_header
        else "Content-Disposition: attachment\n"
    )
    encoded = b"Content-Transfer-Encoding: base64\n\naGk=\n" if payload else b""
    return (
        b"From: sender@example.com\nSubject: Edges\nMIME-Version: 1.0\n"
        b'Content-Type: multipart/mixed; boundary="b"\n\n--b\n'
        b"Content-Type: text/plain\n\nbody here\n\n--b\n"
        + disposition.encode()
        + b"Content-Type: application/octet-stream\n"
        + encoded
        + b"--b--\n"
    )


def _parse(raw: bytes, name: str) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    return EmailParserPlugin()._extract_email_data(msg, os.path.join("/tmp", name))


def test_attachment_filename_is_sanitized_against_traversal(tmp_path):
    """A '../' attachment name is reduced to its basename and stays inside the
    attachments directory; nothing is written outside it."""
    eml = tmp_path / "traversal.eml"
    eml.write_bytes(_multipart("../../escape.txt"))

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert [a["filename"] for a in result["attachments"]] == ["escape.txt"]
    assert sorted(os.listdir(str(eml) + "_attachments")) == ["escape.txt"]
    assert not (tmp_path / "escape.txt").exists()


def test_attachment_without_filename_is_named_unnamed(tmp_path):
    """An attachment part with no filename still gets a record and is written as
    'unnamed'."""
    eml = tmp_path / "noname.eml"
    eml.write_bytes(_multipart(""))

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert result["attachments"] == [
        {
            "filename": "unnamed",
            "content_type": "application/octet-stream",
            "size": 2,
        }
    ]
    assert (tmp_path / "noname.eml_attachments" / "unnamed").read_bytes() == b"hi"


def test_attachment_write_failure_is_swapped_into_result(tmp_path):
    """When the attachments directory cannot be created, the attachment is still
    reported and parsing does not raise."""
    eml = tmp_path / "blocked.eml"
    eml.write_bytes(_multipart("ok.txt"))
    # Occupy the attachments path with a regular file so mkdir() fails.
    blocker = tmp_path / "blocked.eml_attachments"
    blocker.write_text("not a directory")

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert [a["filename"] for a in result["attachments"]] == ["ok.txt"]
    assert result["body_text"] == "body here"


def test_empty_attachment_payload_creates_no_directory(tmp_path):
    """An attachment part without a payload is reported with size 0 and no
    attachments directory is created."""
    eml = tmp_path / "empty.eml"
    eml.write_bytes(_multipart("empty.bin", payload=False))

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert result["attachments"] == [
        {
            "filename": "empty.bin",
            "content_type": "application/octet-stream",
            "size": 0,
        }
    ]
    assert not (tmp_path / "empty.eml_attachments").exists()


def test_existing_attachment_file_is_not_overwritten(tmp_path):
    """An already-extracted attachment is left untouched on re-parse."""
    eml = tmp_path / "dup.eml"
    eml.write_bytes(_multipart("dup.txt"))
    attachments_dir = tmp_path / "dup.eml_attachments"
    attachments_dir.mkdir()
    (attachments_dir / "dup.txt").write_bytes(b"OLD")

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert [a["filename"] for a in result["attachments"]] == ["dup.txt"]
    assert (attachments_dir / "dup.txt").read_bytes() == b"OLD"


def test_encoded_attachment_filename_is_decoded(tmp_path):
    """An RFC 2047 encoded-word filename is decoded before being written."""
    eml = tmp_path / "encoded.eml"
    eml.write_bytes(_multipart("=?utf-8?B?cmVwb3J0LnR4dA==?="))

    result = EmailParserPlugin()._parse_eml(str(eml))

    assert [a["filename"] for a in result["attachments"]] == ["report.txt"]
    assert (tmp_path / "encoded.eml_attachments" / "report.txt").exists()


def test_body_charset_falls_back_to_utf8():
    """An unknown body charset does not raise; the payload is decoded as utf-8."""
    raw = (
        b"From: a@example.com\nSubject: Charset\n"
        b'Content-Type: text/plain; charset="bogus-charset"\n\nhi\n'
    )

    result = _parse(raw, "charset.eml")

    assert result["body_text"] == "hi"
    assert result["subject"] == "Charset"


def test_html_only_body_is_used():
    """A multipart/alternative with only an HTML part yields that body text."""
    raw = (
        b"From: a@example.com\nSubject: Html\nMIME-Version: 1.0\n"
        b'Content-Type: multipart/alternative; boundary="b"\n\n--b\n'
        b'Content-Type: text/html; charset="utf-8"\n\n<p>hi</p>\n--b--\n'
    )

    assert _parse(raw, "html.eml")["body_text"] == "<p>hi</p>"


def test_is_mbox_detection_matrix():
    """MIME type wins over extension, and the .mbox check is case-insensitive."""
    plugin = EmailParserPlugin()

    assert plugin._is_mbox("/a.mbox", "text/plain") is True
    assert plugin._is_mbox("/A.MBOX", "application/octet-stream") is True
    assert plugin._is_mbox("/no-extension", "application/mbox") is True
    assert plugin._is_mbox("/a.eml", "message/rfc822") is False
    assert plugin._is_mbox("/doc.pdf", "application/pdf") is False


def test_analyze_selects_parser_by_extension(tmp_path):
    """A .mbox file with a generic MIME type is still parsed as an mbox."""
    mbox = tmp_path / "ext.mbox"
    mbox.write_bytes(
        b"From a@example.com Mon Jan 01 12:00:00 2024\n"
        b"From: a@example.com\nSubject: Ext only\n\nbody\n"
    )

    result = asyncio.run(
        EmailParserPlugin().analyze(str(mbox), "application/octet-stream", {})
    )

    assert result["total_emails"] == 1
    assert result["emails"][0]["subject"] == "Ext only"


def test_analyze_wraps_parse_errors(tmp_path):
    """A missing file surfaces as an 'Email parsing failed' exception."""
    missing = tmp_path / "missing.eml"

    with pytest.raises(Exception, match="Email parsing failed"):
        asyncio.run(EmailParserPlugin().analyze(str(missing), "message/rfc822", {}))


def test_empty_mbox_and_eml_return_empty_results(tmp_path):
    """Empty inputs are expected outcomes: empty list / blank record, no raise."""
    plugin = EmailParserPlugin()

    mbox = tmp_path / "empty.mbox"
    mbox.write_bytes(b"")
    assert plugin._parse_mbox(str(mbox)) == []

    eml = tmp_path / "empty.eml"
    eml.write_bytes(b"")
    assert plugin._parse_eml(str(eml)) == {
        "from": "",
        "to": "",
        "cc": "",
        "subject": "",
        "date": "",
        "body_text": "",
        "attachments": [],
    }


def test_mbox_attachments_are_index_prefixed(tmp_path):
    """Attachments from different mbox messages get an index prefix so identical
    filenames do not collide."""
    message = (
        b"From a@example.com Mon Jan 01 12:00:00 2024\n"
        b"From: a@example.com\nSubject: Dup\nMIME-Version: 1.0\n"
        b'Content-Type: multipart/mixed; boundary="b"\n\n--b\n'
        b"Content-Type: text/plain\n\nbody\n\n--b\n"
        b"Content-Type: application/octet-stream\n"
        b'Content-Disposition: attachment; filename="dup.txt"\n'
        b"Content-Transfer-Encoding: base64\n\naGk=\n--b--\n"
    )
    mbox = tmp_path / "index.mbox"
    mbox.write_bytes(message + message)

    emails = EmailParserPlugin()._parse_mbox(str(mbox))

    assert [e["attachments"][0]["filename"] for e in emails] == [
        "0_dup.txt",
        "1_dup.txt",
    ]
    assert sorted(os.listdir(str(mbox) + "_attachments")) == [
        "0_dup.txt",
        "1_dup.txt",
    ]


def test_non_ascii_from_line_is_parsed(tmp_path):
    """A latin-1 encoded 'From ' line does not break mbox iteration."""
    mbox = tmp_path / "latin1.mbox"
    mbox.write_bytes(
        "From café@example.com Mon Jan 01 12:00:00 2024\n"
        "From: x@y.z\nSubject: Latin1\n\nbody\n".encode("latin-1")
    )

    emails = EmailParserPlugin()._parse_mbox(str(mbox))

    assert len(emails) == 1
    assert emails[0]["subject"] == "Latin1"

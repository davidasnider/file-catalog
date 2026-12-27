import pytest

from src.plugins.email_parser import EmailParserPlugin
from src.plugins.text_extractor import TextExtractorPlugin

LEGACY = "“café”".encode("cp1252")
PART = b"--b\nContent-Type: text/plain; charset=x-unknown\n\n" + LEGACY + b"\n--b--\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers, body",
    [
        (b"Content-Type: text/plain", LEGACY),
        (b"Content-Type: text/plain; charset=iso-8859-1", LEGACY),
        (b"Content-Type: text/plain; charset=us-ascii", "“café”".encode()),
        (b"Content-Type: multipart/mixed; boundary=b", PART),
        # Some exported messages keep the multipart header but have one plain body.
        (b"Content-Type: multipart/mixed", LEGACY),
    ],
)
async def test_email_encodings(tmp_path, headers, body):
    path = tmp_path / "message.eml"
    path.write_bytes(headers + b"\n\n" + body)
    text = await TextExtractorPlugin().analyze(str(path), "message/rfc822", {})
    parsed = await EmailParserPlugin().analyze(str(path), "message/rfc822", {})
    assert text["text"].endswith("\n\n“café”")
    assert parsed["emails"][0]["body_text"] == "“café”"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject",
    ["Le café".encode("cp1252"), "Le café".encode(), b"=?unknown-8bit?q?Le_caf=E9?="],
)
async def test_email_header_encodings(tmp_path, subject):
    path = tmp_path / "message.eml"
    path.write_bytes(b"Subject: " + subject + b"\n\nHello")
    text = await TextExtractorPlugin().analyze(str(path), "message/rfc822", {})
    parsed = await EmailParserPlugin().analyze(str(path), "message/rfc822", {})
    assert text["text"].startswith("Subject: Le café\n")
    assert parsed["emails"][0]["subject"] == "Le café"

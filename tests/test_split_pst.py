import base64
import email

import pytest

from src.core.file_type import correct_mime_type
from src.core.outlook_mailbox import DEFAULT_READ_TIMEOUT, read_timeout
from src.plugins.text_extractor import TextExtractorPlugin
from src.scanner import has_ignored_extension
from src.scripts.split_pst import file_name, split_mailboxes

PST_MIME = "application/vnd.ms-outlook"


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    """Put a fake readpst on the PATH, which copies the messages of a test mailbox."""
    messages = tmp_path / "messages"
    for folder, name, boundary, body in (
        ("Inbox", "1", "a", "Hello"),
        ("Inbox", "2", "b", "Hello"),
        ("Inbox", "10", "c", "Hello again"),
        ("Junk E-mail", "1", "d", "Buy now"),
    ):
        path = messages / "Outlook" / folder / f"{name}.eml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "Status: RO\nFrom: Ann <ann@example.com>\nSubject: Lunch\n"
            "Date: Tue, 05 Feb 2008 10:00:00 +0000\n"
            f'Content-Type: multipart/mixed; boundary="{boundary}"\n\n'
            f"--{boundary}\nContent-Type: text/plain\n\n{body}\n--{boundary}--\n"
        )
    program = tmp_path / "bin" / "readpst"
    program.parent.mkdir()
    program.write_text(
        '#!/bin/sh\nfor last; do :; done\ngrep -q good "$last" || exit 1\n'
        'case " $* " in *" -D "*) ;; *) exit 1;; esac\n'
        'while [ "$1" != -o ]; do shift; done\n'
        f'cp -R "{messages}/." "$2"\n'
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}:/usr/bin:/bin")
    path = tmp_path / "a.pst"
    path.write_text("good")
    return path


def test_each_message_becomes_one_file(mailbox, tmp_path):
    counts = split_mailboxes([mailbox, mailbox], tmp_path / "mail")
    assert counts == {"written": 2, "duplicates": 4, "junk": 2}
    files = sorted((tmp_path / "mail").rglob("*.eml"))
    assert [str(file.relative_to(tmp_path / "mail")) for file in files] == [
        "01_a/Outlook/Inbox/2008-02-05_0001_ann_Lunch.eml",
        "01_a/Outlook/Inbox/2008-02-05_0003_ann_Lunch.eml",
    ]
    message = email.message_from_bytes(files[1].read_bytes())
    assert "Hello again" in message.get_payload(0).get_payload()


@pytest.mark.parametrize("mime_type", [PST_MIME, f"{PST_MIME}-pst"])
async def test_mailbox_text_lists_its_folders(mailbox, mime_type):
    result = await TextExtractorPlugin().analyze(str(mailbox), mime_type, {})
    assert "Outlook/Inbox: 3 messages" in result["text"]


def test_read_timeout_is_configurable(monkeypatch):
    monkeypatch.delenv("READPST_TIMEOUT", raising=False)
    assert read_timeout() == DEFAULT_READ_TIMEOUT
    monkeypatch.setenv("READPST_TIMEOUT", "120")
    assert read_timeout() == 120


async def test_unreadable_mailbox_fails(mailbox, monkeypatch):
    mailbox.write_text("damaged")
    with pytest.raises(ValueError, match="readpst failed"):
        await TextExtractorPlugin().analyze(str(mailbox), PST_MIME, {})
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="Install libpst"):
        await TextExtractorPlugin().analyze(str(mailbox), PST_MIME, {})


def test_email_that_looks_like_a_web_page_is_an_email():
    assert correct_mime_type("a.eml", "text/html") == "message/rfc822"


def test_scanner_accepts_a_name_with_dots():
    name = file_name(b"From: john.m.lee@example.com\nSubject: 10 a.m. lunch\n\n", 1)
    assert name == "0000-00-00_0001_john_m_lee_10_a_m__lunch.eml"
    assert not has_ignored_extension(name)


async def test_email_with_a_broken_sender_and_a_blank_text_part(tmp_path):
    sender = base64.b64encode(b"Ann \r\n Lee").decode()
    data = (
        f"From: =?utf-8?B?{sender}?= <ann@example.com>\nSubject: =?utf-8?Q?Caf=C3=A9?=\n"
        'Content-Type: multipart/alternative; boundary="a"\n\n'
        "--a\nContent-Type: text/plain\n\n \n"
        "--a\nContent-Type: text/html\n\n<html><p>Hello</p></html>\n--a--\n"
    ).encode()
    assert file_name(data, 7) == "0000-00-00_0007_ann_Cafe.eml"
    path = tmp_path / "a.eml"
    path.write_bytes(data)
    result = await TextExtractorPlugin().analyze(str(path), "message/rfc822", {})
    assert "From: Ann Lee <ann@example.com>" in result["text"]
    assert result["text"].endswith("\n\nHello")

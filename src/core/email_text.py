"""Decoding of email text and headers, including old messages with a wrong or missing charset."""

import re
from email.header import decode_header
from email.message import Message

from src.core.file_text import decode_text


def read_part_text(part: Message) -> str:
    """Return the text of one message part, or "" if it holds other parts."""
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    return decode_text(payload, part.get_content_charset())


def read_header(msg: Message, name: str) -> str:
    """Return a header, decoding again the ones that the email package can't read."""
    value = str(msg.get(name, ""))
    if "\ufffd" not in value:
        return value
    raw = next(str(v) for key, v in msg.raw_items() if key.lower() == name.lower())
    text = decode_text(raw.encode("utf-8", errors="surrogateescape"))
    text = re.sub(r"\r?\n(?=[ \t])", "", text)
    return "".join(
        chunk if isinstance(chunk, str) else decode_text(chunk, charset)
        for chunk, charset in decode_header(text)
    )

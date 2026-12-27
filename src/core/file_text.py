"""Readers for file types that need only the standard library and BeautifulSoup."""

import codecs
import posixpath
import re
import warnings
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from bs4.dammit import EncodingDetector

# EPUB chapters are XHTML, which the HTML parser reads correctly.
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# Types the scanner detects as something other than text/plain.
TEXT_EXTENSIONS = (
    ".csv",
    ".ics",
    ".ion",  # descript.ion, a list of file descriptions
    ".json",
    ".nfo",
    ".sql",
    ".txt",
    ".url",
    ".vcf",
)
MAX_EPUB_BYTES = 200_000_000
ENCRYPTION_LIST = "META-INF/encryption.xml"


UTF16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)

# Declared charsets to replace with a larger one that old software used under the same name.
WIDER_CHARSETS = {
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "shift_jis": "cp932",
    "x-sjis": "cp932",
}
# Declared charsets that are often wrong, so the content decides instead.
UNRELIABLE_CHARSETS = {"ascii", "cp1252", "iso8859-1", "utf-8", "utf-16", "utf-7"}


def _read_invalid_bytes_as_cp1252(error: UnicodeError) -> tuple[str, int]:
    if not isinstance(error, UnicodeDecodeError):
        raise error
    invalid = error.object[error.start : error.end]
    return invalid.decode("cp1252", errors="replace"), error.end


codecs.register_error("cp1252", _read_invalid_bytes_as_cp1252)


def _is_misread(text: str) -> bool:
    """Tell whether decoded text has at least as many invalid characters as valid non-ASCII ones."""
    invalid = text.count("\ufffd")
    return bool(invalid) and invalid >= len(re.findall(r"[^\x00-\x7f\ufffd]", text))


def decode_text(data: bytes, charset: str | None = None) -> str:
    """Decode UTF-16 with a byte order mark, a reliable declared charset, UTF-8, or cp1252."""
    if data.startswith(UTF16_MARKS):
        return data.decode("utf-16", errors="replace")
    if charset:
        charset = WIDER_CHARSETS.get(charset.lower(), charset)
        try:
            if codecs.lookup(charset).name not in UNRELIABLE_CHARSETS:
                text = data.decode(charset, errors="replace")
                if not _is_misread(text):
                    return text
        except (LookupError, ValueError):
            pass  # Unknown charset
    text = data.decode("utf-8-sig", errors="replace")
    # cp1252 text can contain a valid two-byte UTF-8 character by chance, but not a longer one.
    if _is_misread(text) and not re.search(r"[^\x00-\u07ff\ufffd]", text):
        return data.decode("cp1252", errors="replace")
    # Some files mix both, such as a UTF-8 message that quotes an older one.
    return data.decode("utf-8-sig", errors="cp1252")


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_text_file(file_path: str) -> str:
    """Read a file that has a text extension, or return "" if its content is binary."""
    data = Path(file_path).read_bytes()
    if b"\0" in data and not data.startswith(UTF16_MARKS):
        return ""
    return decode_text(data)


def read_plain_text(file_path: str) -> str:
    """Read a file detected as plain text, which can still contain a few null bytes."""
    return _normalize_newlines(decode_text(Path(file_path).read_bytes()))


def read_html(file_path: str) -> str:
    """Read the text of a web page, using the charset it declares if that is reliable."""
    data = Path(file_path).read_bytes()
    charset = EncodingDetector.find_declared_encoding(data, is_html=True)
    markup = _normalize_newlines(decode_text(data, charset))
    return BeautifulSoup(markup, "html.parser").get_text(separator="\n", strip=True)


def read_epub(file_path: str) -> str:
    """Read the chapters of an EPUB book in reading order, except encrypted ones."""
    with zipfile.ZipFile(file_path) as book:
        if sum(info.file_size for info in book.infolist()) > MAX_EPUB_BYTES:
            raise ValueError("EPUB is too large to read.")
        names = set(book.namelist())

        def find(name: str, tag: str) -> list[dict[str, str]]:
            """Return the attributes of each matching XML element in a file."""
            root = ElementTree.fromstring(book.read(name))
            return [element.attrib for element in root.iterfind(f".//{{*}}{tag}")]

        encrypted = set()
        if ENCRYPTION_LIST in names:
            encrypted = {
                unquote(ref["URI"]) for ref in find(ENCRYPTION_LIST, "CipherReference")
            }

        package = find("META-INF/container.xml", "rootfile")[0]["full-path"]
        files = {item["id"]: item["href"] for item in find(package, "item")}

        chapters = []
        for ref in find(package, "itemref"):
            href = unquote(files.get(ref["idref"], ""))
            name = posixpath.normpath(posixpath.join(posixpath.dirname(package), href))
            if name in names and name not in encrypted:
                body = BeautifulSoup(book.read(name), "html.parser").body
                if body and (text := body.get_text("\n", strip=True)):
                    chapters.append(text)
    return "\n\n".join(chapters)

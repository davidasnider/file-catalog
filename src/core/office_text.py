"""Text extraction for Word, Excel, PowerPoint, Outlook and Write files."""

import logging
import re
import struct
import tempfile
import time
import zipfile
from pathlib import Path

import pytesseract

from src.core.image_file import load_image

logger = logging.getLogger(__name__)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
WRITE_MIME = "application/x-mswrite"

# Record types in old PowerPoint files
PPT_TEXT = {0x0FA0: "utf-16-le", 0x0FA8: "cp1252"}
PPT_MASTER, PPT_SLIDE_LIST = 0x03F8, 0x0FF0
PPT_PROMPT = "Click to edit Master"

WRITE_HEADER = 128
PICTURE_TIMEOUT = 120
# A picture-only .docx can hold hundreds of images; cap the OCR work so one task
# cannot keep a worker busy for hours.
MAX_PICTURES = 50
MAX_PICTURE_BYTES = 20_000_000
# Total time budget for OCR in one file. A worker thread cannot be cancelled mid-run,
# so the budget bounds the whole task to roughly this plus one picture timeout.
TOTAL_OCR_BUDGET = 600
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0e-\x1f]")


def read_docx(file_path: str) -> str:
    """Read the paragraphs and tables of a .docx file in document order."""
    import docx
    from docx.table import Table

    def read_blocks(container) -> str:
        parts = []
        for block in container.iter_inner_content():
            if isinstance(block, Table):
                for row in block.rows:
                    # A merged cell is listed once for each column it covers.
                    cells = {cell._tc: cell for cell in row.cells}
                    texts = [read_blocks(cell).strip() for cell in cells.values()]
                    parts.append(" | ".join(filter(None, texts)))
            else:
                parts.append(block.text)
        return "\n".join(parts)

    return read_blocks(docx.Document(file_path))


def read_docx_pictures(file_path: str) -> str:
    """Read the words in a .docx file's pictures with OCR, for files without other text."""
    texts = []
    with zipfile.ZipFile(file_path) as archive, tempfile.TemporaryDirectory() as folder:
        deadline = time.monotonic() + TOTAL_OCR_BUDGET
        read = 0
        for name in archive.namelist():
            if not name.startswith("word/media/"):
                continue
            # Skip oversized entries, so a crafted zip cannot inflate too much in memory.
            if archive.getinfo(name).file_size > MAX_PICTURE_BYTES:
                continue
            # Bound the count and the total OCR time; a slow or blank scan must not
            # hold the worker for an hour per picture.
            if read >= MAX_PICTURES or time.monotonic() > deadline:
                break
            # Count every attempt: a failed or slow OCR still costs up to the timeout.
            read += 1
            picture = Path(folder, "picture").with_suffix(Path(name).suffix)
            picture.write_bytes(archive.read(name))
            try:
                image = load_image(str(picture))
                texts.append(
                    pytesseract.image_to_string(image, timeout=PICTURE_TIMEOUT).strip()
                )
            except pytesseract.TesseractNotFoundError:
                raise  # Fail the task, so it is tried again once Tesseract is installed
            except Exception as e:
                logger.warning(f"Could not read {name} in {file_path}: {e}")
    return "\n\n".join(filter(None, texts))


def read_ppt(file_path: str) -> str:
    """Read the slide text of an old PowerPoint file, without the template's prompts."""
    import olefile

    with olefile.OleFileIO(file_path) as ole:
        data = ole.openstream("PowerPoint Document").read()

    # Files keep older versions of a slide, so list each text once.
    texts: dict[str, None] = {}

    def read_records(at: int, end: int) -> None:
        while at + 8 <= end:
            options, kind, size = struct.unpack_from("<HHI", data, at)
            at += 8
            if codec := PPT_TEXT.get(kind):
                text = data[at : at + size].decode(codec, errors="replace")
                if not text.startswith(PPT_PROMPT):
                    texts.setdefault(re.sub(r"[\r\x0b]", "\n", text).strip())
            elif options & 15 == 15 and kind != PPT_MASTER:
                # The list numbered 1 holds the template's text, not the slides'.
                if kind != PPT_SLIDE_LIST or options >> 4 != 1:
                    read_records(at, min(end, at + size))
            at += size

    read_records(0, len(data))
    return "\n".join(filter(None, texts))


def read_write(file_path: str) -> str:
    """Read a Windows Write file, without the paragraphs that hold pictures."""
    data = Path(file_path).read_bytes()
    if len(data) < WRITE_HEADER:
        return ""
    end = struct.unpack_from("<I", data, 14)[0]
    text = data[WRITE_HEADER:end].decode("cp1252", errors="replace")
    # Write marks picture paragraphs with a leading \x08. Text paragraphs can hold
    # control characters too (page-number markers and the like), so drop only those
    # characters instead of losing the whole paragraph.
    lines = [
        CONTROL_CHARACTERS.sub("", line)
        for line in text.split("\r\n")
        if not line.startswith("\x08")
    ]
    return "\n".join(lines).replace("\f", "\n")


def read_xlsx(file_path: str) -> str:
    """Read the cell values of every sheet in an .xlsx file, one line per row."""
    import openpyxl

    # openpyxl rejects a path without an Excel extension, but accepts an open file.
    with open(file_path, "rb") as file:
        workbook = openpyxl.load_workbook(file, read_only=True, data_only=True)
        sheets = []
        for sheet in workbook.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                cells = [str(value) for value in row if value is not None]
                if line := " | ".join(cells).strip():
                    rows.append(line)
            if rows:
                sheets.append("\n".join([f"Sheet: {sheet.title}", *rows]))
        workbook.close()
    return "\n\n".join(sheets)


def sample_sheets(text: str, max_chars: int) -> str:
    """Shorten the text from read_xlsx by cutting the end off its longest sheets."""
    sheets = re.split(r"^(?=Sheet: )", text, flags=re.MULTILINE)
    remaining = max_chars
    # Shortest first, so that long sheets can use the space short ones don't need.
    by_length = sorted(range(len(sheets)), key=lambda i: len(sheets[i]))
    for done, i in enumerate(by_length):
        share = remaining // (len(sheets) - done)
        if len(sheets[i]) > share:
            sheets[i] = sheets[i][: max(share - 1, 0)] + "\n"
        remaining -= len(sheets[i])
    return "".join(sheets)


def clean_converted_markdown(markdown: str) -> str:
    """Remove the heading oMLX adds and the placeholders for embedded images."""
    markdown = re.sub(r"\A## Attached file: [^\n]*\n", "", markdown)
    return re.sub(r"!\[[^\]]*\]\(data:[^)]*\)", "", markdown).strip()


def read_damaged_msg(file_path: str) -> str:
    """Read the subject and body straight from an Outlook file's streams.

    Works on files with a damaged index, which extract_msg refuses to open.
    """
    import olefile

    def read(ole, property_id: str) -> str:
        for type_id, encoding in (("001F", "utf-16-le"), ("001E", "cp1252")):
            name = f"__substg1.0_{property_id}{type_id}"
            if ole.exists(name):
                data = ole.openstream(name).read()
                return data.decode(encoding, errors="replace").strip("\0 \r\n")
        return ""

    with olefile.OleFileIO(file_path) as ole:
        subject, body = read(ole, "0037"), read(ole, "1000")
    return "\n\n".join(filter(None, [subject and f"Subject: {subject}", body]))

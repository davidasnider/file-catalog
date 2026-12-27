"""Text extraction for Word, Excel and Outlook files."""

import re

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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

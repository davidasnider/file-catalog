import struct
from unittest.mock import AsyncMock

import docx
import openpyxl
import pytest
from PIL import Image

from src.core.office_text import (
    DOCX_MIME,
    TOTAL_OCR_BUDGET,
    WRITE_MIME,
    XLSX_MIME,
    clean_converted_markdown,
    read_docx_pictures,
    sample_sheets,
)
from src.plugins.text_extractor import TextExtractorPlugin

PPT_MIME = "application/vnd.ms-powerpoint"


@pytest.fixture
def docx_path(tmp_path):
    document = docx.Document()
    document.add_paragraph("Before the table")
    table = document.add_table(rows=1, cols=3)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "Merged"
    table.cell(0, 2).text = "Last"
    table.cell(0, 2).add_table(rows=1, cols=1).cell(0, 0).text = "Nested"
    document.add_paragraph("After the table")
    path = tmp_path / "file.docx"
    document.save(path)
    return str(path)


@pytest.fixture
def converter(monkeypatch):
    provider = AsyncMock()
    monkeypatch.setattr(
        "src.plugins.text_extractor.get_document_provider", lambda: provider
    )
    return provider.convert_document


async def test_docx_uses_the_converter(docx_path, converter):
    converter.return_value = "## Attached file: document.docx\n\nConverted"
    result = await TextExtractorPlugin().analyze(docx_path, DOCX_MIME, {})
    assert result["text"] == "Converted"


@pytest.mark.parametrize(
    "outcome", [ConnectionError("server is down"), "## Attached file: document.docx\n"]
)
async def test_docx_is_read_locally_when_conversion_fails(
    docx_path, converter, outcome
):
    converter.side_effect = [outcome]
    result = await TextExtractorPlugin().analyze(docx_path, DOCX_MIME, {})
    assert result["text"] == "Before the table\nMerged | Last\nNested\nAfter the table"


def test_clean_converted_markdown_drops_embedded_images():
    markdown = "## Attached file: a.docx\n\n![](data:image/png;base64...)\n\n## Title"
    assert clean_converted_markdown(markdown) == "## Title"


@pytest.mark.parametrize(
    "mime_type", ["application/vnd.ms-outlook", "application/x-ole-storage"]
)
async def test_msg_that_extract_msg_cannot_open(mocker, mime_type):
    streams = {
        "__substg1.0_0037001E": "Caf\xe9".encode("cp1252"),
        "__substg1.0_1000001F": "Message text\0".encode("utf-16-le"),
    }
    ole = mocker.patch("olefile.OleFileIO").return_value.__enter__.return_value
    ole.exists.side_effect = streams.__contains__
    ole.openstream.side_effect = lambda name: mocker.Mock(read=lambda: streams[name])
    mocker.patch("extract_msg.openMsg", side_effect=OSError("damaged"))

    result = await TextExtractorPlugin().analyze("/mail/a.msg", mime_type, {})
    assert result["text"] == "Subject: Caf\xe9\n\nMessage text"


@pytest.fixture
def save_workbook(tmp_path):
    def save(rows):
        workbook = openpyxl.Workbook()
        workbook.active.title = "First"
        workbook.create_sheet("Empty")
        last = workbook.create_sheet("Last")
        for row in rows:
            last.append(row)
            workbook.active.append(row)
        path = tmp_path / "file.wrong"
        workbook.save(path)
        return str(path)

    return save


async def test_xlsx_reads_every_sheet(save_workbook):
    path = save_workbook([["Name", None, "Total"], [], ["Caf\xe9", 0, 2.5]])
    result = await TextExtractorPlugin().analyze(path, XLSX_MIME, {})
    rows = "Name | Total\nCaf\xe9 | 0 | 2.5"
    assert result["text"] == f"Sheet: First\n{rows}\n\nSheet: Last\n{rows}"


async def test_xlsx_with_unsaved_results_is_a_failure(save_workbook):
    with pytest.raises(ValueError, match="No text extracted"):
        await TextExtractorPlugin().analyze(save_workbook([["=1+1"]]), XLSX_MIME, {})


def test_sample_sheets_gives_long_sheets_the_space_short_ones_leave():
    text = f"Sheet: A\n{'a' * 500}\n\nSheet: B\nshort\n\nSheet: C\n{'c' * 500}"
    sample = sample_sheets(text, 200)
    assert 195 <= len(sample) <= 200
    assert "Sheet: B\nshort\n" in sample
    assert sample.index("Sheet: A\naaa") < sample.index("Sheet: C\nccc")
    assert sample_sheets(text, 5000) == text


def ppt_record(kind: int, body: bytes, instance: int = 0, container: bool = True):
    options = instance << 4 | (15 if container else 0)
    return struct.pack("<HHI", options, kind, len(body)) + body


async def test_ppt_reads_slides_without_the_template(mocker):
    def text(value: str) -> bytes:
        return ppt_record(0x0FA0, value.encode("utf-16-le"), container=False)

    stream = ppt_record(0x03F8, text("Template"))
    stream += ppt_record(0x0FF0, text("Template list"), instance=1)
    stream += ppt_record(
        0x0FF0, text("Title\rSecond line") + text("Title\rSecond line")
    )
    stream += ppt_record(0x03EE, text("Click to edit Master title style"))
    stream += ppt_record(0x03EE, ppt_record(0x0FA8, b"Caf\xe9", container=False))
    ole = mocker.patch("olefile.OleFileIO").return_value.__enter__.return_value
    ole.openstream.return_value.read.return_value = stream

    result = await TextExtractorPlugin().analyze("a.ppt", PPT_MIME, {})
    assert result["text"] == "Title\nSecond line\nCaf\xe9"


@pytest.mark.parametrize("words", ["Pasted words", ""])
async def test_docx_with_only_a_picture_is_read_with_ocr(
    tmp_path, converter, mocker, words
):
    converter.return_value = ""
    picture = tmp_path / "picture.png"
    Image.new("RGB", (20, 20)).save(picture)
    document = docx.Document()
    document.add_picture(str(picture))
    path = tmp_path / "file.docx"
    document.save(path)
    mocker.patch("pytesseract.image_to_string", return_value=words)

    analysis = TextExtractorPlugin().analyze(str(path), DOCX_MIME, {})
    if words:
        assert (await analysis)["text"] == words
    else:
        with pytest.raises(ValueError, match="No text extracted"):
            await analysis


def write_file(tmp_path, text: bytes) -> str:
    header = b"\x31\xbe".ljust(14, b"\0") + struct.pack("<I", 128 + len(text))
    path = tmp_path / "a.wri"
    path.write_bytes(header.ljust(128, b"\0") + text + b"formatting")
    return str(path)


async def test_write_file_skips_pictures(tmp_path):
    text = b"Caf\xe9\r\n\x08\0picture\r\nSecond line\r\n"
    result = await TextExtractorPlugin().analyze(
        write_file(tmp_path, text), WRITE_MIME, {}
    )
    assert result["text"] == "Caf\xe9\nSecond line"


async def test_write_file_keeps_paragraphs_with_control_characters(tmp_path):
    text = b"Pay\x01load marker\r\nCaf\xe9 \x07page 2\r\n"
    result = await TextExtractorPlugin().analyze(
        write_file(tmp_path, text), WRITE_MIME, {}
    )
    assert result["text"] == "Payload marker\nCaf\xe9 page 2"


def test_docx_picture_ocr_stops_when_the_time_budget_runs_out(tmp_path, mocker):
    document = docx.Document()
    for i in range(2):
        picture = tmp_path / f"picture{i}.png"
        Image.new("RGB", (20, 20)).save(picture)
        document.add_picture(str(picture))
    path = tmp_path / "file.docx"
    document.save(path)
    ocr = mocker.patch("pytesseract.image_to_string", return_value="word")
    # Deadline, first picture check (inside the budget), second check (past it).
    mocker.patch(
        "src.core.office_text.time.monotonic",
        side_effect=[0.0, TOTAL_OCR_BUDGET - 1, TOTAL_OCR_BUDGET + 1],
    )

    text = read_docx_pictures(str(path))

    assert ocr.call_count == 1
    assert text == "word"

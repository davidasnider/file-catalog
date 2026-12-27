from unittest.mock import AsyncMock

import docx
import openpyxl
import pytest

from src.core.office_text import (
    DOCX_MIME,
    XLSX_MIME,
    clean_converted_markdown,
    sample_sheets,
)
from src.plugins.text_extractor import TextExtractorPlugin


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


async def test_xlsx_without_values_has_no_text(save_workbook):
    with pytest.raises(ValueError, match="No text extracted"):
        await TextExtractorPlugin().analyze(save_workbook([]), XLSX_MIME, {})


def test_sample_sheets_gives_long_sheets_the_space_short_ones_leave():
    text = f"Sheet: A\n{'a' * 500}\n\nSheet: B\nshort\n\nSheet: C\n{'c' * 500}"
    sample = sample_sheets(text, 200)
    assert 195 <= len(sample) <= 200
    assert "Sheet: B\nshort\n" in sample
    assert sample.index("Sheet: A\naaa") < sample.index("Sheet: C\nccc")
    assert sample_sheets(text, 5000) == text

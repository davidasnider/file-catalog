import zipfile

import pytest

from src.plugins.text_extractor import TextExtractorPlugin


@pytest.mark.parametrize(
    "name, mime_type, data",
    [
        ("a.json", "application/json", '{"name": "Café"}'.encode()),
        ("a.csv", "text/csv", '{"name": "Café"}'.encode("cp1252")),
        ("a.txt", "text/csv", '{"name": "Café"}'.encode()),
        ("descript.ion", "text/csv", '{"name": "Café"}'.encode()),
        ("a.vcf", "text/vcard", '{"name": "Café"}'.encode("cp1252")),
        ("a.url", "application/x-wine-extension-ini", '{"name": "Café"}'.encode()),
        ("a.xls", "application/vnd.ms-excel", '{"name": "Café"}'.encode()),
        ("a.SQL", "application/x-sql", '{"name": "Café"}'.encode("utf-16")),
    ],
)
async def test_text_file_encodings(tmp_path, name, mime_type, data):
    path = tmp_path / name
    path.write_bytes(data)
    result = await TextExtractorPlugin().analyze(str(path), mime_type, {})
    assert result["text"] == '{"name": "Café"}'


async def test_binary_file_with_a_text_extension_is_not_read_as_text(tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes(b"\x01\x00\x02")
    result = await TextExtractorPlugin().analyze(str(path), "text/csv", {})
    assert result["text"] == ""

    path = path.rename(tmp_path / "a.xls")
    with pytest.raises(ValueError, match="No text extracted"):
        await TextExtractorPlugin().analyze(str(path), "application/vnd.ms-excel", {})


async def test_epub_chapters_are_read_in_order_without_encrypted_ones(tmp_path):
    files = {
        "META-INF/container.xml": '<c xmlns="urn:c"><rootfile full-path="OPS/b.opf"/></c>',
        "META-INF/encryption.xml": '<e xmlns="urn:e"><CipherReference URI="OPS/c.xhtml"/></e>',
        "OPS/b.opf": """<o:package xmlns:o="urn:o">
            <o:item id="two" href="b.xhtml"/><o:item id="one" href="a%201.xhtml"/>
            <o:item id="three" href="c.xhtml"/>
            <o:itemref idref="one"/><o:itemref idref="two"/><o:itemref idref="three"/>
            </o:package>""",
        "OPS/a 1.xhtml": "<html><head><title>Skip</title></head><body>First</body></html>",
        "OPS/b.xhtml": "<html><body><p>Second</p></body></html>",
        "OPS/c.xhtml": "<html><body>Scrambled</body></html>",
    }
    path = tmp_path / "book.epub"
    with zipfile.ZipFile(path, "w") as book:
        for name, content in files.items():
            book.writestr(name, content)
    result = await TextExtractorPlugin().analyze(str(path), "application/epub+zip", {})
    assert result["text"] == "First\n\nSecond"


@pytest.mark.parametrize(
    "data, expected",
    [
        ("“Café”\r\nend\rlast".encode("cp1252"), "“Café”\nend\nlast"),
        ("“Café”".encode("utf-16"), "“Café”"),
        ("“Café”".encode("utf-8-sig"), "“Café”"),
        # Mostly UTF-8, with one cp1252 byte
        ("“Café” ".encode() + b"\xe9", "“Café” é"),
        # Mostly cp1252, with one long UTF-8 character
        ("é é ".encode("cp1252") + "’".encode(), "é é ’"),
        # One pair of cp1252 characters that is also valid UTF-8
        ("Ã© é é".encode("cp1252"), "Ã© é é"),
        ("nul\0 Café".encode(), "nul\0 Café"),
    ],
)
async def test_plain_text_encodings(tmp_path, data, expected):
    path = tmp_path / "a.txt"
    path.write_bytes(data)
    result = await TextExtractorPlugin().analyze(str(path), "text/plain", {})
    assert result["text"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "declared, data, expected",
    [
        (None, "“café”".encode("cp1252"), "“café”"),
        ("utf-8", "“café”".encode("cp1252"), "“café”"),
        ("iso-8859-1", "“café”".encode("cp1252"), "“café”"),
        ("iso-8859-1", "“café”".encode(), "“café”"),
        ("utf-16", b"plain", "plain"),
        ("no-such-charset", "café".encode("cp1252"), "café"),
        ("iso-2022-jp", "日本語".encode("iso-2022-jp"), "日本語"),
        ("x-sjis", "日本語".encode("cp932"), "日本語"),
        ("big5", "“café”".encode("cp1252"), "“café”"),
    ],
)
async def test_html_encodings(tmp_path, declared, data, expected):
    path = tmp_path / "page.html"
    meta = f'<meta charset="{declared}">'.encode() if declared else b""
    path.write_bytes(b"<html>" + meta + b"<p>" + data + b"</p></html>")
    result = await TextExtractorPlugin().analyze(str(path), "text/html", {})
    assert result["text"] == expected

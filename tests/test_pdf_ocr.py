import itertools

import pytesseract
import pytest
from PIL import Image, ImageDraw

from src.plugins import text_extractor
from src.plugins.text_extractor import TextExtractorPlugin


@pytest.fixture
def scanned_pdf(tmp_path):
    path = tmp_path / "scan.pdf"
    page = Image.new("RGB", (200, 200), "white")
    page.save(path, save_all=True, append_images=[page, page])
    return str(path)


async def test_scanned_pdf_uses_ocr_and_skips_a_failed_page(scanned_pdf, mocker):
    mocker.patch(
        "pytesseract.image_to_string",
        side_effect=["Page one\n", RuntimeError("timeout"), "Page three"],
    )
    result = await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})
    assert result["text"] == "Page one\n\nPage three"


async def test_ocr_reads_real_words(tmp_path):
    """Runs Tesseract itself. `make install` installs it."""
    path = tmp_path / "sign.png"
    picture = Image.new("RGB", (700, 120), "white")
    ImageDraw.Draw(picture).text((20, 20), "Harbor Street", "black", font_size=64)
    picture.save(path)
    result = await TextExtractorPlugin().analyze(str(path), "image/png", {})
    assert result["text"].strip() == "Harbor Street"


@pytest.mark.parametrize("mime_type", ["application/pdf", "image/png"])
async def test_missing_tesseract_fails_the_task(scanned_pdf, mocker, mime_type):
    mocker.patch("src.plugins.text_extractor.load_image")
    mocker.patch(
        "pytesseract.image_to_string", side_effect=pytesseract.TesseractNotFoundError
    )
    with pytest.raises(pytesseract.TesseractNotFoundError):
        await TextExtractorPlugin().analyze(scanned_pdf, mime_type, {})


async def test_page_render_failure_skips_only_that_page(scanned_pdf, mocker):
    """A damaged page that fails to render must not abort OCR for the whole PDF."""

    def fake_to_image(self, **kwargs):
        if self.page_number == 2:
            raise ValueError("damaged page")
        return mocker.MagicMock(original=Image.new("RGB", (10, 10)))

    mocker.patch("pdfplumber.page.Page.to_image", fake_to_image)
    mocker.patch(
        "pytesseract.image_to_string",
        side_effect=["Page one", "Page three"],
    )
    result = await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})
    assert result["text"] == "Page one\n\nPage three"


async def test_pdf_with_text_skips_ocr(scanned_pdf, mocker):
    mocker.patch("pdfplumber.page.Page.extract_text", return_value="Real text")
    ocr = mocker.patch("pytesseract.image_to_string")
    result = await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})
    assert result["text"].startswith("Real text")
    ocr.assert_not_called()


async def test_mixed_pdf_ocrs_only_pages_without_text(scanned_pdf, mocker):
    """A typed cover page must not suppress OCR on the scanned pages after it."""
    mocker.patch(
        "pdfplumber.page.Page.extract_text",
        side_effect=["Typed cover page", None, None],
    )
    ocr = mocker.patch(
        "pytesseract.image_to_string",
        side_effect=["Scanned page two", "Scanned page three"],
    )
    result = await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})
    assert (
        result["text"] == "Typed cover page\n\nScanned page two\n\nScanned page three"
    )
    assert ocr.call_count == 2


async def test_ocr_total_budget_stops_ocr_on_long_scans(scanned_pdf, mocker):
    """OCR must stop once the total time budget is exhausted."""
    fake_time = mocker.patch.object(text_extractor, "time")
    # Advance the clock by half the budget on every check: the first page is
    # OCR'd, later pages fall outside the deadline.
    fake_time.monotonic.side_effect = itertools.count(
        0, step=text_extractor._OCR_TOTAL_BUDGET_SECONDS // 2
    )
    ocr = mocker.patch("pytesseract.image_to_string", side_effect=["Page one"])
    result = await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})
    assert result["text"] == "Page one"
    assert ocr.call_count == 1


def ocr_data(*words: tuple[str, int]) -> dict:
    return {"text": [word for word, _ in words], "conf": [conf for _, conf in words]}


@pytest.mark.parametrize("damaged", [False, True])
async def test_pdf_with_only_pictures_has_nothing_to_read(tmp_path, mocker, damaged):
    path = tmp_path / "photo.pdf"
    Image.linear_gradient("L").save(path)
    mocker.patch("pytesseract.image_to_string", return_value="")
    noise = ocr_data(*[("noise", 20)] * 9, ("", -1), ("I", 95))
    data = mocker.patch("pytesseract.image_to_data", return_value=noise)
    if damaged:
        data.side_effect = RuntimeError("timeout")
        with pytest.raises(ValueError, match="No text extracted"):
            await TextExtractorPlugin().analyze(str(path), "application/pdf", {})
    else:
        result = await TextExtractorPlugin().analyze(str(path), "application/pdf", {})
        assert result["text"] == ""


async def test_page_without_words_is_turned(tmp_path, mocker):
    path = tmp_path / "sideways.pdf"
    Image.linear_gradient("L").save(path)
    clear = ocr_data(*[("harbor", 95)] * 5)
    mocker.patch("pytesseract.image_to_data", side_effect=[ocr_data(), clear])
    mocker.patch("pytesseract.image_to_string", side_effect=["", "harbor text"])
    result = await TextExtractorPlugin().analyze(str(path), "application/pdf", {})
    assert result["text"] == "harbor text"


async def test_page_that_is_drawn_empty_is_a_failure(scanned_pdf, mocker):
    mocker.patch("pytesseract.image_to_string", return_value="")
    with pytest.raises(ValueError, match="No text extracted"):
        await TextExtractorPlugin().analyze(scanned_pdf, "application/pdf", {})

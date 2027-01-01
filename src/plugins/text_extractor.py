import logging
import asyncio
import re
import shutil
import threading
import time
from typing import Dict, Any
import pdfplumber
import pytesseract
import xlrd
from hachoir.parser import createParser
from hachoir.metadata import extractMetadata

from src.core.access_text import DATABASE_EXTENSIONS, read_database
from src.core.dbase_text import DBASE_EXTENSIONS, read_dbase
from src.core.email_text import read_header, read_part_text
from src.core.file_text import (
    TEXT_EXTENSIONS,
    read_epub,
    read_html,
    read_plain_text,
    read_text_file,
)
from src.core.legacy_text import LEGACY_EXTENSIONS, read_legacy_file
from src.core.outlook_mailbox import MAILBOX_EXTENSIONS, list_mailbox
from src.core.plugin_registry import AnalyzerBase, register_analyzer
from src.core.analyzer_names import TEXT_EXTRACTOR_NAME
from src.core.office_text import (
    DOCX_MIME,
    WRITE_MIME,
    XLSX_MIME,
    clean_converted_markdown,
    read_damaged_msg,
    read_docx,
    read_docx_pictures,
    read_ppt,
    read_write,
    read_xlsx,
)
from src.core.image_file import load_image
from src.core.onenote_text import ONENOTE_MIME, read_onenote
from src.core.unread_text import find_unread_reason
from src.llm.factory import get_document_provider

logger = logging.getLogger(__name__)

SUPPORTED_IMAGE_TYPES = {
    "image/jpeg",
    "image/png",
    "image/bmp",
    "image/tiff",
    "image/gif",
    "image/webp",
    "image/vnd.adobe.photoshop",
    "image/svg+xml",
    "image/x-canon-crw",
    "image/x-pict",
}


ODS_MIME = "application/vnd.oasis.opendocument.spreadsheet"

# PDFium, which draws the pages, isn't thread-safe.
_PDF_RENDER_LOCK = threading.Lock()

# Per-page Tesseract timeout, plus a total budget so one very long scan
# cannot hold a worker thread for hours.
_OCR_PAGE_TIMEOUT = 120
_OCR_TOTAL_BUDGET_SECONDS = 30 * 60


# Programs that print the text of an old Word file, best first. macOS includes textutil.
_DOC_READERS = (
    ("antiword", "-t"),
    (
        "textutil",
        *("-convert", "txt", "-stdout", "-noload"),
        *("-format", "doc", "-encoding", "UTF-8"),
    ),
)


async def _read_doc(file_path: str) -> str:
    """Return the text from the first program that finds any, or ""."""
    readers = [args for args in _DOC_READERS if shutil.which(args[0])]
    if not readers:
        logger.warning(f"Skipping {file_path}: install antiword to read .doc files.")
    for args in readers:
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                file_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            # Corrupt documents can hang the program
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        except asyncio.TimeoutError:
            logger.error(f"{args[0]} TIMED OUT for {file_path}")
            proc.kill()
            await proc.wait()
            continue
        except Exception as e:
            logger.error(f"Failed to run {args[0]} for {file_path}: {e}")
            continue
        text = stdout.decode("utf-8", errors="replace")
        if proc.returncode == 0 and text.strip():
            return text
        logger.warning(
            f"{args[0]} found no text in {file_path} (code {proc.returncode}): "
            f"{stderr.decode('utf-8', errors='replace')}"
        )
    return ""


# Tesseract finds "words" in photos too, but isn't confident about them.
_MIN_TURNED_WORDS = 5
_MIN_WORD_CONFIDENCE = 70


def _count_clear_words(image) -> int:
    """Count the words of three letters or more that Tesseract is confident about."""
    data = pytesseract.image_to_data(
        image, timeout=_OCR_PAGE_TIMEOUT, output_type=pytesseract.Output.DICT
    )
    return sum(
        float(confidence) >= _MIN_WORD_CONFIDENCE
        and re.search(r"[^\W\d_]{3}", word) is not None
        for word, confidence in zip(data["text"], data["conf"])
    )


def _ocr_page(page) -> str | None:
    """OCR a single PDF page; returns None if rendering or Tesseract fails."""
    try:
        with _PDF_RENDER_LOCK:
            image = page.to_image(resolution=200).original
        text = pytesseract.image_to_string(image, timeout=_OCR_PAGE_TIMEOUT).strip()
        if text:
            return text
        low, high = image.convert("L").getextrema()
        if low == high:
            # A page that has content but is drawn empty is damaged, not blank.
            return None if page.objects else ""
        for angle in (90, 270, 180):
            turned = image.rotate(angle, expand=True)
            if _count_clear_words(turned) >= _MIN_TURNED_WORDS:
                return pytesseract.image_to_string(
                    turned, timeout=_OCR_PAGE_TIMEOUT
                ).strip()
        return ""
    except pytesseract.TesseractNotFoundError:
        raise  # Fail the task, so it is tried again once Tesseract is installed
    except (
        RuntimeError,
        ValueError,
        OSError,
    ) as e:  # Render error, timeout, or Tesseract failure
        logger.warning(f"OCR failed on page {page.page_number}: {e}")
        return None


@register_analyzer(name=TEXT_EXTRACTOR_NAME, depends_on=[], version="1.10")
class TextExtractorPlugin(AnalyzerBase):
    """
    Extracts raw text from common document types (PDFs, docs) and images (OCR).
    """

    def should_run(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> bool:
        # Audio and Video are handled by specialized transcribers/analyzers
        if mime_type.startswith(("audio/", "video/")):
            return False

        # Only SpreadsheetAnalyzer reads these. Failing here would fail the document.
        if mime_type == ODS_MIME or file_path.lower().endswith(".ods"):
            return False

        return True

    async def _extract_docx(self, file_path: str) -> str:
        """Convert with the endpoint's MarkItDown, or read the file here if that fails."""
        provider = get_document_provider()
        if not isinstance(provider, str):
            try:
                markdown = await provider.convert_document(file_path, DOCX_MIME)
                if text := clean_converted_markdown(markdown):
                    return text
            except Exception as e:
                logger.warning(f"MarkItDown failed for {file_path}: {e}")
        text = await asyncio.to_thread(read_docx, file_path)
        return text.strip() or await asyncio.to_thread(read_docx_pictures, file_path)

    async def analyze(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Extract text based on the detected MIME type."""
        logger.info(f"Extracting text for {file_path}")

        extracted_text = ""
        nothing_to_read = False

        try:
            if mime_type == "text/plain":
                extracted_text = await asyncio.to_thread(read_plain_text, file_path)
            elif mime_type == "text/html":
                extracted_text = await asyncio.to_thread(read_html, file_path)
            elif mime_type == "application/pdf":

                def _parse_pdf():
                    with pdfplumber.open(file_path) as pdf:
                        pages_text = []
                        ocr_deadline = None  # Set when the first page needs OCR.
                        budget_exhausted_logged = False
                        all_pages_read = bool(pdf.pages)
                        for page in pdf.pages:
                            try:
                                text = page.extract_text()
                                if not text:
                                    # OCR pages without a text layer on their own, so
                                    # mixed PDFs (typed cover plus scanned pages) keep
                                    # all of their content.
                                    if ocr_deadline is None:
                                        ocr_deadline = (
                                            time.monotonic() + _OCR_TOTAL_BUDGET_SECONDS
                                        )
                                    if time.monotonic() < ocr_deadline:
                                        text = _ocr_page(page)
                                        all_pages_read &= text is not None
                                    elif not budget_exhausted_logged:
                                        budget_exhausted_logged = True
                                        all_pages_read = False
                                        logger.warning(
                                            f"OCR time budget of "
                                            f"{_OCR_TOTAL_BUDGET_SECONDS}s exhausted "
                                            f"for {file_path}; skipping OCR on the "
                                            f"remaining pages."
                                        )
                                if text:
                                    pages_text.append(text)
                            finally:
                                # Release the page so memory doesn't grow on long scans.
                                page.close()
                        return "\n\n".join(pages_text), all_pages_read

                # Without text, a PDF whose pages were all read holds only pictures.
                extracted_text, nothing_to_read = await asyncio.to_thread(_parse_pdf)
            elif mime_type == DOCX_MIME:
                extracted_text = await self._extract_docx(file_path)
            elif mime_type == XLSX_MIME:
                extracted_text = await asyncio.to_thread(read_xlsx, file_path)
            elif mime_type in SUPPORTED_IMAGE_TYPES:
                logger.info(f"Running OCR on {file_path}")
                try:

                    def _run_ocr():
                        return pytesseract.image_to_string(load_image(file_path))

                    extracted_text = await asyncio.to_thread(_run_ocr)
                except pytesseract.TesseractNotFoundError:
                    raise  # Not a problem with the picture, so the task must be retried
                except Exception as e:
                    logger.warning(f"Pytesseract failed for {file_path}: {e}")
                    return {
                        "text": "",
                        "extracted": False,
                        "error": f"OCR failed: {e}",
                        "source": TEXT_EXTRACTOR_NAME,
                    }
            elif mime_type == "text/rtf":
                from striprtf.striprtf import rtf_to_text

                def _read_rtf():
                    with open(file_path, "r", encoding="utf-8", errors="replace") as f:
                        return rtf_to_text(f.read())

                extracted_text = await asyncio.to_thread(_read_rtf)
            elif mime_type == "application/mbox":
                import contextlib
                from src.core.mbox_utils import RobustMbox

                def _parse_mbox():
                    with contextlib.closing(RobustMbox(file_path)) as mbox:
                        texts = []
                        for msg in mbox:
                            if msg.is_multipart():
                                for part in msg.walk():
                                    if part.get_content_type() == "text/plain":
                                        texts.append(read_part_text(part))
                            else:
                                texts.append(read_part_text(msg))
                        return "\n\n".join(filter(None, texts))

                extracted_text = await asyncio.to_thread(_parse_mbox)
            elif file_path.lower().endswith(MAILBOX_EXTENSIONS):
                extracted_text = await asyncio.to_thread(list_mailbox, file_path)
            elif mime_type == "application/vnd.ms-outlook" or (
                # A damaged Outlook file is detected only as a generic OLE file.
                mime_type == "application/x-ole-storage"
                and file_path.lower().endswith(".msg")
            ):
                import extract_msg

                def _parse_msg():
                    try:
                        with extract_msg.openMsg(file_path) as msg:
                            if msg.body and msg.body.strip():
                                return msg.body
                    except Exception as e:
                        logger.warning(f"extract_msg failed for {file_path}: {e}")
                    return read_damaged_msg(file_path)

                extracted_text = await asyncio.to_thread(_parse_msg)
            elif mime_type == "chemical/x-cdx":

                def _read_cdx():
                    with open(file_path, "rb") as f:
                        content = f.read()
                    # Extract printable strings as a fallback for binary CDX files (ASCII range)
                    strings = re.findall(b"[\x20-\x7e]{4,}", content)
                    return "\n".join(
                        [s.decode("ascii", errors="ignore") for s in strings]
                    )

                extracted_text = await asyncio.to_thread(_read_cdx)
            elif mime_type == "application/msword":
                extracted_text = await _read_doc(file_path)
            elif mime_type == "application/vnd.ms-excel":
                try:

                    def _parse_excel():
                        workbook = xlrd.open_workbook(file_path)
                        all_text = []
                        for sheet in workbook.sheets():
                            all_text.append(f"Sheet: {sheet.name}")
                            for row_idx in range(sheet.nrows):
                                row_values = [
                                    str(val)
                                    for val in sheet.row_values(row_idx)
                                    if val is not None
                                ]
                                all_text.append(" ".join(row_values))
                        return "\n".join(all_text)

                    extracted_text = await asyncio.to_thread(_parse_excel)
                except Exception as e:
                    logger.warning(f"xlrd failed for {file_path}: {e}")
                    # Some programs save plain text with an .xls extension.
                    extracted_text = await asyncio.to_thread(read_text_file, file_path)
            elif mime_type in (
                "application/vnd.ms-powerpoint",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ):
                try:

                    def _parse_powerpoint():
                        if (
                            mime_type
                            == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
                        ):
                            from pptx import Presentation

                            prs = Presentation(file_path)
                            full_text = []
                            for slide in prs.slides:
                                for shape in slide.shapes:
                                    if hasattr(shape, "text"):
                                        full_text.append(shape.text)
                            return "\n".join(full_text)
                        else:
                            try:
                                if text := read_ppt(file_path):
                                    return text
                            except Exception as e:
                                logger.warning(f"No slides read in {file_path}: {e}")
                            parser = createParser(file_path)
                            if parser:
                                with parser:
                                    metadata = extractMetadata(parser)
                                    if metadata:
                                        plaintext = metadata.exportPlaintext()
                                        if isinstance(plaintext, str):
                                            return plaintext
                                        else:
                                            try:
                                                return "\n".join(plaintext)
                                            except TypeError:
                                                return str(plaintext)
                                    else:
                                        logger.warning(
                                            f"No metadata found for {file_path}"
                                        )
                                        return ""
                            else:
                                logger.warning(f"Hachoir could not parse {file_path}")
                                return ""

                    extracted_text = await asyncio.to_thread(_parse_powerpoint)
                except Exception as e:
                    logger.error(f"PowerPoint extraction failed for {file_path}: {e}")
                    extracted_text = ""
            elif mime_type == "message/rfc822":
                import email
                from email import policy

                try:

                    def _read_rfc822():
                        with open(file_path, "rb") as f:
                            return email.message_from_binary_file(
                                f, policy=policy.default
                            )

                    msg = await asyncio.to_thread(_read_rfc822)
                    subject = read_header(msg, "subject")
                    from_addr = read_header(msg, "from")
                    to_addr = read_header(msg, "to")
                    date = msg.get("date", "")

                    body = ""
                    if msg.is_multipart():
                        for part in msg.walk():
                            ctype = part.get_content_type()
                            if ctype == "text/plain":
                                # Some programs add a blank text to an HTML email.
                                if text := read_part_text(part).strip():
                                    body = text
                                    break
                            elif ctype == "text/html" and not body:
                                body = read_part_text(part)
                    else:
                        body = read_part_text(msg)

                    # Clean HTML from body if it is an HTML body
                    body_str = body.strip()
                    if body_str.lower().startswith(
                        (
                            "<html",
                            "<!doctype html",
                            "<x-html",
                        )
                    ):
                        try:
                            from bs4 import BeautifulSoup

                            soup = BeautifulSoup(body_str, "html.parser")
                            body_str = soup.get_text(separator="\n", strip=True)
                        except Exception:
                            pass

                    extracted_text = f"Subject: {subject}\nFrom: {from_addr}\nTo: {to_addr}\nDate: {date}\n\n{body_str}"
                except Exception as e:
                    logger.error(f"Email parsing failed for {file_path}: {e}")
                    extracted_text = ""
            elif mime_type == "application/vnd.wordperfect":
                try:
                    # Legacy WordPerfect files are complex; without wpd2text,
                    # we perform a robust string extraction as a fallback.
                    def _read_wp():
                        with open(file_path, "rb") as f:
                            content = f.read()
                        # Extract printable sequences of 4+ characters
                        strings = re.findall(b"[\x20-\x7e]{4,}", content)
                        extracted_text = "\n".join(
                            [s.decode("ascii", errors="ignore") for s in strings]
                        )
                        return extracted_text, len(strings)

                    extracted_text, num_strings = await asyncio.to_thread(_read_wp)
                    logger.info(
                        f"Extracted {num_strings} strings from WordPerfect file"
                    )
                except Exception as e:
                    logger.error(
                        f"WordPerfect raw extraction failed for {file_path}: {e}"
                    )
                    extracted_text = ""
            elif mime_type == WRITE_MIME:
                extracted_text = await asyncio.to_thread(read_write, file_path)
            elif file_path.lower().endswith(DATABASE_EXTENSIONS):
                extracted_text = await asyncio.to_thread(read_database, file_path)
            elif file_path.lower().endswith(".epub"):
                extracted_text = await asyncio.to_thread(read_epub, file_path)
            elif file_path.lower().endswith(DBASE_EXTENSIONS):
                extracted_text = await asyncio.to_thread(read_dbase, file_path)
            elif file_path.lower().endswith(TEXT_EXTENSIONS):
                extracted_text = await asyncio.to_thread(read_text_file, file_path)
            elif file_path.lower().endswith(LEGACY_EXTENSIONS):
                extracted_text = await asyncio.to_thread(read_legacy_file, file_path)
            elif mime_type == ONENOTE_MIME or file_path.lower().endswith(".one"):
                extracted_text = await asyncio.to_thread(read_onenote, file_path)
            else:
                # The check below decides whether this is a failure.
                logger.debug(
                    f"Skipping text extraction for unsupported mime type: {mime_type}"
                )

            extracted_content = extracted_text.strip()
            is_extracted = bool(extracted_content)

            if (
                not is_extracted
                and not nothing_to_read
                and mime_type not in SUPPORTED_IMAGE_TYPES
            ):
                unread = await asyncio.to_thread(
                    find_unread_reason, file_path, mime_type
                )
                if unread:
                    raise ValueError(
                        f"No text extracted (MIME: {mime_type or 'unknown'}): {unread}"
                    )
                logger.info(f"Nothing to read in {file_path} ({mime_type})")

            return {
                "text": extracted_content,
                "extracted": is_extracted,
                "source": TEXT_EXTRACTOR_NAME,
            }

        except Exception as e:
            logger.error(f"Failed to extract text from {file_path}: {e}")
            raise

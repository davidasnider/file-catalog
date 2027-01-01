import os
import magic
import mimetypes
import logging

logger = logging.getLogger(__name__)


# Types libmagic gets wrong for files with these extensions, and the right type.
_WRONG_TYPES = {
    (".blf", "image/x-tga"): "application/octet-stream",  # Windows registry log
    (".dfm", "image/jxl"): "application/octet-stream",  # Delphi form
    (".doc", "application/msword"): "text/plain",  # Only if it holds text, see below
    (".fpt", "application/x-adobe-aco"): "application/x-fpt",
    (".fpt", "application/x-tex-tfm"): "application/x-fpt",
    (".iwa", "image/x-atari-degas"): "application/octet-stream",  # iWork document part
    (".msg", "application/x-ole-storage"): "application/vnd.ms-outlook",
    (".pe3", "image/x-ulead-imaginfo"): "application/octet-stream",  # Thumbnail index
    (".pe3", "image/x-ulead-pe3"): "application/octet-stream",
    (".png", "image/png"): "text/plain",  # Only if it holds text, see below
    (".pst", "application/vnd.ms-outlook"): "application/vnd.ms-outlook-pst",
    (".pub", "application/x-mspublisher"): "text/plain",  # A public key, if text
    (".regtrans-ms", "image/x-tga"): "application/octet-stream",  # Windows registry log
    (".txt", "application/vnd.hp-hpgl"): "text/plain",
    (".txt", "application/x-appleworks3"): "text/plain",
    (".txt", "application/x-bytecode.python"): "text/plain",
    (".txt", "application/x-wine-extension-ini"): "text/plain",
    (".txt", "message/news"): "text/plain",
}


def correct_mime_type(file_path: str, mime_type: str) -> str:
    """Replace a type that is known to be wrong for the file's extension."""
    extension = os.path.splitext(file_path)[1].lower()
    mime_type_lower = mime_type.lower()
    # libmagic can take an email for the web page or code in its text.
    if extension == ".eml" and (
        mime_type_lower.startswith("text/")
        or mime_type_lower == "application/javascript"
    ):
        return "message/rfc822"
    corrected = _WRONG_TYPES.get((extension, mime_type_lower))
    if corrected == "text/plain":
        try:
            with open(file_path, "rb") as f:
                if b"\0" in f.read(8192):
                    return mime_type  # Binary data, not text
        except OSError:
            return mime_type
    return corrected or mime_type


def detect_file_type(file_path: str) -> str:
    """
    Robustly detect the MIME type of a file.

    1. Primary method: libmagic (examines file contents/headers)
    2. Fallback method: mimetypes (examines file extension)
    3. Default: application/octet-stream

    Args:
        file_path (str): The absolute path to the file.

    Returns:
        str: The detected MIME type.
    """
    if not os.path.exists(file_path):
        logger.warning(f"File not found for type detection: {file_path}")
        return "application/octet-stream"

    mime_type = None

    try:
        # 1. Use libmagic as the primary source of truth
        mime_type = magic.from_file(file_path, mime=True)

        # FIX: If magic says it's a mailbox but it has a .txt extension, override it.
        # libmagic often misidentifies text files starting with "From " as mbox.
        if mime_type == "application/mbox" and file_path.lower().endswith(".txt"):
            mime_type = "text/plain"

        # libmagic sometimes misidentifies .wma audio files as video/x-ms-asf
        if file_path.lower().endswith(".wma"):
            return "audio/x-ms-wma"

        # libmagic sometimes returns text/plain for things that are more specific
        if mime_type != "text/plain" and mime_type != "application/octet-stream":
            return correct_mime_type(file_path, mime_type)

    except Exception as e:
        logger.error(f"Error using libmagic on {file_path}: {e}")

    # 2. Fallback to mimetypes if libmagic failed or returned a generic type
    try:
        fallback_type, _ = mimetypes.guess_type(file_path)
        if fallback_type:
            # If magic said plain text but we have a more specific extension, use the extension
            if mime_type == "text/plain":
                return correct_mime_type(file_path, fallback_type)

            if not mime_type or mime_type == "application/octet-stream":
                return fallback_type
    except Exception as e:
        logger.error(f"Error using mimetypes on {file_path}: {e}")

    # 3. Return what libmagic gave us if we got here, or the ultimate fallback
    return mime_type or "application/octet-stream"

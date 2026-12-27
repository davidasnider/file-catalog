"""Find files that need a password, from their structure and without trying passwords."""

import mmap
import re
import struct
import zipfile
from collections import Counter
from math import log2
from pathlib import Path

import olefile

NEEDS_PASSWORD = "needs_password"  # pragma: allowlist secret
SUSPECTED = "suspected"
LOCK_LEVELS = (NEEDS_PASSWORD, SUSPECTED)

CERTIFICATE_EXTENSIONS = {".pfx", ".p12"}

# Files that are locked by design, recognized by how they start.
LOCKED_SIGNATURES = {
    b"-----BEGIN PGP MESSAGE-----": "PGP encrypted message",
    b"-----BEGIN ENCRYPTED PRIVATE KEY-----": "Encrypted private key",
    b"\x03\xd9\xa2\x9a": "KeePass password database",
    b"encrcdsa": "Encrypted disk image",
}
# Formats that start with a known signature, so one that is random data isn't intact.
SIGNED_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
    ".7z",
    ".rar",
    ".mdb",
    ".accdb",
}
KNOWN_STARTS = (
    b"%PDF",
    b"PK",
    olefile.MAGIC,
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!",
    b"\x00\x01\x00\x00Standard ",
)
SAMPLE_BYTES = 65_536
MAX_GLOBALS_BYTES = 1_048_576  # FILEPASS is near the start of an Excel workbook
RANDOM_ENTROPY = 7.95  # Bits per byte. Encrypted data is close to 8.

Lock = tuple[str, str]  # Level (NEEDS_PASSWORD or SUSPECTED) and what was found


def find_lock(file_path: str) -> Lock | None:
    """Return how a file is locked, or None if it opens without a password."""
    with open(file_path, "rb") as file:
        start = file.read(SAMPLE_BYTES)
    for signature, reason in LOCKED_SIGNATURES.items():
        if start.startswith(signature):
            return NEEDS_PASSWORD, reason
    if b"%PDF-" in start[:1024]:
        return _pdf_lock(file_path)
    if start.startswith(olefile.MAGIC):
        return _ole_lock(file_path)
    if start.startswith(b"PK"):
        return _zip_lock(file_path)
    if start.startswith(b"7z\xbc\xaf\x27\x1c"):
        return _7z_lock(file_path)
    if start.startswith(b"Rar!"):
        return _rar_lock(start)
    if start[4:19] in (b"Standard Jet DB", b"Standard ACE DB"):
        return _access_lock(start)
    extension = Path(file_path).suffix.lower()
    if extension in CERTIFICATE_EXTENSIONS and start.startswith(b"\x30"):
        return SUSPECTED, "Certificate and private key, which usually have a password"
    if (
        extension in SIGNED_EXTENSIONS
        and not start.startswith(KNOWN_STARTS)
        and _entropy(start) > RANDOM_ENTROPY
    ):
        return SUSPECTED, "The content looks encrypted"
    return None


def _entropy(data: bytes) -> float:
    """Bits of information per byte. Too little data can't look random."""
    return -sum(n / len(data) * log2(n / len(data)) for n in Counter(data).values())


def _pdf_lock(file_path: str) -> Lock | None:
    with open(file_path, "rb") as file:
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if data.find(b"/Encrypt") < 0:
                return None

        from pdfminer.pdfdocument import (
            PDFDocument,
            PDFEncryptionError,
            PDFPasswordIncorrect,
        )
        from pdfminer.pdfparser import PDFParser

        try:
            # Many PDFs only restrict printing or copying. They open with no password.
            PDFDocument(PDFParser(file))
        except PDFPasswordIncorrect:
            return NEEDS_PASSWORD, "Password-protected PDF"
        except PDFEncryptionError:
            return SUSPECTED, "PDF with an unsupported kind of encryption"
    return None


def _zip_lock(file_path: str) -> Lock | None:
    with zipfile.ZipFile(file_path) as archive:
        members = [info for info in archive.infolist() if not info.is_dir()]
        locked = sum(info.flag_bits & 1 for info in members)
        if locked:
            return (
                NEEDS_PASSWORD,
                f"{locked} of {len(members)} files in the archive are encrypted",
            )
        manifest = "META-INF/manifest.xml"
        if manifest in archive.namelist() and re.search(
            rb"<(\w+:)?encryption-data", archive.read(manifest)
        ):
            return NEEDS_PASSWORD, "Password-protected OpenDocument file"
    return None


def _7z_lock(file_path: str) -> Lock | None:
    import py7zr

    try:
        with py7zr.SevenZipFile(file_path) as archive:
            locked = archive.needs_password()
    except py7zr.exceptions.PasswordRequired:
        locked = True
    return (NEEDS_PASSWORD, "Password-protected 7z archive") if locked else None


def _rar_lock(start: bytes) -> Lock | None:
    """Check the archive and its first file. Version 5 shows only hidden file names."""
    if start.startswith(b"Rar!\x1a\x07\x01\x00"):
        # A checksum (4 bytes), the size, then the type. 4 is the encryption header.
        locked = start[13:14] == b"\x04"
    else:
        archive_flags, size = struct.unpack_from("<HH", start, 10)
        first_file = 7 + size
        locked = bool(archive_flags & 0x80) or (
            start[first_file + 2 : first_file + 3] == b"\x74"
            and bool(start[first_file + 3] & 0x04)
        )
    return (NEEDS_PASSWORD, "Password-protected RAR archive") if locked else None


def _access_lock(start: bytes) -> Lock | None:
    """Check whether the header of an Access database holds a password."""
    if start[0x14] == 0:  # Access 97 and older
        mask = bytes.fromhex("86fbec375d449cfac65e28e613")
        password = _xor(start[0x42 : 0x42 + len(mask)], mask)
    else:
        header = _rc4(bytes.fromhex("c7da396b"), start[0x18:0x98])
        # The password is masked with the day the database was created.
        (created,) = struct.unpack_from("<d", header, 0x72 - 0x18)
        if not 0 <= created < 100_000:
            return None
        password = _xor(
            header[0x42 - 0x18 : 0x6A - 0x18], struct.pack("<i", int(created))
        )
    if any(password):
        return (
            NEEDS_PASSWORD,
            "Access database with a password, perhaps set by the program that made it",
        )
    return None


def _xor(data: bytes, mask: bytes) -> bytes:
    return bytes(byte ^ mask[i % len(mask)] for i, byte in enumerate(data))


def _rc4(key: bytes, data: bytes) -> bytes:
    """Undo the fixed scrambling of an Access header. It protects nothing."""
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) % 256
        state[i], state[j] = state[j], state[i]
    i = j = 0
    output = bytearray()
    for byte in data:
        i = (i + 1) % 256
        j = (j + state[i]) % 256
        state[i], state[j] = state[j], state[i]
        output.append(byte ^ state[(state[i] + state[j]) % 256])
    return bytes(output)


def _ole_lock(file_path: str) -> Lock | None:
    """Check Word, Excel and PowerPoint files, both old ones and locked new ones."""
    with olefile.OleFileIO(file_path) as ole:

        def read(name: str, size: int = -1) -> bytes:
            return ole.openstream(name).read(size) if ole.exists(name) else b""

        if ole.exists("EncryptedPackage"):
            return NEEDS_PASSWORD, "Password-protected Office file"
        word = read("WordDocument", 12)
        if len(word) == 12 and struct.unpack_from("<H", word, 10)[0] & 0x0100:
            return NEEDS_PASSWORD, "Password-protected Word document"
        user = read("Current User", 16)
        if len(user) == 16 and user[12:] == b"\xdf\xc4\xd1\xf3":
            return NEEDS_PASSWORD, "Password-protected PowerPoint file"
        if _has_filepass(
            read("Workbook", MAX_GLOBALS_BYTES) or read("Book", MAX_GLOBALS_BYTES)
        ):
            # Excel also encrypts some files with a built-in password it never asks for.
            return SUSPECTED, "Encrypted Excel workbook, which may ask for a password"
    return None


def _has_filepass(workbook: bytes) -> bool:
    """Look for the FILEPASS record, which comes before the first sheet."""
    position = 0
    while position + 4 <= len(workbook):
        record, size = struct.unpack_from("<HH", workbook, position)
        if record == 0x002F:
            return True
        if record in (0x000A, 0x0085):  # End of the globals, or the list of sheets
            return False
        position += 4 + size
    return False

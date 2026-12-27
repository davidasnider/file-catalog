import io
import os
import struct
import zipfile

import olefile
import py7zr
import pypdfium2
import pytest
from pdfminer.pdfdocument import PDFPasswordIncorrect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, select

from src.core import file_lock
from src.core.file_lock import NEEDS_PASSWORD, SUSPECTED, find_lock
from src.db import engine as db_engine
from src.db.models import AnalysisTask, Document, DocumentStatus
from src.plugins.lock_detector import LockDetectorPlugin
from src.scripts.find_locked_files import find_locked_files


def level(path, content: bytes | None = None) -> str | None:
    if content is not None:
        path.write_bytes(content)
    lock = find_lock(str(path))
    return lock and lock[0]


def access_header(version: int, password: bytes) -> bytes:
    """Build the start of an Access database with a masked password."""
    data = bytearray(b"\x00\x01\x00\x00Standard Jet DB\x00" + bytes(200))
    data[0x14] = version
    if version == 0:
        mask = bytes.fromhex("86fbec375d449cfac65e28e613")
        data[0x42:0x4F] = file_lock._xor(password.ljust(13, b"\0"), mask)
        return bytes(data)
    created = 39_000.5
    data[0x72:0x7A] = struct.pack("<d", created)
    mask = struct.pack("<i", int(created))
    data[0x42:0x6A] = file_lock._xor(password.ljust(40, b"\0"), mask)
    data[0x18:0x98] = file_lock._rc4(bytes.fromhex("c7da396b"), bytes(data[0x18:0x98]))
    return bytes(data)


def rar_header(archive_flags: int, file_flags: int) -> bytes:
    archive = struct.pack("<HBHH6x", 0, 0x73, archive_flags, 13)
    return b"Rar!\x1a\x07\x00" + archive + struct.pack("<HBH20x", 0, 0x74, file_flags)


@pytest.mark.parametrize(
    ("name", "content", "expected"),
    [
        ("a.asc", b"-----BEGIN PGP MESSAGE-----\n", NEEDS_PASSWORD),
        ("a.pfx", b"\x30\x82\x01\x00", SUSPECTED),
        ("a.doc", os.urandom(70_000), SUSPECTED),
        ("a.itl", os.urandom(70_000), None),
        ("a.txt", b"", None),
        ("old.mdb", access_header(0, b"x"), NEEDS_PASSWORD),
        ("old.mdb", access_header(0, b""), None),
        ("new.mdb", access_header(1, b"x"), NEEDS_PASSWORD),
        ("new.mdb", access_header(1, b""), None),
        ("a.rar", rar_header(0, 0x04), NEEDS_PASSWORD),
        ("a.rar", rar_header(0x80, 0), NEEDS_PASSWORD),
        ("a.rar", rar_header(0, 0), None),
        ("a.rar", b"Rar!\x1a\x07\x01\x00" + b"crc.\x21\x04", NEEDS_PASSWORD),
    ],
)
def test_locks_in_the_first_bytes(tmp_path, name, content, expected):
    assert level(tmp_path / name, content) == expected


def test_pdf(tmp_path, monkeypatch):
    path = tmp_path / "a.pdf"
    pdf = pypdfium2.PdfDocument.new()
    pdf.new_page(100, 100)
    pdf.save(path)
    assert level(path) is None

    def ask_for_password(parser):
        raise PDFPasswordIncorrect

    monkeypatch.setattr("pdfminer.pdfdocument.PDFDocument", ask_for_password)
    assert level(path) is None  # Not encrypted, so it isn't opened
    path.write_bytes(path.read_bytes() + b"/Encrypt")
    assert level(path) == NEEDS_PASSWORD
    # A PDF that only restricts printing opens without a password
    monkeypatch.setattr("pdfminer.pdfdocument.PDFDocument", lambda parser: None)
    assert level(path) is None


def test_archives(tmp_path):
    path = tmp_path / "a.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("a.txt", "text")
    assert level(path) is None
    data = bytearray(path.read_bytes())
    data[data.index(b"PK\x01\x02") + 8] |= 1  # The encryption flag of the first file
    assert level(path, bytes(data)) == NEEDS_PASSWORD

    with zipfile.ZipFile(tmp_path / "a.ods", "w") as archive:
        archive.writestr("META-INF/manifest.xml", "<manifest:encryption-data/>")
    assert level(tmp_path / "a.ods") == NEEDS_PASSWORD

    for hide_names in (False, True):
        with py7zr.SevenZipFile(
            tmp_path / "a.7z", "w", password="x", header_encryption=hide_names
        ) as archive:
            archive.writestr("text", "a.txt")
        assert level(tmp_path / "a.7z") == NEEDS_PASSWORD


@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        ({"EncryptedPackage": b""}, NEEDS_PASSWORD),
        ({"WordDocument": bytes(10) + b"\x00\x01"}, NEEDS_PASSWORD),
        ({"WordDocument": bytes(12)}, None),
        ({"Current User": bytes(12) + b"\xdf\xc4\xd1\xf3"}, NEEDS_PASSWORD),
        # A first record of 2 bytes, then FILEPASS or the end of the globals
        ({"Workbook": b"\x09\x08\x02\x00..\x2f\x00\x00\x00"}, SUSPECTED),
        ({"Workbook": b"\x09\x08\x02\x00..\x0a\x00\x00\x00"}, None),
    ],
)
def test_office_files(tmp_path, monkeypatch, streams, expected):
    class FakeOle:
        def __init__(self, path):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def exists(self, name):
            return name in streams

        def openstream(self, name):
            return io.BytesIO(streams[name])

    monkeypatch.setattr(olefile, "OleFileIO", FakeOle)
    assert level(tmp_path / "a", olefile.MAGIC) == expected


async def test_saving_flags_and_clears_files(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_engine, "async_session_maker", maker)
    async with engine.begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all)
    locked, damaged = tmp_path / "a.asc", tmp_path / "b.zip"
    locked.write_bytes(b"-----BEGIN PGP MESSAGE-----")
    damaged.write_bytes(b"PK damaged")
    async with maker() as session:
        for path in (locked, damaged, tmp_path / "missing"):
            session.add(Document(path=str(path), status=DocumentStatus.COMPLETED))
        await session.commit()

    async def flags():
        async with maker() as session:
            tasks = await session.execute(select(AnalysisTask).order_by("id"))
            return [task.result_data for task in tasks.scalars()]

    assert (await find_locked_files())[NEEDS_PASSWORD][0][0] == str(locked)
    assert await flags() == []
    await find_locked_files(save=True)
    [flag] = await flags()
    assert '"needs_password"' in flag

    # A file that can't be read now keeps its flag
    locked.chmod(0)
    await find_locked_files(save=True)
    assert await flags() == [flag]
    locked.chmod(0o600)

    locked.write_bytes(b"unlocked")
    await find_locked_files(save=True)
    assert await flags() == ['{"lock": "", "reason": ""}']
    await engine.dispose()


async def test_images_are_skipped_and_damaged_files_do_not_fail(tmp_path):
    plugin = LockDetectorPlugin()
    assert not plugin.should_run("a.png", "image/png", {})
    for name, content in (("a.zip", b"PK damaged"), ("a.doc", olefile.MAGIC)):
        (tmp_path / name).write_bytes(content)
        result = await plugin.analyze(str(tmp_path / name), "", {})
        assert result["lock"] == ""


async def test_unreadable_files_are_checked_again(tmp_path):
    with pytest.raises(FileNotFoundError):
        await LockDetectorPlugin().analyze(str(tmp_path / "missing"), "", {})

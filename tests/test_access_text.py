import struct

import pytest

from src.core import access_text, file_lock
from src.core.access_text import CUT_NOTE, read_database
from src.plugins.text_extractor import TextExtractorPlugin

HEADER_KEY = bytes.fromhex("c7da396b")


def database(signature: bytes, password: bytes = b"") -> bytes:
    """Build the header of a database, followed by 15 pages of zeros."""
    data = bytearray(16 * 4096)
    data[:4] = b"\x00\x01\x00\x00"
    data[4:19] = signature
    data[0x14] = 1
    created = 39_000.5
    data[0x72:0x7A] = struct.pack("<d", created)
    mask = struct.pack("<i", int(created))
    data[0x42:0x6A] = file_lock._xor(password.ljust(40, b"\0"), mask)
    data[0x18:0x96] = file_lock._rc4(HEADER_KEY, bytes(data[0x18:0x96]))
    return bytes(data)


ACCESS = database(b"Standard Jet DB")
MONEY = database(b"MSISAM Database")


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Replace the external programs with shell scripts."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")

    def add(name: str, script: str) -> None:
        (folder / name).write_text(f"#!/bin/sh\n{script}\n")
        (folder / name).chmod(0o755)

    add("mdb-tables", "printf 'People\\nEmpty\\n'")
    return add


@pytest.fixture
def save(tmp_path):
    def write(name: str, data: bytes) -> str:
        (tmp_path / name).write_bytes(data)
        return str(tmp_path / name)

    return write


CSV_TABLES = """for table; do :; done
echo Name,Born
if [ "$table" = People ]; then echo '"Ann",1970-01-02'; fi"""


async def test_access_tables(tools, save):
    tools("mdb-export", CSV_TABLES)
    path = save("a.MDB", ACCESS)
    result = await TextExtractorPlugin().analyze(path, "application/x-msaccess", {})
    assert result["text"] == 'Table: People\nName,Born\n"Ann",1970-01-02'


async def test_money_backup_keeps_each_text_value_once(tools, save):
    tools("mdb-export", r"printf '7\0371.50\037Grocer\036\0378\037Grocer\036'")
    path = save("a.mbf", b"MSCF")
    tools("7zz", f"cat '{save('money.mny', MONEY)}'")
    result = await TextExtractorPlugin().analyze(
        path, "application/vnd.ms-cab-compressed", {}
    )
    assert result["text"] == "Grocer"


def test_unscramble_money():
    plain = bytearray(MONEY)
    access_text._unscramble_money(plain)  # Scrambles the buffer in place.
    assert plain[4:19] == b"Standard Jet DB"
    # The key was checked against real Money files.
    assert plain[4096:4104].hex() == "235abd3b450f84b1"  # pragma: allowlist secret
    assert plain[57344:57352].hex() == "3abad9b18315beff"  # pragma: allowlist secret
    assert plain[15 * 4096 :] == bytes(4096)  # Later pages aren't scrambled.


def test_access_password_matters_only_if_nothing_can_be_read(tools, save):
    path = save("a.mdb", database(b"Standard Jet DB", b"secret"))
    tools("mdb-export", CSV_TABLES)
    assert "Ann" in read_database(path)
    for script in ("exit 1", "true"):
        tools("mdb-export", script)
        with pytest.raises(ValueError, match="password"):
            read_database(path)


def test_money_password_is_refused(save):
    with pytest.raises(ValueError, match="password"):
        read_database(save("a.mny", database(b"MSISAM Database", b"secret")))


def test_newer_money_encryption_is_refused(save):
    data = bytearray(MONEY)
    data[0x298] = 6
    with pytest.raises(ValueError, match="encryption"):
        read_database(save("a.mny", bytes(data)))


def test_missing_tool(save, monkeypatch):
    monkeypatch.setenv("PATH", "")
    with pytest.raises(RuntimeError, match="'mdb-tables' is not installed"):
        read_database(save("a.mdb", ACCESS))
    with pytest.raises(RuntimeError, match="'7zz' is not installed"):
        read_database(save("a.mbf", b"MSCF"))


def test_long_text_is_cut(tools, save, monkeypatch):
    monkeypatch.setattr(access_text, "MAX_TEXT_BYTES", 1000)
    tools("mdb-export", "yes row")
    text = read_database(save("a.mdb", ACCESS))
    assert text.endswith(CUT_NOTE)
    assert len(text) < 1200


def test_slow_and_failing_tools(tools, save, monkeypatch):
    path = save("a.mdb", ACCESS)
    tools("mdb-export", "exit 3")
    with pytest.raises(ValueError, match="mdb-export failed with exit code 3"):
        read_database(path)
    monkeypatch.setattr(access_text, "FILE_TIMEOUT_SECONDS", 0.2)
    tools("mdb-export", "exec sleep 20")
    with pytest.raises(TimeoutError):
        read_database(path)

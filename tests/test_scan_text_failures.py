"""Tests for src/scripts/scan_text_failures.py."""

from pathlib import Path
from unittest import mock

import pytest

import src.scripts.scan_text_failures as scan_module
from src.scripts.scan_text_failures import scan_directory_for_failures


class FakeExtractor:
    """Stands in for TextExtractorPlugin with scripted per-file results."""

    def __init__(self):
        self.calls = []  # list of (path, mime_type)

    async def analyze(self, file_path, mime_type, context):
        self.calls.append((file_path, mime_type))
        if file_path.endswith("success.txt"):
            return {"extracted": True, "text": "hello world"}
        if file_path.endswith("empty.txt"):
            return {"extracted": True, "text": "   "}
        raise RuntimeError("boom")


@pytest.fixture
def fake_extractor():
    extractor = FakeExtractor()
    with mock.patch.object(scan_module, "TextExtractorPlugin", lambda: extractor):
        yield extractor


@pytest.fixture
def sample_dir(tmp_path):
    (tmp_path / "success.txt").write_text("hello")
    (tmp_path / "empty.txt").write_text("")
    (tmp_path / "broken.bin").write_bytes(b"\x00\x01")
    (tmp_path / ".hidden.txt").write_text("secret")
    return tmp_path


async def test_invalid_directory_returns_none(tmp_path, capsys):
    missing = tmp_path / "does-not-exist"
    result = await scan_directory_for_failures(str(missing))

    assert result is None
    assert "not a valid directory" in capsys.readouterr().out


async def test_hidden_files_are_skipped(sample_dir, fake_extractor):
    with mock.patch.object(scan_module, "detect_file_type", lambda p: "text/plain"):
        await scan_directory_for_failures(str(sample_dir))

    scanned = {Path(path).name for path, _ in fake_extractor.calls}
    assert ".hidden.txt" not in scanned
    assert {"success.txt", "empty.txt", "broken.bin"} == scanned


async def test_limit_caps_number_of_files_scanned(sample_dir, fake_extractor):
    with mock.patch.object(scan_module, "detect_file_type", lambda p: "text/plain"):
        await scan_directory_for_failures(str(sample_dir), limit=2)

    assert len(fake_extractor.calls) == 2


async def test_counts_successes_and_failures_by_mime(
    sample_dir, fake_extractor, capsys
):
    mimes = {
        "success.txt": "text/plain",
        "empty.txt": "application/pdf",
        "broken.bin": "video/mp4",
    }

    def detect(path):
        return mimes[Path(path).name]

    with mock.patch.object(scan_module, "detect_file_type", detect):
        await scan_directory_for_failures(str(sample_dir))

    out = capsys.readouterr().out
    assert "Total Files: 3" in out
    assert "Successfully Extracted: 1" in out
    assert "Failed / Unsupported: 2" in out
    # Failure table lists the failing mime types.
    assert "application/pdf" in out
    assert "video/mp4" in out


async def test_all_success_message_when_no_failures(tmp_path, fake_extractor, capsys):
    (tmp_path / "success.txt").write_text("text")

    with mock.patch.object(scan_module, "detect_file_type", lambda p: "text/plain"):
        await scan_directory_for_failures(str(tmp_path))

    out = capsys.readouterr().out
    assert "Successfully Extracted: 1" in out
    assert "All files were successfully extracted!" in out

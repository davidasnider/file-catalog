import hashlib

import pytest
from src.plugins.duplicate_detector import DuplicateDetectorPlugin


@pytest.mark.asyncio
async def test_duplicate_detector_computes_hash(tmp_path):
    plugin = DuplicateDetectorPlugin()

    test_file = tmp_path / "file_a.txt"
    test_file.write_text("Hello, world!")

    result = await plugin.analyze(str(test_file), "text/plain", {})

    assert result["file_hash"] == hashlib.sha256(b"Hello, world!").hexdigest()
    assert result["source"] == "duplicate_detector"


@pytest.mark.asyncio
async def test_duplicate_detector_empty_file(tmp_path):
    plugin = DuplicateDetectorPlugin()

    empty_file = tmp_path / "empty.txt"
    empty_file.write_text("")

    result = await plugin.analyze(str(empty_file), "text/plain", {})

    assert result["file_hash"]
    assert result["source"] == "duplicate_detector"

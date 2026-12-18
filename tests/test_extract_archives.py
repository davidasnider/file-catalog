"""Tests for src/scripts/extract_and_cleanup_archives.py."""

import pytest


def test_main_invalid_directory_exits_2(tmp_path, mocker, capsys):
    from src.scripts.extract_and_cleanup_archives import main

    mocker.patch(
        "sys.argv", ["extract_and_cleanup_archives.py", str(tmp_path / "nope")]
    )
    mocker.patch("builtins.input", side_effect=AssertionError("input() was called!"))

    with pytest.raises(SystemExit) as exc:
        main()

    assert exc.value.code == 2
    assert "is not a valid directory" in capsys.readouterr().err

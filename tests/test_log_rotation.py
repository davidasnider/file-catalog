import gzip
import logging

from src import scanner


def test_old_logs_are_zipped_and_only_the_newest_are_kept(tmp_path, monkeypatch):
    log = tmp_path / "scanner.log"
    log.write_text("from before rotation\n" * 10)
    monkeypatch.setattr(scanner, "LOG_FILE", str(log))
    monkeypatch.setattr(scanner, "LOG_MAX_BYTES", 100)
    monkeypatch.setattr(scanner, "LOG_BACKUPS", 2)
    handler = scanner.create_log_handler()

    def write(message):
        handler.emit(logging.LogRecord("t", logging.INFO, "", 0, message, None, None))

    def unzip(number):
        return gzip.decompress((tmp_path / f"scanner.log.{number}.gz").read_bytes())

    write("é1" * 20)
    assert unzip(1) == b"from before rotation\n" * 10
    for number in (2, 3, 4):
        write(f"é{number}" * 20)
    handler.close()

    assert log.read_text(encoding="utf-8") == "é4" * 20 + "\n"
    assert unzip(1).decode() == "é3" * 20 + "\n"
    assert unzip(2).decode() == "é2" * 20 + "\n"
    assert len(list(tmp_path.iterdir())) == 3

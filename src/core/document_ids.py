"""Read a list of document IDs, so a script can work on chosen documents only."""

from collections.abc import Iterator
from pathlib import Path


def read_document_ids(file_path: str) -> list[int]:
    """Read one document ID per line. Blank lines and repeated IDs are dropped.

    An empty file raises, so it can never be mistaken for "every document".
    """
    ids: dict[int, None] = {}
    lines = Path(file_path).read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            ids[int(line)] = None
        except ValueError:
            raise ValueError(f"{file_path}, line {number} isn't a document ID")
    if not ids:
        raise ValueError(f"{file_path} has no document IDs")
    return list(ids)


def id_chunks(ids: list[int], size: int = 500) -> Iterator[list[int]]:
    """Split IDs into groups that fit in one SQL IN clause."""
    for i in range(0, len(ids), size):
        yield ids[i : i + size]

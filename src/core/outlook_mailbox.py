"""Open Outlook mailbox files (.pst) with readpst."""

import os
import shutil
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

MAILBOX_EXTENSIONS = (".pst",)
# Extracting a multi-GB .pst file can take much longer than ten minutes.
DEFAULT_READ_TIMEOUT = 3600


def read_timeout() -> int:
    """Seconds that readpst may run. Override with the READPST_TIMEOUT setting."""
    return int(os.environ.get("READPST_TIMEOUT", DEFAULT_READ_TIMEOUT))


def read_tmpdir() -> str | None:
    """Base folder for the extracted messages. Override with READPST_TMPDIR."""
    # readpst copies the whole mailbox here, so a small /tmp can run out of space on
    # a multi-GB .pst. Point this at a large disk; empty or unset uses the default.
    return os.environ.get("READPST_TMPDIR") or None


@contextmanager
def open_mailbox(file_path: str) -> Iterator[dict[str, list[Path]]]:
    """Give the messages of each folder as .eml files, which are deleted afterwards."""
    program = shutil.which("readpst")
    if not program:
        raise RuntimeError("Install libpst (pst-utils on Debian) to read .pst files")
    with TemporaryDirectory(dir=read_tmpdir()) as directory:
        # Mail only, with deleted items, one file per message, in one process
        options = ["-q", "-D", "-e", "-te", "-j", "0", "-o", directory]
        result = subprocess.run(
            [program, *options, str(Path(file_path).absolute())],
            capture_output=True,
            timeout=read_timeout(),
        )
        if result.returncode:
            error = result.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"readpst failed (code {result.returncode}): {error}")
        folders: dict[str, list[Path]] = {}
        for path in Path(directory).rglob("*.eml"):
            name = path.parent.relative_to(directory).as_posix()
            folders.setdefault(name, []).append(path)
        yield {
            name: sorted(folders[name], key=lambda path: (len(path.name), path.name))
            for name in sorted(folders)
        }


def list_mailbox(file_path: str) -> str:
    """List the folders of a mailbox and how many messages each one holds."""
    with open_mailbox(file_path) as folders:
        return "\n".join(
            ["Outlook mailbox. This lists only its folders, not its messages."]
            + [f"{name}: {len(paths)} messages" for name, paths in folders.items()]
        )

"""
Split Outlook mailbox files (.pst) into one .eml file per message.

The mailboxes are only read. Junk mail is left out, but deleted items are kept. Scan the
output folder afterwards to catalog the messages, and keep it, because the catalog points
to the files in it.

Usage:
    python -m src.scripts.split_pst /path/to/a.pst /path/to/b.pst --output /path/to/mail
"""

import argparse
import email
import email.policy
import hashlib
import logging
import subprocess
from pathlib import Path

from src.core.email_text import read_header
from src.core.outlook_mailbox import open_mailbox
from src.scripts.extract_and_cleanup_mbox import _make_eml_filename

logger = logging.getLogger(__name__)

JUNK_FOLDERS = {"junk e-mail", "junk email", "junk", "spam"}


def message_key(message: email.message.Message) -> tuple:
    """Identify a message by its headers and content, not by how readpst wrote it."""
    # readpst writes a new boundary between the parts each time, so compare the parts.
    parts = [
        hashlib.sha256(part.get_payload(decode=True) or b"").digest()
        for part in message.walk()
        if not part.is_multipart()
    ]
    names = ("Message-ID", "Date", "From", "To", "Subject")
    return (*(str(message.get(name, "")) for name in names), *sorted(parts))


def file_name(data: bytes, index: int) -> str:
    """Name a message after its date, sender and subject, with the headers decoded."""
    message = email.message_from_bytes(data, policy=email.policy.default)
    headers = email.message.Message()
    for name in ("Date", "From", "Subject"):
        headers[name] = read_header(message, name)
    name = _make_eml_filename(headers, index).removesuffix(".eml")
    # The scanner skips a file with an ignored extension anywhere in its name, such as
    # the ".m" in "10 a.m."
    return name.replace(".", "_") + ".eml"


def split_mailboxes(files: list[Path], output: Path) -> dict[str, int]:
    """Write each different message once, leaving out junk mail, and count them.

    A mailbox that readpst cannot open is logged and skipped, so one damaged file does
    not abort the run. The "failed" count reports how many mailboxes were skipped.
    """
    counts = {"written": 0, "duplicates": 0, "junk": 0, "failed": 0}
    seen = set()
    for number, file in enumerate(files, 1):
        try:
            with open_mailbox(str(file)) as folders:
                for name, paths in folders.items():
                    if any(part.lower() in JUNK_FOLDERS for part in Path(name).parts):
                        counts["junk"] += len(paths)
                        continue
                    folder = output / f"{number:02d}_{file.stem}" / name
                    for index, path in enumerate(paths, 1):
                        data = path.read_bytes()
                        key = message_key(email.message_from_bytes(data))
                        if key in seen:
                            counts["duplicates"] += 1
                            continue
                        seen.add(key)
                        folder.mkdir(parents=True, exist_ok=True)
                        (folder / file_name(data, index)).write_bytes(data)
                        counts["written"] += 1
        # OSError covers disk full and permission errors; SubprocessError also covers
        # TimeoutExpired.
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            logger.error(
                f"Skipping mailbox {number} of {len(files)} ({file}): {exc}. "
                "Delete the output folder before running again."
            )
            counts["failed"] += 1
            continue
        logger.info(f"Mailbox {number} of {len(files)} is done: {counts}")
    return counts


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = argparse.ArgumentParser(
        description="Split Outlook mailbox files into one .eml file per message."
    )
    parser.add_argument("files", nargs="+", type=Path, help="The .pst files to split.")
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="A new or empty folder for the messages. Keep it after the scan.",
    )
    args = parser.parse_args()

    if missing := [str(file) for file in args.files if not file.is_file()]:
        parser.error(f"not a file: {', '.join(missing)}")
    if args.output.exists() and (
        not args.output.is_dir() or any(args.output.iterdir())
    ):
        parser.error("--output must be a new or empty folder")
    counts = split_mailboxes(args.files, args.output)
    if counts["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

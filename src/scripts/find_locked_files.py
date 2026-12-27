"""List cataloged files that need a password, and flag them for the dashboard."""

import argparse
import asyncio
import json
from datetime import datetime, timezone

from sqlmodel import select

from src.core.analyzer_names import LOCK_DETECTOR_NAME
from src.core.file_lock import LOCK_LEVELS, NEEDS_PASSWORD, SUSPECTED
from src.db import engine as db_engine
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.plugins.lock_detector import LockDetectorPlugin

HEADINGS = {
    NEEDS_PASSWORD: "Need a password",  # pragma: allowlist secret
    SUSPECTED: "May need a password",
}


async def find_locked_files(save: bool = False) -> dict[str, list[tuple[str, str]]]:
    """Check every file on disk again. Returns (path, reason) pairs for each level.

    With save, store the result of each locked file, and update the files that were
    flagged before. Document statuses don't change.
    """
    plugin = LockDetectorPlugin()
    found: dict[str, list[tuple[str, str]]] = {level: [] for level in LOCK_LEVELS}
    # This script must not call init_db(), which can drop tables.
    async with db_engine.async_session_maker() as session:
        documents = await session.execute(
            select(Document.id, Document.path, Document.mime_type)
            .where(Document.status != DocumentStatus.NOT_PRESENT)
            .order_by(Document.path)
        )
        results = {}
        for document_id, path, mime_type in documents.all():
            if not plugin.should_run(path, mime_type or "", {}):
                continue
            try:
                result = await plugin.analyze(path, mime_type or "", {})
            except OSError as e:
                # Keep what is saved for a file that can't be read now.
                print(f"Skipped, could not be read: {path} ({e.strerror})")
                continue
            results[document_id] = result
            if result["lock"]:
                found[result["lock"]].append((path, result["reason"]))

        if save:
            tasks = await session.execute(
                select(AnalysisTask).where(AnalysisTask.task_name == LOCK_DETECTOR_NAME)
            )
            saved = {task.document_id: task for task in tasks.scalars()}
            for document_id, result in results.items():
                task = saved.get(document_id)
                if task is None:
                    if not result["lock"]:
                        continue
                    task = AnalysisTask(
                        document_id=document_id, task_name=LOCK_DETECTOR_NAME
                    )
                data = json.dumps(result)
                if task.status == TaskStatus.COMPLETED and task.result_data == data:
                    continue
                task.plugin_version = plugin._analyzer_version
                task.status = TaskStatus.COMPLETED
                task.result_data = data
                task.error_message = None
                task.updated_at = datetime.now(timezone.utc)
                session.add(task)
            await session.commit()
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save",
        action="store_true",
        help="Flag these files in the catalog, and clear flags that no longer apply",
    )
    save = parser.parse_args().save
    found = asyncio.run(find_locked_files(save))
    for level, files in found.items():
        print(f"\n{HEADINGS[level]}: {len(files)}")
        for path, reason in files:
            print(f"  {path}\n    {reason}")
    print(
        "\nSaved. Use the Locked filter in the dashboard." if save else "\nNot saved."
    )


if __name__ == "__main__":
    main()

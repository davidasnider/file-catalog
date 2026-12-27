import argparse
import asyncio
import logging
from typing import Optional
from sqlalchemy import case, func, or_
from sqlmodel import select
from src.core.analyzer_names import (
    SUMMARIZER_NAME,
    TEXT_DEPENDENT_NAMES,
    TEXT_EXTRACTOR_NAME,
    VISION_ANALYZER_NAME,
)
from src.core.document_ids import id_chunks, read_document_ids
from src.core.file_type import correct_mime_type
from src.db.engine import init_db, async_session_maker
from src.db.models import Document, AnalysisTask, DocumentStatus, TaskStatus

# Set up logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


def _is_unrated_image():
    """
    Match VisionAnalyzer results saved without a usable reply from the model.

    Those were stored as is_sfw=false with no score, or with a score below the
    plugin's NSFW threshold of 5. A real NSFW rating always scores 5 or more.
    """
    # CASE keeps json_extract from raising on rows that don't hold valid JSON.
    data = case(
        (func.json_valid(AnalysisTask.result_data) == 1, AnalysisTask.result_data),
        else_="{}",
    )
    score = func.json_extract(data, "$.adult_content_score")
    return (func.json_extract(data, "$.is_sfw") == 0) & or_(score.is_(None), score < 5)


async def invalidate_tasks(
    task_filter: Optional[str] = None,
    error_filter: Optional[str] = None,
    mime_filter: Optional[str] = None,
    status_filter: str = "FAILED",
    dry_run: bool = False,
    unrated_images: bool = False,
    document_ids: Optional[list[int]] = None,
    with_dependents: bool = False,
):
    """
    Find tasks matching filters and status, reset them to PENDING,
    and reset their parent documents to PENDING so they are re-scanned.

    With unrated_images, select only the completed VisionAnalyzer tasks that have no
    usable rating, and also reset the Summarizer tasks built from their descriptions.

    With document_ids, look only at those documents, and correct stored MIME types that
    are known to be wrong. With with_dependents, select TextExtractor tasks and also
    reset every task that uses their text.
    """
    if with_dependents:
        if task_filter or unrated_images:
            raise ValueError(
                "with_dependents can't be combined with task or unrated_images"
            )
        task_filter = TEXT_EXTRACTOR_NAME
    if unrated_images:
        if task_filter or error_filter:
            raise ValueError("unrated_images can't be combined with task or error")
        task_filter, status_filter = VISION_ANALYZER_NAME, "COMPLETED"

    # init_db can migrate or even drop tables, so a dry run must not call it.
    if not dry_run:
        await init_db()

    # Map status string to TaskStatus enum
    target_status = (
        TaskStatus.COMPLETED if status_filter == "COMPLETED" else TaskStatus.FAILED
    )

    async with async_session_maker() as session:
        # Build query to select tasks and their documents
        query = (
            select(AnalysisTask, Document)
            .join(Document)
            .where(AnalysisTask.status == target_status)
        )

        if task_filter:
            query = query.where(AnalysisTask.task_name == task_filter)
            logger.info(f"Filtering by task name: {task_filter}")

        if unrated_images:
            query = query.where(_is_unrated_image())
            logger.info("Filtering by images without a usable rating")

        if error_filter:
            query = query.where(
                AnalysisTask.error_message.contains(error_filter, autoescape=True)
            )
            logger.info(f"Filtering by error message containing: '{error_filter}'")

        if mime_filter:
            query = query.where(
                Document.mime_type.contains(mime_filter, autoescape=True)
            )
            logger.info(f"Filtering by MIME type: {mime_filter}")

        if document_ids is None:
            matching_records = (await session.execute(query)).all()
        else:
            matching_records = []
            for chunk in id_chunks(document_ids):
                result = await session.execute(query.where(Document.id.in_(chunk)))
                matching_records.extend(result.all())
            matched = len({doc.id for _, doc in matching_records})
            logger.info(
                f"{matched} of the {len(document_ids)} listed documents have a matching task."
            )

        if not matching_records:
            logger.info("No matching tasks found with the criteria.")
            return

        logger.info(
            f"Found {len(matching_records)} tasks to invalidate (Status: {status_filter})."
        )

        # The engine skips completed tasks, so a summary of the old placeholder
        # description would stay in place unless it is reset too.
        dependent_tasks = []
        if unrated_images or with_dependents:
            dependent_names = (
                TEXT_DEPENDENT_NAMES if with_dependents else (SUMMARIZER_NAME,)
            )
            doc_ids = [doc.id for _, doc in matching_records]
            for chunk in id_chunks(doc_ids):
                dependents = await session.execute(
                    select(AnalysisTask).where(
                        AnalysisTask.document_id.in_(chunk),
                        AnalysisTask.task_name.in_(dependent_names),
                        AnalysisTask.status == TaskStatus.COMPLETED,
                    )
                )
                dependent_tasks.extend(dependents.scalars().all())
            logger.info(
                f"Found {len(dependent_tasks)} dependent tasks to invalidate "
                f"({', '.join(dependent_names)})."
            )

        documents = {doc.id: doc for _, doc in matching_records}.values()
        corrected_types = {}
        if document_ids is not None:
            for doc in documents:
                corrected = doc.mime_type and correct_mime_type(doc.path, doc.mime_type)
                if corrected != doc.mime_type:
                    corrected_types[doc.id] = corrected
            logger.info(f"Found {len(corrected_types)} wrong MIME types to correct.")

        if dry_run:
            logger.info("[DRY RUN] Showing first 10 tasks that would be reset:")
            for i, (task, doc) in enumerate(matching_records[:10]):
                logger.info(
                    f"  - Doc ID {doc.id} ({doc.mime_type}): Task '{task.task_name}' -> Current Status: {task.status.value}"
                )
            logger.info(
                f"[DRY RUN] In total, {len(matching_records) + len(dependent_tasks)} tasks and their parent documents would be reset to PENDING."
            )
            return

        # Commit tasks and documents together. If only the tasks were reset, the
        # scanner would never queue their documents again.
        tasks = [task for task, _ in matching_records] + dependent_tasks
        for task in tasks:
            task.status = TaskStatus.PENDING
            task.error_message = (
                f"Invalidated for rerun. Previous status was {status_filter}."
            )

        reset_docs_count = 0
        for doc in documents:
            doc.mime_type = corrected_types.get(doc.id, doc.mime_type)
            # Only reset if currently FAILED or COMPLETED (we want them re-processed to handle the retried tasks)
            if doc.status in [DocumentStatus.FAILED, DocumentStatus.COMPLETED]:
                doc.status = DocumentStatus.PENDING
                reset_docs_count += 1

        await session.commit()

        logger.info(
            f"Successfully reset {len(tasks)} tasks and {reset_docs_count} documents to PENDING."
        )


def main():
    parser = argparse.ArgumentParser(
        description="Invalidate tasks in the database to retry them."
    )
    parser.add_argument(
        "--task", help="Filter by specific task name (e.g. EmailParser, Summarizer)"
    )
    parser.add_argument("--error", help="Filter by sub-string in error message")
    parser.add_argument(
        "--mime", help="Filter by MIME type sub-string (e.g. 'message/rfc822')"
    )
    parser.add_argument(
        "--status",
        choices=["FAILED", "COMPLETED"],
        default=None,
        help="Filter by task status to invalidate (default: FAILED)",
    )
    parser.add_argument(
        "--unrated-images",
        action="store_true",
        help=(
            "Select completed VisionAnalyzer tasks that have no usable rating, and the "
            "summaries built from them. Can't be combined with --task, --error or --status"
        ),
    )
    parser.add_argument(
        "--ids-file",
        help=(
            "Look only at the documents whose IDs are in this file, one per line, and "
            "correct their MIME types where the stored one is known to be wrong"
        ),
    )
    parser.add_argument(
        "--with-dependents",
        action="store_true",
        help=(
            "Reset TextExtractor tasks together with every task that uses their text. "
            "Can't be combined with --task or --unrated-images"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print matching records without making changes",
    )

    args = parser.parse_args()
    if args.unrated_images and (args.task or args.error or args.status):
        parser.error(
            "--unrated-images can't be combined with --task, --error or --status"
        )
    if args.with_dependents and (args.task or args.unrated_images):
        parser.error(
            "--with-dependents can't be combined with --task or --unrated-images"
        )
    document_ids = None
    if args.ids_file:
        try:
            document_ids = read_document_ids(args.ids_file)
        except (OSError, ValueError) as e:
            parser.error(str(e))

    asyncio.run(
        invalidate_tasks(
            task_filter=args.task,
            error_filter=args.error,
            mime_filter=args.mime,
            status_filter=args.status or "FAILED",
            dry_run=args.dry_run,
            unrated_images=args.unrated_images,
            document_ids=document_ids,
            with_dependents=args.with_dependents,
        )
    )


if __name__ == "__main__":
    main()

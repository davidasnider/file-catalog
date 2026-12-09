import argparse
import asyncio
import json
import logging
from collections import defaultdict

from rich.console import Console
from rich.table import Table
from sqlalchemy import func
from sqlmodel import select

from src.db.engine import async_session_maker, init_db
from src.db.models import Document, AnalysisTask, DocumentStatus, TaskStatus

# Set up logging early (or use the one from config)
logging.basicConfig(level=logging.WARNING)

logger = logging.getLogger(__name__)


async def get_failures_data(task_filter=None, ext_filter=None):
    """
    Fetch failure data from the database.

    Note: The database must already be initialized (see `report_failures()`).
    """
    async with async_session_maker() as session:
        # Load all failed tasks and link them to their documents
        query = (
            select(AnalysisTask, Document)
            .join(Document)
            .where(AnalysisTask.status == TaskStatus.FAILED)
        )

        if task_filter:
            query = query.where(AnalysisTask.task_name == task_filter)

        result = await session.execute(query)
        failed_tasks = result.all()

        # Also get documents that are explicitly failed
        doc_query = select(Document).where(Document.status == DocumentStatus.FAILED)
        doc_result = await session.execute(doc_query)
        failed_docs = doc_result.scalars().all()

        failed_doc_ids_with_tasks = {task.document_id for task, doc in failed_tasks}

    failures = []

    for task, doc in failed_tasks:
        if ext_filter and not doc.path.lower().endswith(ext_filter.lower()):
            continue

        failures.append(
            {
                "type": "task",
                "document_id": doc.id,
                "path": doc.path,
                "mime_type": doc.mime_type,
                "task_name": task.task_name,
                "error_message": task.error_message or "Unknown error",
            }
        )

    for doc in failed_docs:
        if doc.id in failed_doc_ids_with_tasks:
            continue

        if ext_filter and not doc.path.lower().endswith(ext_filter.lower()):
            continue

        failures.append(
            {
                "type": "document",
                "document_id": doc.id,
                "path": doc.path,
                "mime_type": doc.mime_type,
                "task_name": "N/A",
                "error_message": "Document marked as FAILED (could be timeout, pipeline crash, etc.)",
            }
        )
    return failures


async def get_summary_stats(task_filter=None, ext_filter=None, failures=None):
    """
    Fetch summary statistics from the database.

    Args:
        task_filter (str, optional): Name of a specific task to filter by.
        ext_filter (str, optional): File extension to filter by (e.g., ".pdf").
        failures (list, optional): Failure entries from `get_failures_data()`.
            When provided, it refines the FAILED counts (including task-level
            failures whose document status has not flipped to FAILED yet).
            When omitted, documents with status FAILED are still counted from
            the raw status aggregation, so the helper is correct on its own.
    """
    # Fetch summary stats for the summary table
    async with async_session_maker() as session:
        # Query: count(id), status, mime_type GROUP BY status, mime_type
        # Count distinct document IDs so that fan-out joins (e.g. with
        # AnalysisTask when a task filter is set) cannot double-count documents.
        stats_query = select(
            Document.status,
            Document.mime_type,
            func.count(func.distinct(Document.id)),
        )

        if ext_filter:
            stats_query = stats_query.where(
                Document.path.endswith(ext_filter, autoescape=True)
            )

        if task_filter:
            # If filtering by task, we need to join AnalysisTask to correctly count
            # but note that simple COMPLETED/PENDING might not make sense if we only
            # look at documents that have at least one of that specific task.
            # For simplicity, we filter the doc set to those that have the task.
            stats_query = stats_query.join(AnalysisTask).where(
                AnalysisTask.task_name == task_filter
            )

        stats_query = stats_query.group_by(Document.status, Document.mime_type)

        stats_result = await session.execute(stats_query)
        raw_stats = stats_result.all()

    # Aggregate stats: {mime: {"FAILED": X, "COMPLETED": Y, "PENDING": Z, "MISSING": W}}
    summary_stats = defaultdict(
        lambda: {"FAILED": 0, "COMPLETED": 0, "PENDING": 0, "MISSING": 0}
    )

    for status, mime, count in raw_stats:
        m = mime or "unknown"
        # Filter by extension logic moved to SQL stats_query
        s = status.name if hasattr(status, "name") else str(status)
        if s == "COMPLETED":
            summary_stats[m]["COMPLETED"] = count
        elif s == "NOT_PRESENT":
            summary_stats[m]["MISSING"] = count
        elif s == "FAILED":
            summary_stats[m]["FAILED"] = count
        elif s in ["PENDING", "ANALYZING", "EXTRACTING"]:
            summary_stats[m]["PENDING"] += count

    # When a failures list is supplied, use it to refine the FAILED counts
    # (it also catches task-level failures that didn't flip doc status yet).
    # Without one, the FAILED counts fall back to the raw status aggregation
    # above, so calling this helper independently stays correct.
    mime_to_failed_docs = defaultdict(set)
    if failures:
        for f in failures:
            mime_to_failed_docs[f["mime_type"] or "unknown"].add(f["document_id"])

    for mime, doc_ids in mime_to_failed_docs.items():
        summary_stats[mime]["FAILED"] = len(doc_ids)

    # Sort by frequency of FAILED descending
    sorted_mimes = sorted(
        summary_stats.items(), key=lambda x: x[1]["FAILED"], reverse=True
    )

    return sorted_mimes


async def report_failures(output_format="table", task_filter=None, ext_filter=None):
    """
    Generate a report of pipeline failures from the database.

    Args:
        output_format (str): Output format, either "table" (Rich) or "json".
        task_filter (str, optional): Name of a specific task to filter by.
        ext_filter (str, optional): File extension to filter by (e.g., ".pdf").
    """
    await init_db()

    failures = await get_failures_data(task_filter, ext_filter)

    if output_format == "json":
        print(json.dumps(failures, indent=2))
        return

    console = Console()
    if not failures:
        console.print("[bold green]No failures found![/bold green]")
        return

    console.print(f"\n[bold red]Pipeline Failures: {len(failures)}[/bold red]\n")

    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("Doc ID", style="dim", width=6)
    table.add_column("Type/Task", style="cyan")
    table.add_column("MIME Type", style="blue")
    table.add_column("File", style="green", overflow="fold")
    table.add_column("Error", style="red")

    for f in failures:
        task_label = f["task_name"] if f["type"] == "task" else "Doc Error"

        # truncate path for display
        path = f["path"]
        if len(path) > 50:
            path = "..." + path[-47:]

        err = f.get("error_message", "")
        if isinstance(err, str):
            err = err.replace("\n", " ").strip()
            if len(err) > 80:
                err = err[:77] + "..."
        else:
            err = str(err)

        table.add_row(
            str(f["document_id"]), task_label, f["mime_type"] or "unknown", path, err
        )

    console.print(table)

    sorted_mimes = await get_summary_stats(task_filter, ext_filter, failures)

    summary_table = Table(
        title="\nSummary by MIME Type", show_header=True, header_style="bold cyan"
    )
    summary_table.add_column("MIME Type", style="blue")
    summary_table.add_column("Failed", justify="right", style="bold red")
    summary_table.add_column("Succeeded", justify="right", style="green")
    summary_table.add_column("Pending", justify="right", style="dim yellow")
    summary_table.add_column("Missing", justify="right", style="dim cyan")

    for mime, counts in sorted_mimes:
        if (
            counts["FAILED"] > 0
            or counts["COMPLETED"] > 0
            or counts["PENDING"] > 0
            or counts["MISSING"] > 0
        ):
            summary_table.add_row(
                mime,
                str(counts["FAILED"]),
                str(counts["COMPLETED"]),
                str(counts["PENDING"]),
                str(counts["MISSING"]),
            )

    console.print(summary_table)


def main():
    parser = argparse.ArgumentParser(
        description="Report pipeline failures",
        epilog=(
            "Examples:\n"
            "  python -m src.scripts.report_failures\n"
            "  python -m src.scripts.report_failures --task TextExtractor\n"
            "  python -m src.scripts.report_failures --ext .pdf --format json\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--format", choices=["table", "json"], default="table", help="Output format"
    )
    parser.add_argument(
        "--task", help="Filter by specific task name (e.g. TextExtractor)"
    )
    parser.add_argument("--ext", help="Filter by file extension (e.g. .pdf)")

    args = parser.parse_args()

    asyncio.run(
        report_failures(
            output_format=args.format, task_filter=args.task, ext_filter=args.ext
        )
    )


if __name__ == "__main__":
    main()

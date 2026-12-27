"""Status names and symbols shared by the dashboard's pages."""

import json

from src.db.models import AnalysisTask, TaskStatus

DOCUMENT_STATUS_LABELS = {
    "PENDING": "Waiting",
    "EXTRACTING": "Extracting",
    "ANALYZING": "Analyzing",
    "COMPLETED": "Completed",
    "FAILED": "Failed",
    "NOT_PRESENT": "Missing",
}
TASK_STATUS_LABELS = {
    "PENDING": "Waiting",
    "IN_PROGRESS": "In progress",
    "COMPLETED": "Completed",
    "FAILED": "Failed",
    "RETRIES": "Retrying",
}


def document_status_label(status: str) -> str:
    """Name a status in the file list. Completed is the normal case, so it stays blank."""
    return "" if status == "COMPLETED" else DOCUMENT_STATUS_LABELS[status]


def load_result(task: AnalysisTask) -> dict | None:
    """Parse a task's result_data. Returns None if it is missing or not a JSON object."""
    try:
        data = json.loads(task.result_data or "")
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


# Symbol and words for each task state, so the meaning is not carried by color alone.
TASK_STATES = {
    "done": ":green[:material/check_circle:]",
    "nothing found": ":orange[:material/remove_circle:]",
    "skipped": ":gray[:material/skip_next:]",
    "failed": ":red[:material/error:]",
    "retrying": ":orange[:material/replay:]",
    "waiting": ":gray[:material/schedule:]",
    "in progress": ":blue[:material/sync:]",
}


def task_state(task: AnalysisTask, data: dict | None) -> str:
    """Describe a task with one of TASK_STATES. Pass load_result(task) as data."""
    if task.status == TaskStatus.COMPLETED:
        if data and data.get("skipped"):
            return "skipped"
        # An extractor that ran but found no text
        if data and "extracted" in data and not data["extracted"]:
            return "nothing found"
        return "done"
    return {
        TaskStatus.FAILED: "failed",
        TaskStatus.RETRIES: "retrying",
        TaskStatus.IN_PROGRESS: "in progress",
    }.get(task.status, "waiting")

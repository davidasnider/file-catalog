"""Tests for the dashboard's shared helpers in src/ui/file_types.py and src/ui/status.py."""

import pytest

from src.db.models import AnalysisTask, TaskStatus
from src.ui.file_types import FILE_KINDS, file_kind
from src.ui.status import document_status_label, load_result


@pytest.mark.parametrize(
    ("mime_type", "expected"),
    [
        # Specific groups must win over generic ones that also match.
        ("message/rfc822", "Email"),
        ("application/ms-outlook", "Email"),  # not "Document" via msword-style match
        ("application/mbox", "Email"),
        ("application/pdf", "PDF"),
        ("text/csv", "Spreadsheet"),
        ("application/vnd.ms-excel", "Spreadsheet"),
        ("application/msword", "Document"),
        ("text/html", "Web page"),  # not "Text"
        ("text/plain", "Text"),
        ("image/png", "Image"),
        ("audio/mpeg", "Audio"),
        ("video/mp4", "Video"),
        ("application/json", "Code and data"),  # not "Text" or "Other"
        ("text/x-python", "Code and data"),
        # Unknown or missing types fall through to Other.
        ("application/x-unknown", "Other"),
        (None, "Other"),
        ("", "Other"),
    ],
)
def test_file_kind_maps_mime_types(mime_type, expected):
    assert file_kind(mime_type) == expected


def test_file_kind_result_is_always_a_known_kind():
    for mime_type in ("message/rfc822", "application/pdf", "weird/type", None):
        assert file_kind(mime_type) in FILE_KINDS


def test_every_declared_kind_is_reachable():
    # Each group name in FILE_KINDS must be producible by some MIME type,
    # otherwise the dashboard filter would offer a dead option.
    samples = {
        "Email": "message/rfc822",
        "PDF": "application/pdf",
        "Spreadsheet": "text/csv",
        "Presentation": "application/powerpoint",
        "Document": "application/msword",
        "Web page": "text/html",
        "Text": "text/plain",
        "Image": "image/png",
        "Audio": "audio/wav",
        "Video": "video/mp4",
        "Code and data": "application/json",
        "Other": "application/x-unknown",
    }
    assert set(samples) == set(FILE_KINDS)
    for kind, mime_type in samples.items():
        assert file_kind(mime_type) == kind


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("COMPLETED", ""),  # the normal case stays blank in the file list
        ("PENDING", "Waiting"),
        ("EXTRACTING", "Extracting"),
        ("ANALYZING", "Analyzing"),
        ("FAILED", "Failed"),
        ("NOT_PRESENT", "Missing"),
    ],
)
def test_document_status_label(status, expected):
    assert document_status_label(status) == expected


@pytest.mark.parametrize(
    ("result_data", "expected"),
    [
        ('{"summary": "ok"}', {"summary": "ok"}),
        ("{}", {}),
        (None, None),  # missing result_data
        ("", None),
        ("{not valid json", None),  # malformed JSON
        ('["a list"]', None),  # valid JSON but not an object
        ("42", None),
        ('"a string"', None),
    ],
)
def test_load_result_only_accepts_json_objects(result_data, expected):
    task = AnalysisTask(document_id=1, task_name="X", result_data=result_data)
    assert load_result(task) == expected


def test_load_result_handles_retry_status_tasks():
    task = AnalysisTask(
        document_id=1,
        task_name="X",
        status=TaskStatus.RETRIES,
        result_data='{"partial": true}',
    )
    assert load_result(task) == {"partial": True}

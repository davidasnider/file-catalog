"""The details of one file: key facts first, everything else on request."""

import json
import os
from datetime import datetime

import streamlit as st

from src.core.analyzer_names import (
    AUDIO_TRANSCRIBER_NAME,
    DEEP_SUMMARIZER_NAME,
    EMAIL_PARSER_NAME,
    ESTATE_ANALYZER_NAME,
    LANGUAGE_DETECTOR_NAME,
    LOCK_DETECTOR_NAME,
    METADATA_EXTRACTOR_NAME,
    OCR_CONFIDENCE_SCORER_NAME,
    PASSWORD_EXTRACTOR_NAME,
    PII_HARVESTER_NAME,
    ROUTER_NAME,
    SPREADSHEET_ANALYZER_NAME,
    SUMMARIZER_NAME,
    TEXT_EXTRACTOR_NAME,
    VIDEO_ANALYZER_NAME,
    VISION_ANALYZER_NAME,
)
from src.core.file_lock import NEEDS_PASSWORD
from src.db.models import AnalysisTask, Document, DocumentStatus, TaskStatus
from src.ui.file_types import file_kind
from src.ui.previews import render_preview
from src.ui.queries import fetch_document_tasks, fetch_search_match
from src.ui.snippets import plain, render_snippet, safe_markdown
from src.ui.status import (
    DOCUMENT_STATUS_LABELS,
    TASK_STATES,
    load_result,
    task_state,
)

# VisionAnalyzer's own threshold; the NSFW filter uses the same one.
NSFW_SCORE = 5

# The order of the full results. Other steps follow by name, and skipped ones come last.
RESULT_ORDER = [
    METADATA_EXTRACTOR_NAME,
    TEXT_EXTRACTOR_NAME,
    PASSWORD_EXTRACTOR_NAME,
    PII_HARVESTER_NAME,
]
HIDDEN_RESULT_KEYS = {"skipped", "source", "source_plugin"}


def render_details(document: Document, query: str) -> None:
    """Show a file's key facts, text and analysis results. query is the content search."""
    tasks = fetch_document_tasks(document.id)
    parsed = {task.id: load_result(task) for task in tasks}
    states = {task.id: task_state(task, parsed[task.id]) for task in tasks}
    # What each successful step found, by step name
    found = {
        task.task_name: parsed[task.id] or {}
        for task in tasks
        if states[task.id] == "done"
    }

    _render_header(document, found)
    if query:
        _render_search_match(query, document.id)

    overview, text, results = st.tabs(
        ["Overview", "Text", "All results"], key="details_tabs", on_change="rerun"
    )
    if overview.open:
        with overview:
            _render_overview(document, tasks, parsed, states, found)
    if text.open:
        with text:
            _render_text(found)
    if results.open:
        with results:
            _render_results(tasks, parsed, states)


def _render_header(document: Document, found: dict[str, dict]) -> None:
    st.subheader(plain(os.path.basename(document.path)), anchor=False)

    facts = [file_kind(document.mime_type)]
    if document.file_size is not None:
        facts.append(_format_size(document.file_size))
    if document.mtime is not None:
        try:
            modified = datetime.fromtimestamp(document.mtime).astimezone()
            facts.append(f"Modified {modified:%b %-d, %Y}")
        except (OverflowError, OSError, ValueError):
            pass
    st.caption(" · ".join(facts))

    with st.container(horizontal=True, gap="xsmall"):
        if document.status != DocumentStatus.COMPLETED:
            is_problem = document.status in (
                DocumentStatus.FAILED,
                DocumentStatus.NOT_PRESENT,
            )
            st.badge(
                DOCUMENT_STATUS_LABELS[document.status.name],
                icon=":material/error:" if is_problem else ":material/schedule:",
                color="red" if is_problem else "blue",
            )
        lock = found.get(LOCK_DETECTOR_NAME, {})
        if lock.get("lock"):
            st.badge(
                "Locked" if lock["lock"] == NEEDS_PASSWORD else "May be locked",
                icon=":material/lock:",
                color="orange",
                help=lock.get("reason"),
            )
        if found.get(ESTATE_ANALYZER_NAME, {}).get("is_estate_document"):
            st.badge("Estate", icon=":material/account_balance:", color="primary")
        if _passwords(found):
            st.badge("Passwords", icon=":material/key:", color="orange")
        if _is_nsfw(found):
            st.badge("NSFW", icon=":material/visibility_off:", color="red")
        if found.get(OCR_CONFIDENCE_SCORER_NAME, {}).get("needs_review"):
            st.badge("Hard to read scan", icon=":material/scanner:", color="orange")
        if category := found.get(ROUTER_NAME, {}).get("category"):
            st.badge(plain(category), color="gray")
        if language := found.get(LANGUAGE_DETECTOR_NAME, {}).get("language_name"):
            st.badge(plain(language), color="gray")


def _render_search_match(query: str, document_id: int) -> None:
    match = fetch_search_match(query, document_id) or {}
    snippets = {
        "In the summary": match.get("summary_snippet"),
        "In the text": match.get("content_snippet"),
    }
    # FTS returns the start of the other column too, even without a match in it
    snippets = {
        label: rendered
        for label, snippet in snippets.items()
        if "**" in (rendered := render_snippet(snippet or ""))
    }
    if snippets:
        with st.container(border=True, gap="xsmall"):
            for label, snippet in snippets.items():
                st.caption(label)
                st.markdown(f"…{snippet}…")


def _render_overview(document, tasks, parsed, states, found) -> None:
    if not tasks:
        st.warning(
            "This file has not been analyzed yet. It may still be waiting in the queue."
        )

    failed = [task.task_name for task in tasks if states[task.id] == "failed"]
    if failed:
        st.error(
            f"Failed: {', '.join(failed)}. The errors are under All results.",
            icon=":material/error:",
        )

    render_preview(document.path, document.mime_type)
    _render_summary(tasks, parsed)

    for name, key in (
        (VISION_ANALYZER_NAME, "description"),
        (VIDEO_ANALYZER_NAME, "visual_description"),
    ):
        if description := found.get(name, {}).get(key):
            st.markdown("**What it shows**")
            st.markdown(safe_markdown(str(description)))

    estate = found.get(ESTATE_ANALYZER_NAME, {})
    if estate.get("is_estate_document"):
        st.markdown("**Why it matters for the estate**")
        st.markdown(safe_markdown(str(estate.get("reasoning") or "No reason given.")))

    for email in found.get(EMAIL_PARSER_NAME, {}).get("emails") or []:
        _render_email(email)
    if sheets := found.get(SPREADSHEET_ANALYZER_NAME, {}).get("sheets"):
        st.markdown("**Sheets**")
        st.table(
            [
                {
                    "Sheet": plain(sheet.get("sheet_name", "")),
                    "Rows": sheet.get("total_rows"),
                    "Columns": sheet.get("total_columns"),
                }
                for sheet in sheets
            ],
            border="horizontal",
            alt="Size of each sheet in this spreadsheet",
        )

    _render_sensitive(found)

    st.caption("Location")
    st.code(document.path, language=None, wrap_lines=True)


def _choose_summary(
    tasks: list[AnalysisTask], parsed: dict[int, dict | None]
) -> AnalysisTask | None:
    """Prefer the deep summary of a long file, unless it was skipped or it failed."""
    by_name = {task.task_name: task for task in tasks}
    deep = by_name.get(DEEP_SUMMARIZER_NAME)
    if deep and deep.status != TaskStatus.FAILED:
        data = parsed[deep.id]
        if data and not data.get("skipped"):
            return deep
    return by_name.get(SUMMARIZER_NAME)


def _render_summary(tasks, parsed) -> None:
    task = _choose_summary(tasks, parsed)
    if not task:
        return
    data = parsed[task.id]
    if task.status == TaskStatus.FAILED:
        st.markdown("**Summary**")
        st.error(
            plain(task.error_message or "No error message"), title="The summary failed"
        )
    elif data is None:
        st.markdown("**Summary**")
        st.warning("The summary is not ready yet.")
    elif not data.get("skipped"):
        st.markdown("**Summary**")
        # extensive_summary comes from the DeepSummarizer
        summary = data.get("extensive_summary") or data.get("summary") or ""
        st.markdown(safe_markdown(str(summary)))
        st.caption(f"{task.task_name} · {plain(data.get('model', 'Unknown model'))}")


def _render_email(email: dict) -> None:
    facts = {
        label: plain(email[key])
        for label, key in (
            ("From", "from"),
            ("To", "to"),
            ("Cc", "cc"),
            ("Subject", "subject"),
            ("Date", "date"),
        )
        if email.get(key)
    }
    attachments = [
        str(attachment.get("filename")) for attachment in email.get("attachments") or []
    ]
    if attachments:
        facts["Attachments"] = plain(", ".join(attachments))
    if facts:
        st.markdown("**Email**")
        st.table(facts, border="horizontal", alt="Sender, recipients and subject")


def _is_nsfw(found: dict[str, dict]) -> bool:
    score = found.get(VISION_ANALYZER_NAME, {}).get("adult_content_score")
    return isinstance(score, int | float) and score >= NSFW_SCORE


def _passwords(found: dict[str, dict]) -> list:
    """Every password found, by either of the two steps that look for them."""
    pii = found.get(PII_HARVESTER_NAME, {}).get("pii") or {}
    lists = (
        found.get(PASSWORD_EXTRACTOR_NAME, {}).get("passwords"),
        pii.get("passwords"),
        pii.get("secrets"),
    )
    return [item for items in lists if isinstance(items, list) for item in items]


def _render_sensitive(found: dict[str, dict]) -> None:
    pii = found.get(PII_HARVESTER_NAME, {}).get("pii") or {}
    groups = {"Passwords": _passwords(found)}
    for key, items in pii.items():
        if key not in ("passwords", "secrets") and isinstance(items, list):
            groups[key.replace("_", " ").capitalize()] = items
    groups = {name: items for name, items in groups.items() if items}
    if not groups:
        return
    counts = ", ".join(f"{len(items)} {name.lower()}" for name, items in groups.items())
    with st.expander(f"Personal info: {plain(counts)}", icon=":material/lock:"):
        for name, items in groups.items():
            st.caption(plain(name))
            st.code("\n".join(str(item) for item in items), language=None)


def _render_text(found: dict[str, dict]) -> None:
    texts = {
        "Extracted text": found.get(TEXT_EXTRACTOR_NAME, {}).get("text"),
        "Transcript": found.get(AUDIO_TRANSCRIBER_NAME, {}).get("text"),
    }
    if not texts["Extracted text"]:
        emails = found.get(EMAIL_PARSER_NAME, {}).get("emails") or []
        bodies = [email["body_text"] for email in emails if email.get("body_text")]
        texts["Email body"] = "\n\n".join(bodies)
    texts = {label: text for label, text in texts.items() if text}
    if not texts:
        st.warning(
            "No text was found in this file. It may be empty, or hold only pictures."
        )
    for label, text in texts.items():
        st.caption(f"{label}, {len(text):,} characters")
        st.code(text, language=None, wrap_lines=True)


def _render_results(tasks, parsed, states) -> None:
    if not tasks:
        st.warning("No analysis steps have run for this file yet.")

    def sort_key(task):
        name = task.task_name
        order = RESULT_ORDER.index(name) if name in RESULT_ORDER else len(RESULT_ORDER)
        return order, name

    skipped = []
    for task in sorted(tasks, key=sort_key):
        state = states[task.id]
        if state == "skipped":
            skipped.append(task)
            continue
        with st.expander(
            f"{TASK_STATES[state]} {task.task_name} v{task.plugin_version} · {state}",
            expanded=state == "failed",
        ):
            _render_result(task, parsed[task.id])

    if skipped:
        with st.expander(f"{TASK_STATES['skipped']} {len(skipped)} skipped"):
            for task in skipped:
                data = parsed[task.id]
                reason = data.get("reason") or data.get("error") or "No reason given"
                st.markdown(
                    f"**{task.task_name}** v{task.plugin_version}: {plain(reason)}"
                )


def _render_result(task: AnalysisTask, data: dict | None) -> None:
    if task.status == TaskStatus.FAILED:
        st.error(
            plain(task.error_message or "No error message"), icon=":material/error:"
        )
    elif not task.result_data:
        st.warning("No result yet. The step may still be running.")
    elif data is None:
        st.warning("The saved result can't be read. This is its raw content.")
        st.code(task.result_data, language=None, wrap_lines=True)
    else:
        for key, value in data.items():
            if key in HIDDEN_RESULT_KEYS:
                continue
            label = plain(key.replace("_", " ").capitalize())
            text = str(value)
            if isinstance(value, list | dict):
                st.markdown(f"**{label}**")
                st.code(
                    json.dumps(value, indent=2, ensure_ascii=False), language="json"
                )
            elif len(text) > 200 or "\n" in text:
                st.markdown(f"**{label}**")
                st.code(text, language=None, wrap_lines=True)
            else:
                st.markdown(f"**{label}:** {plain(text)}")


def _format_size(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if round(value) < 1000 or unit == "GB":
            break
        value /= 1000
    return (
        f"{value:.0f} {unit}"
        if value >= 10 or unit == "bytes"
        else f"{value:.1f} {unit}"
    )

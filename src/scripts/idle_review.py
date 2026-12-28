"""Repairs and reviews a few analysis results while nothing else uses the GPU."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from setproctitle import setproctitle
from sqlalchemy import delete, text, update
from sqlmodel import select

from src.core.analyzer_names import (
    DEEP_SUMMARIZER_NAME,
    ESTATE_ANALYZER_NAME,
    PASSWORD_EXTRACTOR_NAME,
    PII_HARVESTER_NAME,
    ROUTER_NAME,
    SUMMARIZER_NAME,
)
from src.core.gpu_idle import GpuBusy, IdleGate, ServerUnavailable, TimeLimitReached
from src.core.judge import TaskJudge
from src.core.text_utils import get_all_extracted_text, repair_and_load_json
from src.db.engine import async_session_maker, engine
from src.db.fts import sync_document_to_fts
from src.db.models import AnalysisTask, Document, ReviewResult, TaskStatus
from src.llm.factory import get_llm_provider
from src.plugins.deep_summarizer import DeepSummarizerPlugin
from src.plugins.estate_analyzer import EstateAnalyzerPlugin
from src.plugins.password_extractor import PasswordExtractorPlugin
from src.plugins.pii_harvester import PIIHarvesterPlugin
from src.plugins.router import RouterPlugin
from src.plugins.summarizer import SummarizerPlugin
from src.scripts.evaluate_summaries import build_context_from_tasks

logger = logging.getLogger(__name__)

DATABASE_FILE = Path("file_catalog.db")
LOCK_FILE = Path("file_catalog.db.review.lock")
MAX_ATTEMPTS = 3
# Longer texts would keep the GPU busy too long, in one call or in many.
MAX_SOURCE_CHARS = 200_000
MISSED_ESTATE_SAMPLE = 300

PLUGINS = {
    ROUTER_NAME: RouterPlugin,
    ESTATE_ANALYZER_NAME: EstateAnalyzerPlugin,
    PASSWORD_EXTRACTOR_NAME: PasswordExtractorPlugin,
    PII_HARVESTER_NAME: PIIHarvesterPlugin,
    DEEP_SUMMARIZER_NAME: DeepSummarizerPlugin,
    SUMMARIZER_NAME: SummarizerPlugin,
}

# CASE keeps json_extract from raising on rows that don't hold valid JSON.
_RESULT = "CASE WHEN json_valid(t.result_data) THEN t.result_data ELSE '{}' END"
_SKIPPED = f"json_extract({_RESULT}, '$.skipped')"
_LLM_FAILED = f"{_SKIPPED} = 1 AND json_extract({_RESULT}, '$.error') IS NOT NULL"
_CATEGORY = (
    "(SELECT json_extract(r.result_data, '$.category') FROM analysistask r "
    "WHERE r.document_id = t.document_id AND r.task_name = 'Router' "
    "AND json_valid(r.result_data))"
)
_IMPORTANT = f"{_SKIPPED} = 0 AND {_CATEGORY} IN ('Financial', 'Legal/Estate')"
_OTHER = f"{_SKIPPED} = 0 AND {_CATEGORY} IN ('GenericText', 'Technical')"
_LEAKED = "has_leaked_reasoning(t.result_data)"  # See _add_sql_function
_SUMMARIZERS = (SUMMARIZER_NAME, DEEP_SUMMARIZER_NAME)


@dataclass(frozen=True)
class Check:
    name: str
    kind: str  # "repair", "compare" or "judge"
    task_names: Tuple[str, ...]
    condition: str
    sample_size: Optional[int] = None


# In order of priority
CHECKS = [
    Check(
        "repair-router",
        "repair",
        (ROUTER_NAME,),
        f"json_extract({_RESULT}, '$.method') = 'error_fallback'",
    ),
    Check("repair-estate", "repair", (ESTATE_ANALYZER_NAME,), _LLM_FAILED),
    Check("repair-passwords", "repair", (PASSWORD_EXTRACTOR_NAME,), _LLM_FAILED),
    Check("repair-pii", "repair", (PII_HARVESTER_NAME,), _LLM_FAILED),
    Check("repair-deep-summary", "repair", (DEEP_SUMMARIZER_NAME,), _LLM_FAILED),
    Check("estate", "compare", (ESTATE_ANALYZER_NAME,), f"{_SKIPPED} = 0"),
    Check("passwords", "compare", (PASSWORD_EXTRACTOR_NAME,), f"{_SKIPPED} = 0"),
    # Documents that the Router kept away from the estate check
    Check(
        "missed-estate",
        "compare",
        (ESTATE_ANALYZER_NAME,),
        f"{_SKIPPED} = 1 AND json_extract({_RESULT}, '$.error') IS NULL "
        f"AND {_CATEGORY} IN ('GenericText', 'Technical')",
        sample_size=MISSED_ESTATE_SAMPLE,
    ),
    # A leaked summary is known to be bad, so replace it without judging it first.
    Check(
        "repair-important-summaries",
        "repair",
        _SUMMARIZERS,
        f"{_IMPORTANT} AND {_LEAKED}",
    ),
    Check(
        "important-summaries",
        "judge",
        _SUMMARIZERS,
        f"{_IMPORTANT} AND NOT {_LEAKED}",
    ),
    Check("repair-other-summaries", "repair", _SUMMARIZERS, f"{_OTHER} AND {_LEAKED}"),
    Check("other-summaries", "judge", _SUMMARIZERS, f"{_OTHER} AND NOT {_LEAKED}"),
]


@dataclass
class Outcome:
    verdict: str
    reasoning: Optional[str] = None
    scores: Optional[Dict[str, Any]] = None
    proposed: Optional[Dict[str, Any]] = None
    # New results to save, by task name
    repairs: Dict[str, Dict[str, Any]] = field(default_factory=dict)


def has_leaked_reasoning(result_data: Optional[str]) -> bool:
    """Tell whether a saved summary contains the model's reasoning."""
    try:
        data = json.loads(result_data or "")
        summary = (data.get("summary") or data.get("extensive_summary") or "").strip()
    except (ValueError, AttributeError):
        return False
    try:
        return SummarizerPlugin()._strip_thinking(summary) != summary
    except ValueError:
        return True


async def _add_sql_function(session) -> None:
    """Make has_leaked_reasoning available to the queries of the checks."""
    connection = await (await session.connection()).get_raw_connection()
    await connection.driver_connection.create_function(
        "has_leaked_reasoning", 1, has_leaked_reasoning
    )


def _queue_sql(check: Check, columns: str) -> Tuple[str, Dict[str, Any]]:
    names = {f"name{i}": name for i, name in enumerate(check.task_names)}
    sql = (
        f"SELECT {columns} FROM analysistask t "
        "JOIN document d ON d.id = t.document_id "
        "LEFT JOIN reviewresult v ON v.task_id = t.id AND v.check_name = :check_name "
        f"WHERE t.task_name IN ({', '.join(':' + key for key in names)}) "
        "AND t.status = 'COMPLETED' AND d.status = 'COMPLETED' "
        # A repaired result that matches the condition again is broken again.
        "AND (v.id IS NULL OR v.verdict = 'REPAIRED' "
        "OR (v.verdict = 'ERROR' AND v.attempts < :max_attempts)) "
        f"AND {check.condition}"
    )
    return sql, {**names, "check_name": check.name, "max_attempts": MAX_ATTEMPTS}


async def _count(session, check: Check) -> int:
    """Count the results that still wait for this check."""
    await _add_sql_function(session)
    sql, params = _queue_sql(check, "COUNT(*)")
    waiting = (await session.execute(text(sql), params)).scalar_one()
    if check.sample_size is None:
        return waiting
    done = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM reviewresult WHERE check_name = :check_name "
                "AND NOT (verdict = 'ERROR' AND attempts < :max_attempts)"
            ),
            {"check_name": check.name, "max_attempts": MAX_ATTEMPTS},
        )
    ).scalar_one()
    return min(waiting, max(0, check.sample_size - done))


async def next_task_ids(session, check: Check, limit: int) -> List[int]:
    order = "v.id IS NOT NULL, t.id"  # New results before failed attempts
    if check.sample_size is not None:
        limit = min(limit, await _count(session, check))
        # A fixed shuffle, so that every run continues the same random sample
        order = "(t.id * 2654435761) % 4294967296"
    await _add_sql_function(session)
    sql, params = _queue_sql(check, "t.id")
    rows = await session.execute(
        text(f"{sql} ORDER BY {order} LIMIT :limit"), {**params, "limit": limit}
    )
    return list(rows.scalars().all())


async def _run_plugin(
    name: str, doc: Document, context: Dict[str, Any]
) -> Dict[str, Any]:
    """Run a plugin again. Raises ValueError if it has no usable result."""
    result = await PLUGINS[name]().analyze(doc.path, doc.mime_type or "", context)
    if result.get("skipped") or result.get("method") == "error_fallback":
        raise ValueError(result.get("error") or f"{name} returned no result.")
    return result


def _compare_estate(old: Dict[str, Any], new: Dict[str, Any]) -> Outcome:
    before = bool(old.get("is_estate_document"))
    after = bool(new.get("is_estate_document"))
    if before == after:
        return Outcome("PASSED")
    reasoning = f"Was {before}, now {after}: {new.get('reasoning', '')}"
    return Outcome("FAILED", reasoning, proposed=new)


def _compare_passwords(
    old: Dict[str, Any], new: Dict[str, Any], source: str
) -> Outcome:
    """Compare the values, but put only counts in the reasoning."""
    source = " ".join(source.split())

    def in_source(value: str) -> bool:
        return " ".join(value.split()) in source

    before = {str(p).strip() for p in old.get("passwords") or []}
    found = {str(p).strip() for p in new["passwords"]}
    after = {p for p in found if in_source(p)}
    if before == after:
        return Outcome("PASSED")
    reasoning = (
        f"{len(after - before)} new, {len(before - after)} no longer found, "
        f"{sum(not in_source(p) for p in before)} saved values not in the source text"
    )
    proposed = {**new, "passwords": [p for p in new["passwords"] if p.strip() in after]}
    return Outcome("FAILED", reasoning, proposed=proposed)


async def _score_summary(
    judge: TaskJudge, name: str, result: Dict[str, Any], context: Dict[str, Any]
) -> Tuple[bool, Dict[str, Any]]:
    prompt = judge._get_evaluation_prompt(
        name,
        result,
        context,
        max_source_chars=MAX_SOURCE_CHARS,
        max_summary_chars=MAX_SOURCE_CHARS,
    )
    if not prompt:
        raise ValueError("There is no source text to compare with.")
    max_tokens = await judge.provider.get_safe_output_tokens(prompt)
    response = await judge.provider.generate(
        prompt, temperature=0.0, max_tokens=max_tokens, enable_thinking=True
    )
    scores = repair_and_load_json(response)
    keys = ("accuracy", "coverage", "hallucination_free")
    if not all(isinstance(scores.get(key), (int, float)) for key in keys):
        raise ValueError("The judge returned no usable scores.")
    return judge._check_passed(name, scores), scores


async def _judge_summary(
    judge: TaskJudge,
    name: str,
    doc: Document,
    old: Dict[str, Any],
    context: Dict[str, Any],
) -> Outcome:
    passed, scores = await _score_summary(judge, name, old, context)
    reasoning = str(scores.pop("reasoning", ""))
    if passed:
        return Outcome("PASSED", reasoning, {"current": scores})
    outcome = Outcome("FAILED", reasoning, {"current": scores})
    try:
        outcome.proposed = await _run_plugin(name, doc, context)
        _, new_scores = await _score_summary(judge, name, outcome.proposed, context)
        new_scores.pop("reasoning", None)
        outcome.scores["proposed"] = new_scores
    except Exception as e:
        # Keep the verdict even if there is no better summary to propose.
        outcome.reasoning += f"\n(No complete proposal: {type(e).__name__}: {e})"
    return outcome


async def _repair(name: str, doc: Document, context: Dict[str, Any]) -> Outcome:
    repairs = {name: await _run_plugin(name, doc, context)}
    if name == ROUTER_NAME:
        # The estate check never ran if the fallback category didn't call for it.
        context = {**context, **repairs}
        if EstateAnalyzerPlugin().should_run(doc.path, doc.mime_type or "", context):
            repairs[ESTATE_ANALYZER_NAME] = await _run_plugin(
                ESTATE_ANALYZER_NAME, doc, context
            )
    return Outcome("REPAIRED", repairs=repairs)


async def _replace_result(session, task: AnalysisTask, result: Dict[str, Any]) -> None:
    """Save a repaired result, unless another process changed the task meanwhile."""
    updated = await session.execute(
        update(AnalysisTask)
        .where(
            AnalysisTask.id == task.id,
            AnalysisTask.status == TaskStatus.COMPLETED,
            AnalysisTask.result_data.is_not_distinct_from(task.result_data),
        )
        .values(
            result_data=json.dumps(result),
            plugin_version=PLUGINS[task.task_name]._analyzer_version,
            updated_at=datetime.now(timezone.utc),
            judged_at=None,
            error_message=None,
        )
    )
    if updated.rowcount != 1:
        raise ValueError(f"{task.task_name} changed during the repair.")


async def _save_outcome(
    check: Check,
    task: AnalysisTask,
    tasks: List[AnalysisTask],
    model: str,
    outcome: Outcome,
) -> None:
    """Save the verdict and any repaired results in one transaction."""
    async with async_session_maker() as session:
        for other in tasks:
            if other.task_name in outcome.repairs:
                await _replace_result(session, other, outcome.repairs[other.task_name])
        review = (
            await session.execute(
                select(ReviewResult).where(
                    ReviewResult.task_id == task.id,
                    ReviewResult.check_name == check.name,
                )
            )
        ).scalar_one_or_none()
        if review is None:
            review = ReviewResult(task_id=task.id, check_name=check.name, attempts=0)
        review.attempts += 1
        review.verdict = outcome.verdict
        review.model = model
        review.result_hash = _digest(task.result_data)
        review.reasoning = outcome.reasoning[:2000] if outcome.reasoning else None
        review.scores = json.dumps(outcome.scores) if outcome.scores else None
        review.proposed_result = (
            json.dumps(outcome.proposed) if outcome.proposed else None
        )
        review.created_at = datetime.now(timezone.utc)
        session.add(review)
        if outcome.repairs.keys() & set(_SUMMARIZERS):
            # Commits too, so search never shows a summary that was replaced.
            await sync_document_to_fts(session, task.document_id)
        await session.commit()


def _digest(result_data: Optional[str]) -> str:
    return hashlib.sha256((result_data or "").encode()).hexdigest()


async def _check_task(
    check: Check,
    task: AnalysisTask,
    doc: Document,
    context: Dict[str, Any],
    gate: IdleGate,
    judge: TaskJudge,
) -> Outcome:
    name = task.task_name
    source = get_all_extracted_text(context)
    reads_everything = check.kind == "judge" or name == DEEP_SUMMARIZER_NAME
    if reads_everything and len(source) > MAX_SOURCE_CHARS:
        return Outcome("SKIPPED", f"Text has {len(source)} characters.")
    await gate.before_document()
    if check.kind == "repair":
        return await _repair(name, doc, context)
    old = context.get(name, {})
    if check.kind == "judge":
        return await _judge_summary(judge, name, doc, old, context)
    new = await _run_plugin(name, doc, context)
    if name == PASSWORD_EXTRACTOR_NAME:
        return _compare_passwords(old, new, source)
    return _compare_estate(old, new)


async def review_task(
    check: Check, task_id: int, gate: IdleGate, judge: TaskJudge
) -> str:
    """Run one check on one task, save the outcome and return the verdict."""
    # Close this session before the LLM calls, which can take minutes.
    async with async_session_maker() as session:
        task = await session.get(AnalysisTask, task_id)
        doc = await session.get(Document, task.document_id)
        rows = await session.execute(
            select(AnalysisTask).where(
                AnalysisTask.document_id == doc.id,
                AnalysisTask.status == TaskStatus.COMPLETED,
            )
        )
        tasks = list(rows.scalars().all())

    async def save(outcome: Outcome) -> str:
        await _save_outcome(check, task, tasks, gate.model or "", outcome)
        return outcome.verdict

    try:
        context = build_context_from_tasks(tasks)
        return await save(await _check_task(check, task, doc, context, gate, judge))
    except TimeLimitReached:
        # Count the attempt, or a slow document would block the queue forever.
        await save(Outcome("ERROR", "Out of time."))
        raise
    except Exception as e:
        return await save(Outcome("ERROR", f"{type(e).__name__}: {e}"))


async def forget_outdated_reviews() -> None:
    """Delete the verdicts on results that have changed or no longer exist."""
    async with async_session_maker() as session:
        rows = await session.stream(
            select(
                ReviewResult.id,
                ReviewResult.verdict,
                ReviewResult.result_hash,
                AnalysisTask.id,
                AnalysisTask.result_data,
            ).join(AnalysisTask, AnalysisTask.id == ReviewResult.task_id, isouter=True)
        )
        outdated = [
            review_id
            async for review_id, verdict, digest, task_id, result_data in rows
            # A repair changes the result itself, so its hash never matches.
            if task_id is None
            or (verdict != "REPAIRED" and _digest(result_data) != digest)
        ]
        for i in range(0, len(outdated), 500):
            await session.execute(
                delete(ReviewResult).where(ReviewResult.id.in_(outdated[i : i + 500]))
            )
        await session.commit()


async def run(checks: List[Check], max_files: int, minutes: float, gate) -> Counter:
    """
    Work through the checks in order and count the verdicts.

    Verdicts are saved as they come in. Raises ServerUnavailable if the model server
    has a problem, so that it doesn't look like a busy GPU.
    """
    counts: Counter = Counter()
    try:
        if not await gate.is_quiet():
            return counts
        llm = get_llm_provider(is_vision=False)
        if isinstance(llm, str):
            raise ServerUnavailable(llm)
        gate.guard(llm)
        await forget_outdated_reviews()
        judge = TaskJudge(llm)
        stop_at = time.monotonic() + minutes * 60
        for check in checks:
            async with async_session_maker() as session:
                task_ids = await next_task_ids(
                    session, check, max_files - counts.total()
                )
            for task_id in task_ids:
                if time.monotonic() >= stop_at:
                    return counts
                counts[check.name, await review_task(check, task_id, gate, judge)] += 1
            if counts.total() >= max_files:
                break
    except (GpuBusy, TimeLimitReached):
        pass
    return counts


async def print_status() -> None:
    async with async_session_maker() as session:
        rows = await session.execute(
            text("SELECT check_name, verdict, COUNT(*) FROM reviewresult GROUP BY 1, 2")
        )
        verdicts: Dict[str, List[str]] = {}
        for name, verdict, count in rows.all():
            verdicts.setdefault(name, []).append(f"{verdict.lower()} {count}")
        for check in CHECKS:
            waiting = await _count(session, check)
            print(
                f"{check.name}: waiting {waiting}",
                *verdicts.get(check.name, []),
                sep=", ",
            )


async def print_failed(limit: int) -> None:
    async with async_session_maker() as session:
        rows = await session.execute(
            select(ReviewResult, Document.path)
            .join(AnalysisTask, AnalysisTask.id == ReviewResult.task_id)
            .join(Document, Document.id == AnalysisTask.document_id)
            .where(ReviewResult.verdict == "FAILED")
            .order_by(ReviewResult.created_at.desc())
            .limit(limit)
        )
        for review, path in rows.all():
            print(f"[{review.id}] {review.check_name}: {path}\n    {review.reasoning}")


def _format_scores(raw: Optional[str]) -> str:
    """Turn the stored JSON scores into one readable line."""
    if not raw:
        return "-"
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if not isinstance(data, dict):
        return raw
    parts = []
    for side in ("current", "proposed"):
        metrics = data.get(side)
        if isinstance(metrics, dict):
            rendered = ", ".join(f"{key} {value}" for key, value in metrics.items())
            parts.append(f"{side}: {rendered}")
    return "; ".join(parts) if parts else raw


async def print_review(review_id: int) -> bool:
    async with async_session_maker() as session:
        review = await session.get(ReviewResult, review_id)
        if review is None:
            print(f"There is no review {review_id}.", file=sys.stderr)
            return False
        task = await session.get(AnalysisTask, review.task_id)
        doc = await session.get(Document, task.document_id)
    print(f"File: {doc.path}")
    print(f"Check: {review.check_name}, {review.verdict}, by {review.model}")
    print(f"Reasoning: {review.reasoning}")
    print(f"Scores: {_format_scores(review.scores)}")
    if review.verdict != "REPAIRED" and _digest(task.result_data) != review.result_hash:
        print("Note: the current result changed after this review.")
    for title, data in (
        ("Current result", task.result_data),
        ("Proposed result", review.proposed_result),
    ):
        print(f"\n{title}:\n{json.dumps(json.loads(data), indent=2) if data else '-'}")
    return True


async def _main(args: argparse.Namespace) -> int:
    # Don't call init_db here: it drops every table if a column is missing.
    async with engine.begin() as connection:
        await connection.run_sync(ReviewResult.__table__.create, checkfirst=True)
    if args.status:
        await print_status()
        return 0
    if args.failed:
        await print_failed(args.failed)
        return 0
    if args.show is not None:
        return 0 if await print_review(args.show) else 1

    with LOCK_FILE.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # Another run is still working
        checks = [c for c in CHECKS if not args.check or c.name in args.check]
        try:
            counts = await run(checks, args.max_files, args.minutes, IdleGate())
        except ServerUnavailable as e:
            print(f"Model server unavailable: {e}", file=sys.stderr)
            return 1
    # Hermes delivers whatever is printed, so stay silent when nothing was done.
    if counts:
        print(f"Reviewed {counts.total()} results while the GPU was idle:")
        for (name, verdict), count in counts.items():
            print(f"- {name}: {count} {verdict.lower()}")
    return 0


def main() -> int:
    setproctitle("file-catalog idle review")
    parser = argparse.ArgumentParser(
        description=(
            "Repair and review a few analysis results, but only while nothing else "
            "uses the GPU. Prints nothing if the GPU is busy."
        )
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=20,
        help="Most results to process in one run (default: 20)",
    )
    parser.add_argument(
        "--minutes",
        type=float,
        default=10,
        help="Start no new document after this many minutes (default: 10)",
    )
    parser.add_argument(
        "--check",
        action="append",
        choices=[check.name for check in CHECKS],
        help="Run only this check. Can be repeated",
    )
    info = parser.add_mutually_exclusive_group()
    info.add_argument(
        "--status", action="store_true", help="Show the progress of each check"
    )
    info.add_argument(
        "--failed",
        type=int,
        nargs="?",
        const=20,
        metavar="N",
        help="List the latest N failed reviews (default: 20)",
    )
    info.add_argument(
        "--show",
        type=int,
        metavar="ID",
        help="Show one review with both results. This can print passwords",
    )
    args = parser.parse_args()
    # Plugins log file paths and model replies, which don't belong in cron output.
    logging.getLogger().setLevel(logging.CRITICAL)
    if not DATABASE_FILE.exists():
        print(
            "Run this from the project root: no file_catalog.db here.", file=sys.stderr
        )
        return 1
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())

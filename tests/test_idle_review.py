import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from openai import APIConnectionError, APITimeoutError
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import sessionmaker
from sqlmodel import select

from src.core import gpu_idle
from src.core.gpu_idle import GpuBusy, IdleGate, ServerUnavailable, TimeLimitReached
from src.db.models import AnalysisTask, Document, DocumentStatus, ReviewResult
from src.db.models import TaskStatus
from src.scripts import idle_review

IDLE = {
    "active_requests": 0,
    "waiting_requests": 0,
    "models_loading": 0,
    "loaded_models": ["Real-Model"],
    "total_requests": 7,
}


@pytest.fixture
def server(monkeypatch):
    """A fake model server and GPU, both idle."""
    state = {"status": dict(IDLE), "gpu": 0, "loaded": True}

    def get_json(path):
        if path == "/api/status":
            return state["status"]
        model = {"id": "Real-Model", "model_alias": "alias", "loaded": state["loaded"]}
        return {"models": [model]}

    monkeypatch.setattr(gpu_idle, "_get_json", get_json)
    monkeypatch.setattr(gpu_idle, "gpu_percent", lambda: state["gpu"])
    monkeypatch.setattr(gpu_idle.config, "llm_model_path", "alias")
    monkeypatch.setattr(gpu_idle.asyncio, "sleep", AsyncMock())
    return state


@pytest.fixture
async def catalog(test_engine, monkeypatch):
    """Returns a function that adds a document with the given results."""
    maker = sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(idle_review, "async_session_maker", maker)

    async def add(**results):
        async with maker() as session:
            doc = Document(path="/doc", status=DocumentStatus.COMPLETED)
            session.add(doc)
            await session.flush()
            for name, result in results.items():
                session.add(
                    AnalysisTask(
                        document_id=doc.id,
                        task_name=name,
                        status=TaskStatus.COMPLETED,
                        result_data=json.dumps(result),
                    )
                )
            await session.commit()

    async def read():
        async with maker() as session:
            tasks = (await session.execute(select(AnalysisTask))).scalars().all()
            reviews = (await session.execute(select(ReviewResult))).scalars().all()
        return {t.task_name: json.loads(t.result_data) for t in tasks}, reviews

    return add, read


def make_llm(monkeypatch, *replies):
    llm = MagicMock(generate=AsyncMock(side_effect=replies), model_name="alias")
    llm.get_safe_output_tokens = AsyncMock(return_value=100)
    for module in ("router", "estate_analyzer", "password_extractor", "summarizer"):
        monkeypatch.setattr(f"src.plugins.{module}.get_llm_provider", lambda **k: llm)
    monkeypatch.setattr(idle_review, "get_llm_provider", lambda **k: llm)
    return llm


async def review(name, gate=None):
    checks = [check for check in idle_review.CHECKS if check.name == name]
    return dict(await idle_review.run(checks, 5, 1, gate or IdleGate(0)))


@pytest.mark.parametrize(
    "change",
    [
        {"gpu": 90},
        {"loaded": False},
        {"status": {**IDLE, "active_requests": 1}},
        {"status": {**IDLE, "waiting_requests": 1}},
    ],
)
async def test_busy_gpu_is_not_quiet(server, change):
    assert await IdleGate(0).is_quiet()
    server.update(change)
    assert not await IdleGate(0).is_quiet()


async def test_gate_yields_to_other_clients_but_not_to_itself(server):
    gate = IdleGate(0, max_wait_seconds=0)
    assert await gate.is_quiet()
    llm = MagicMock(generate=AsyncMock(return_value="ok"))
    gate.guard(llm)
    await llm.generate("prompt")
    server["status"]["total_requests"] += 1
    gate.is_quiet = AsyncMock(return_value=False)
    assert await llm.generate("prompt") == "ok"
    server["status"]["total_requests"] += 2
    with pytest.raises(GpuBusy):
        await llm.generate("prompt")
    gate.deadline = 0
    with pytest.raises(TimeLimitReached):
        await llm.generate("prompt")


async def test_our_own_gpu_load_does_not_start_a_new_wait(server, monkeypatch):
    loads = iter([90, 0, 0])
    monkeypatch.setattr(gpu_idle, "gpu_percent", lambda: next(loads))
    gate = IdleGate(0)
    gate._wait_until_quiet = AsyncMock()
    await gate.before_document()
    gate._wait_until_quiet.assert_not_awaited()


async def test_gate_separates_server_problems_from_document_problems(server):
    errors = [APIConnectionError(request=MagicMock()), APITimeoutError(MagicMock())]
    llm = MagicMock(generate=AsyncMock(side_effect=errors))
    gate = IdleGate(0)
    assert await gate.is_quiet()
    gate.guard(llm)
    with pytest.raises(ServerUnavailable):
        await llm.generate("prompt")
    with pytest.raises(APITimeoutError):
        await llm.generate("prompt")


async def test_router_repair_also_runs_the_missed_estate_check(
    server, catalog, monkeypatch
):
    add, read = catalog
    await add(
        TextExtractor={"text": "My last will"},
        Router={"category": "GenericText", "method": "error_fallback"},
        EstateAnalyzer={"skipped": True, "reason": "Condition not met by should_run"},
    )
    estate = {"is_estate_document": True, "reasoning": "A will"}
    make_llm(monkeypatch, '{"category": "Legal/Estate"}', json.dumps(estate))
    assert await review("repair-router") == {("repair-router", "REPAIRED"): 1}
    results, _ = await read()
    assert results["Router"] == {"category": "Legal/Estate", "method": "llm"}
    assert results["EstateAnalyzer"] == {**estate, "skipped": False}
    assert await review("repair-router") == {}


async def test_password_review_reports_only_and_hides_values(
    server, catalog, monkeypatch
):
    add, read = catalog
    old = {"passwords": ["invented"], "skipped": False}
    await add(TextExtractor={"text": "Password: hunter22"}, PasswordExtractor=old)
    make_llm(monkeypatch, '{"passwords": ["hunter22", "not-in-text"]}')
    assert await review("passwords") == {("passwords", "FAILED"): 1}
    results, [saved] = await read()
    assert results["PasswordExtractor"] == old
    assert json.loads(saved.proposed_result)["passwords"] == ["hunter22"]
    assert "hunter22" not in saved.reasoning and "invented" not in saved.reasoning


async def test_interrupted_and_failed_reviews_keep_the_result(
    server, catalog, monkeypatch
):
    add, read = catalog
    old = {"is_estate_document": False, "skipped": False}
    await add(EmailParser={"emails": [{"body_text": "Hi"}]}, EstateAnalyzer=old)
    make_llm(monkeypatch, GpuBusy(), "not json", "not json", "not json")
    assert await review("estate") == {}
    assert (await read())[1] == []  # Not counted as an attempt
    for _ in range(idle_review.MAX_ATTEMPTS):
        assert await review("estate") == {("estate", "ERROR"): 1}
    assert await review("estate") == {}
    assert (await read())[0]["EstateAnalyzer"] == old


def scores(value):
    keys = ("accuracy", "coverage", "hallucination_free")
    return json.dumps({**dict.fromkeys(keys, value), "reasoning": "Because"})


@pytest.mark.parametrize("new_summary", ["Better.", RuntimeError("no reply")])
async def test_bad_summary_fails_even_without_a_proposal(
    server, catalog, monkeypatch, new_summary
):
    add, read = catalog
    old = {"summary": "Wrong.", "skipped": False}
    await add(
        TextExtractor={"text": "Bill"}, Router={"category": "Financial"}, Summarizer=old
    )
    make_llm(monkeypatch, scores(2), new_summary, scores(5))
    assert await review("important-summaries") == {("important-summaries", "FAILED"): 1}
    results, [saved] = await read()
    assert results["Summarizer"] == old
    assert json.loads(saved.scores)["current"]["accuracy"] == 2
    if new_summary == "Better.":
        assert json.loads(saved.proposed_result)["summary"] == "Better."
        assert json.loads(saved.scores)["proposed"]["accuracy"] == 5


async def create_search_index():
    async with idle_review.async_session_maker() as session:
        await session.execute(
            text(
                "CREATE VIRTUAL TABLE document_fts USING fts5(document_id, path, content, summary)"
            )
        )
        await session.commit()


async def test_repaired_deep_summary_is_searchable(server, catalog, monkeypatch):
    add, _ = catalog
    await add(DeepSummarizer={"skipped": True, "error": "507"})
    await create_search_index()
    make_llm(monkeypatch)
    repaired = {"summary": "A long story.", "skipped": False}
    monkeypatch.setattr(idle_review, "_run_plugin", AsyncMock(return_value=repaired))
    name = "repair-deep-summary"
    assert await review(name) == {(name, "REPAIRED"): 1}
    async with idle_review.async_session_maker() as session:
        rows = await session.execute(text("SELECT summary FROM document_fts"))
        assert rows.scalars().all() == ["A long story."]


async def test_leaked_summary_is_replaced_but_not_judged(server, catalog, monkeypatch):
    add, read = catalog
    leaked = "Here's a thinking process:\n1. Read it.\n\nA bill."
    await add(
        TextExtractor={"text": "Bill"},
        Router={"category": "Financial"},
        Summarizer={"summary": leaked, "skipped": False},
    )
    await create_search_index()
    make_llm(monkeypatch, leaked, "A clean bill.", scores(5))
    assert await review("important-summaries") == {}
    name = "repair-important-summaries"
    assert await review(name) == {(name, "ERROR"): 1}
    assert (await read())[0]["Summarizer"]["summary"] == leaked
    assert await review(name) == {(name, "REPAIRED"): 1}
    assert (await read())[0]["Summarizer"]["summary"] == "A clean bill."
    async with idle_review.async_session_maker() as session:
        rows = await session.execute(text("SELECT summary FROM document_fts"))
        assert rows.scalars().all() == ["A clean bill."]
    assert await review("important-summaries") == {("important-summaries", "PASSED"): 1}


async def test_changed_result_is_reviewed_again(server, catalog, monkeypatch):
    add, _ = catalog
    answer = '{"is_estate_document": false}'
    await add(
        TextExtractor={"text": "Hi"},
        EstateAnalyzer={"is_estate_document": False, "skipped": False},
    )
    make_llm(monkeypatch, answer, answer)
    assert await review("estate") == {("estate", "PASSED"): 1}
    assert await review("estate") == {}
    async with idle_review.async_session_maker() as session:
        await session.execute(
            update(AnalysisTask)
            .where(AnalysisTask.task_name == "EstateAnalyzer")
            .values(result_data='{"is_estate_document": true, "skipped": false}')
        )
        await session.commit()
    assert await review("estate") == {("estate", "FAILED"): 1}


@pytest.mark.parametrize("name", ["PIIHarvester", "PasswordExtractor"])
async def test_llm_errors_fail_the_task(name, monkeypatch):
    llm = MagicMock(generate=AsyncMock(side_effect=RuntimeError("507")))
    llm.get_safe_output_tokens = AsyncMock(return_value=100)
    for module in ("pii_harvester", "password_extractor"):
        monkeypatch.setattr(f"src.plugins.{module}.get_llm_provider", lambda **k: llm)
    with pytest.raises(RuntimeError):
        await idle_review.PLUGINS[name]().analyze("/doc", "text/plain", {})


def test_format_scores_reads_both_sides_and_falls_back():
    scores = {"current": {"accuracy": 2}, "proposed": {"coverage": 3, "clarity": 5}}
    assert idle_review._format_scores(json.dumps(scores)) == (
        "current: accuracy 2; proposed: coverage 3, clarity 5"
    )
    assert idle_review._format_scores(None) == "-"
    # Non-object JSON and broken text fall back to the raw value.
    assert idle_review._format_scores("[1, 2]") == "[1, 2]"
    assert idle_review._format_scores("null") == "null"
    assert idle_review._format_scores("not json") == "not json"

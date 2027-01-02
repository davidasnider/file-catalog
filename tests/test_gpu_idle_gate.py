"""Tests for the parts of src/core/gpu_idle.py that test_idle_review.py patches away."""

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError

from src.core import gpu_idle
from src.core.gpu_idle import IdleGate, ServerUnavailable


@pytest.fixture
def config_urls(monkeypatch):
    monkeypatch.setattr(gpu_idle.config, "openai_base_url", "http://host:8000")
    monkeypatch.setattr(gpu_idle.config, "openai_api_key", "secret")


def test_get_json_strips_v1_and_trailing_slash(config_urls, monkeypatch):
    """The status endpoints live next to /v1, so one is removed and the URL built."""
    monkeypatch.setattr(gpu_idle.config, "openai_base_url", "http://host:8000/v1/")
    captured = []

    def fake_urlopen(request, timeout):
        captured.append(request)
        return io.BytesIO(json.dumps({"ok": 1}).encode())

    monkeypatch.setattr(gpu_idle.urllib.request, "urlopen", fake_urlopen)
    assert gpu_idle._get_json("/api/status") == {"ok": 1}
    request = captured[0]
    assert request.full_url == "http://host:8000/api/status"
    assert request.headers["Authorization"] == "Bearer secret"


def test_get_json_keeps_a_base_without_v1(config_urls, monkeypatch):
    captured = []

    def fake_urlopen(request, timeout):
        captured.append(request.full_url)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(gpu_idle.urllib.request, "urlopen", fake_urlopen)
    gpu_idle._get_json("/v1/models/status")
    assert captured == ["http://host:8000/v1/models/status"]


def test_get_json_sends_bearer_empty_without_an_api_key(monkeypatch):
    monkeypatch.setattr(gpu_idle.config, "openai_base_url", "http://host:8000")
    monkeypatch.setattr(gpu_idle.config, "openai_api_key", None)
    captured = []

    def fake_urlopen(request, timeout):
        captured.append(request.headers["Authorization"])
        return io.BytesIO(b"{}")

    monkeypatch.setattr(gpu_idle.urllib.request, "urlopen", fake_urlopen)
    gpu_idle._get_json("/api/status")
    assert captured == ["Bearer "]


@pytest.mark.parametrize(
    "error", [OSError("connection refused"), ValueError("bad json")]
)
def test_get_json_turns_failures_into_server_unavailable(
    config_urls, monkeypatch, error
):
    def fake_urlopen(request, timeout):
        if isinstance(error, ValueError):
            return io.BytesIO(b"not json")
        raise error

    monkeypatch.setattr(gpu_idle.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(ServerUnavailable) as excinfo:
        gpu_idle._get_json("/api/status")
    assert "/api/status" in str(excinfo.value)


def test_idle_total_needs_every_status_key(monkeypatch):
    """A server reply that misses a key is a protocol error, not idle."""
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: {"active_requests": 0})
    with pytest.raises(ServerUnavailable) as excinfo:
        asyncio.run(IdleGate(0)._idle_total())
    assert "waiting_requests" in str(excinfo.value)


@pytest.mark.parametrize(
    ("configured", "matches"), [("alias", True), ("Real-Model", True), ("other", False)]
)
def test_model_is_loaded_matches_id_or_alias(monkeypatch, configured, matches):
    monkeypatch.setattr(gpu_idle.config, "llm_model_path", configured)
    models = [
        {"id": "Real-Model", "model_alias": "alias", "loaded": True},
        {"id": "Other-Model", "model_alias": "oth", "loaded": False},
    ]
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: {"models": models})
    gate = IdleGate(0)
    assert asyncio.run(gate._model_is_loaded()) is matches
    if configured != "other":
        assert gate.model == "Real-Model"
    else:
        assert gate.model is None


def test_model_is_loaded_false_when_server_lists_nothing(monkeypatch):
    monkeypatch.setattr(gpu_idle.config, "llm_model_path", "alias")
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: {})
    assert asyncio.run(IdleGate(0)._model_is_loaded()) is False


def test_gpu_percent_takes_the_busiest_device(monkeypatch):
    result = SimpleNamespace(
        stdout='"Device Utilization %"=12\n"Device Utilization %"=87\n'
    )
    monkeypatch.setattr(gpu_idle.subprocess, "run", lambda *a, **k: result)
    assert gpu_idle.gpu_percent() == 87


def test_gpu_percent_returns_100_when_output_has_no_loads(monkeypatch):
    result = SimpleNamespace(stdout="nothing about GPUs here")
    monkeypatch.setattr(gpu_idle.subprocess, "run", lambda *a, **k: result)
    assert gpu_idle.gpu_percent() == 100


def test_gpu_percent_returns_100_when_ioreg_fails(monkeypatch):
    def fake_run(*args, **kwargs):
        raise FileNotFoundError("ioreg missing")

    monkeypatch.setattr(gpu_idle.subprocess, "run", fake_run)
    assert gpu_idle.gpu_percent() == 100


def idle_status(total=7):
    return {
        "active_requests": 0,
        "waiting_requests": 0,
        "models_loading": 0,
        "loaded_models": ["Real-Model"],
        "total_requests": total,
    }


@pytest.mark.parametrize("status_code", sorted(gpu_idle._UNAVAILABLE_STATUSES))
def test_guard_maps_unavailable_statuses_to_server_unavailable(
    monkeypatch, status_code
):
    """401/429/5xx are the server's problem, not this document's."""

    async def generate(prompt):
        raise APIStatusError(
            "overloaded", response=MagicMock(status_code=status_code), body=None
        )

    llm = MagicMock()
    llm.generate = generate
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: idle_status())
    gate = IdleGate(0)
    gate._expected_total = 100  # before_call sees no other client activity
    gate.guard(llm)

    async def run():
        await llm.generate("prompt")

    with pytest.raises(ServerUnavailable):
        asyncio.run(run())


def test_guard_maps_connection_errors_to_server_unavailable(monkeypatch):
    """A connection failure means the server is unreachable, not that this
    document is bad."""

    async def generate(prompt):
        raise APIConnectionError(request=MagicMock())

    llm = MagicMock()
    llm.generate = generate
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: idle_status())
    gate = IdleGate(0)
    gate._expected_total = 100
    gate.guard(llm)

    async def run():
        await llm.generate("prompt")

    with pytest.raises(ServerUnavailable):
        asyncio.run(run())


def test_guard_lets_timeouts_through(monkeypatch):
    """A timeout is this document being slow, not the server being gone.

    APITimeoutError subclasses APIConnectionError, so guard() must keep the
    timeout clause first or a slow document would stop the whole idle run.
    """

    async def generate(prompt):
        raise APITimeoutError(request=MagicMock())

    llm = MagicMock()
    llm.generate = generate
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: idle_status())
    gate = IdleGate(0)
    gate._expected_total = 100
    gate.guard(llm)

    async def run():
        await llm.generate("prompt")

    with pytest.raises(APITimeoutError):
        asyncio.run(run())


def test_guard_lets_document_status_errors_through(monkeypatch):
    """A 400 means this document is bad; the task must fail on it."""

    async def generate(prompt):
        raise APIStatusError(
            "bad request", response=MagicMock(status_code=400), body=None
        )

    llm = MagicMock()
    llm.generate = generate
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: idle_status())
    gate = IdleGate(0)
    gate._expected_total = 100
    gate.guard(llm)

    async def run():
        await llm.generate("prompt")

    with pytest.raises(APIStatusError):
        asyncio.run(run())


def test_guard_counts_a_successful_call(monkeypatch):
    """After a successful call the gate expects its own request to show up."""

    async def generate(prompt):
        return "answer"

    llm = MagicMock()
    llm.generate = generate
    monkeypatch.setattr(gpu_idle, "_get_json", lambda path: idle_status(total=7))
    gate = IdleGate(0)
    gate._expected_total = 7
    gate.guard(llm)

    async def run():
        return await llm.generate("prompt")

    assert asyncio.run(run()) == "answer"
    assert gate._expected_total == 8


def test_guard_resets_client_retries(monkeypatch):
    """The client's own retries would skip the gate, so guard turns them off."""
    llm = MagicMock()
    llm.generate = MagicMock(side_effect=lambda *a, **k: None)
    client = llm.client  # guard replaces llm.client with the reconfigured copy
    options = MagicMock()
    client.with_options.return_value = options
    gate = IdleGate(0)
    gate.guard(llm, call_timeout_seconds=42)
    client.with_options.assert_called_once_with(timeout=42, max_retries=0)
    assert llm.client is options

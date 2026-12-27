"""Keeps background LLM work out of the way of everything else that uses the GPU."""

import asyncio
import json
import logging
import re
import subprocess
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional

from openai import APIConnectionError, APIStatusError, APITimeoutError

from src.core.config import config

logger = logging.getLogger(__name__)

SAMPLE_SECONDS = 5
# Statuses that mean the server can't take work now, not that one document is bad.
_UNAVAILABLE_STATUSES = {401, 403, 404, 429, 502, 503, 504, 507}


# These stop the run. Like asyncio.CancelledError they derive from BaseException,
# because plugins catch Exception and would carry on with a partial result.
class GpuBusy(BaseException):
    """Something else is using the GPU."""


class TimeLimitReached(BaseException):
    """The run used all of its time."""


class ServerUnavailable(BaseException):
    """The model server can't be reached or can't run the model."""


def gpu_percent() -> int:
    """
    Return the GPU load since the previous reading, or 100 if it can't be read.

    The first reading after a pause can still show the load from before the pause,
    so callers must discard it.
    """
    try:
        output = subprocess.run(
            ["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as e:
        logger.error(f"Can't read the GPU load: {e}")
        return 100
    loads = re.findall(r'"Device Utilization %"=(\d+)', output)
    return max(map(int, loads), default=100)


def _get_json(path: str) -> Dict[str, Any]:
    url = config.openai_base_url.rstrip("/").removesuffix("/v1") + path
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {config.openai_api_key or ''}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)
    except (OSError, ValueError) as e:
        raise ServerUnavailable(f"{path}: {e}") from e


class IdleGate:
    """
    Lets LLM calls through only while nothing else uses the GPU.

    A call that is already running can't be paused, so other work waits for at most
    one call.
    """

    def __init__(
        self,
        quiet_seconds: float = 60,
        max_gpu_percent: float = 20,
        max_wait_seconds: float = 300,
        time_limit_seconds: float = 1800,
    ):
        self.quiet_seconds = quiet_seconds
        self.max_gpu_percent = max_gpu_percent
        self.max_wait_seconds = max_wait_seconds
        self.deadline = time.monotonic() + time_limit_seconds
        self.model: Optional[str] = None
        # The server's request count if nobody else has used it since our last call
        self._expected_total = 0

    async def _idle_total(self) -> Optional[int]:
        """Return the server's request count, or None if we shouldn't use it."""
        status = await asyncio.to_thread(_get_json, "/api/status")
        try:
            if status["active_requests"] or status["waiting_requests"]:
                return None
            if status["models_loading"]:
                return None
            # Using a model that was unloaded would load it again.
            if self.model and self.model not in status["loaded_models"]:
                return None
            return status["total_requests"]
        except KeyError as e:
            raise ServerUnavailable(f"/api/status has no {e}") from e

    async def _model_is_loaded(self) -> bool:
        """Check that our model is in memory, so that we never push another one out."""
        models = await asyncio.to_thread(_get_json, "/v1/models/status")
        for model in models.get("models", []):
            if config.llm_model_path in (model.get("id"), model.get("model_alias")):
                self.model = model["id"]
                return bool(model.get("loaded"))
        return False

    async def is_quiet(self) -> bool:
        """Watch for the whole quiet period, because clients pause between calls."""
        if not await self._model_is_loaded():
            return False
        total = await self._idle_total()
        if total is None:
            return False
        await asyncio.to_thread(gpu_percent)  # Discard the outdated first reading
        await asyncio.sleep(1)
        loads = [await asyncio.to_thread(gpu_percent)]
        end = time.monotonic() + self.quiet_seconds
        while time.monotonic() < end:
            await asyncio.sleep(min(SAMPLE_SECONDS, max(0, end - time.monotonic())))
            if await self._idle_total() != total:
                return False
            loads.append(await asyncio.to_thread(gpu_percent))
        if sum(loads) / len(loads) > self.max_gpu_percent:
            return False
        self._expected_total = total
        return True

    async def _wait_until_quiet(self) -> None:
        give_up = time.monotonic() + self.max_wait_seconds
        while not await self.is_quiet():
            if time.monotonic() >= give_up:
                raise GpuBusy
            await asyncio.sleep(SAMPLE_SECONDS)

    async def before_document(self) -> None:
        """Check for GPU work that doesn't go through the model server."""
        await asyncio.to_thread(gpu_percent)  # Discard the load from our last call
        loads = []
        for _ in range(2):
            await asyncio.sleep(1)
            loads.append(await asyncio.to_thread(gpu_percent))
        if sum(loads) / len(loads) > self.max_gpu_percent:
            await self._wait_until_quiet()

    async def before_call(self) -> None:
        if time.monotonic() >= self.deadline:
            raise TimeLimitReached
        total = await self._idle_total()
        if total is None or total > self._expected_total:
            await self._wait_until_quiet()

    def guard(self, llm: Any, call_timeout_seconds: float = 300) -> None:
        """Send every generate() call of this provider through the gate."""
        generate = llm.generate
        # The client's own retries would skip the gate.
        llm.client = llm.client.with_options(
            timeout=call_timeout_seconds, max_retries=0
        )

        async def guarded_generate(prompt: str, **kwargs) -> str:
            await self.before_call()
            try:
                response = await generate(prompt, **kwargs)
            except APITimeoutError:
                raise
            except APIConnectionError as e:
                raise ServerUnavailable(str(e)) from e
            except APIStatusError as e:
                if e.status_code in _UNAVAILABLE_STATUSES:
                    raise ServerUnavailable(str(e)) from e
                raise
            self._expected_total += 1
            return response

        llm.generate = guarded_generate

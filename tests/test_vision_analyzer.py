"""Tests for src/plugins/vision_analyzer.py."""

from unittest import mock

import pytest

from src.plugins.vision_analyzer import VisionAnalyzerPlugin


async def _analyze(reply):
    llm = mock.AsyncMock(model_name="test-model")
    llm.process_image.return_value = reply
    with mock.patch("src.plugins.vision_analyzer.get_llm_provider", return_value=llm):
        return await VisionAnalyzerPlugin().analyze("/a.png", "image/png", {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        "",
        "I can't help with that.",
        "{}",
        '{"description": " ", "adult_content_score": 0}',
        # A description without a usable score is still an unrated reply.
        '{"description": "A cat."}',
        '{"description": "A cat.", "adult_content_score": "high"}',
    ],
)
async def test_unusable_reply_raises_so_the_engine_retries(reply):
    with pytest.raises(Exception, match="Unusable vision model reply"):
        await _analyze(reply)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply, is_sfw",
    [
        ('{"description": "A cat.", "adult_content_score": 0}', True),
        ('{"description": "Explicit.", "adult_content_score": 5}', False),
        # A high score is a usable rating even without a description.
        ('{"description": "", "adult_content_score": 9}', False),
    ],
)
async def test_usable_reply_is_rated_by_score(reply, is_sfw):
    assert (await _analyze(reply))["is_sfw"] is is_sfw

"""Tests for VideoAnalyzerPlugin gating and keyframe/analysis branches.

Uses fake PyAV containers and mock LLM providers so no real video files,
network access or hardware are required.
"""

import asyncio
import os
import threading
from unittest.mock import patch

import pytest
from PIL import Image

from src.core.analyzer_names import AUDIO_TRANSCRIBER_NAME, VIDEO_ANALYZER_NAME
from src.plugins.video_analyzer import VideoAnalyzerPlugin


class FakeFrame:
    def to_image(self):
        return Image.new("RGB", (8, 8))


class FakeStream:
    type = "video"
    duration = None
    time_base = None


class FakeContainer:
    def __init__(self, streams, duration=None):
        self.streams = streams
        self.duration = duration
        self.closed = False

    def close(self):
        self.closed = True

    def seek(self, ts, stream=None):
        pass

    def decode(self, stream):
        return iter([FakeFrame()])


class MockVisionLLM:
    """Non-OpenAI vision provider (single-frame, v1.0 flow)."""

    model_name = "mock-vision"

    def __init__(self, error=None):
        self.error = error

    async def get_max_output_tokens(self):
        return 1024

    async def process_image(self, image_path, prompt, max_tokens, temperature):
        if self.error:
            raise self.error
        return "  A cat sitting on a mat.  "


@pytest.fixture
def plugin():
    return VideoAnalyzerPlugin()


# --- should_run gating ------------------------------------------------------


def test_should_run_only_for_video_mime(plugin):
    assert plugin.should_run("a.mp4", "video/mp4", {}) is True
    assert plugin.should_run("a.pdf", "application/pdf", {}) is False


# --- extract_keyframes ------------------------------------------------------


def test_extract_keyframes_no_video_stream_returns_empty():
    container = FakeContainer(streams=[])
    with patch("av.open", return_value=container):
        result = VideoAnalyzerPlugin().extract_keyframes("/fake/video.mp4")

    assert result == []
    assert container.closed is True


def test_extract_keyframes_unknown_duration_uses_single_frame():
    stream = FakeStream()  # duration is None -> single-frame fallback
    container = FakeContainer(streams=[stream], duration=None)

    with patch("av.open", return_value=container):
        paths = VideoAnalyzerPlugin().extract_keyframes("/fake/video.mp4")

    try:
        assert len(paths) == 1
        assert paths[0].endswith(".jpg")
        assert os.path.exists(paths[0])
    finally:
        for p in paths:
            if os.path.exists(p):
                os.remove(p)


def test_extract_keyframes_wraps_open_failure_and_cleans_up():
    with patch("av.open", side_effect=OSError("cannot open")):
        with pytest.raises(Exception, match="Failed to extract frames using PyAV"):
            VideoAnalyzerPlugin().extract_keyframes("/missing/video.mp4")


# --- analyze ----------------------------------------------------------------


async def test_analyze_raises_when_vision_llm_fails_to_load(plugin):
    with patch(
        "src.plugins.video_analyzer.get_llm_provider", return_value="boom: no model"
    ):
        with pytest.raises(Exception, match="Failed to load vision LLM"):
            await plugin.analyze("/fake/video.mp4", "video/mp4", {})


async def test_analyze_skips_when_no_keyframes(plugin):
    with patch(
        "src.plugins.video_analyzer.get_llm_provider", return_value=MockVisionLLM()
    ):
        with patch.object(VideoAnalyzerPlugin, "extract_keyframes", return_value=[]):
            result = await plugin.analyze("/fake/video.mp4", "video/mp4", {})

    assert result["skipped"] is True
    assert result["reason"] == "no_video_stream"
    assert result["source"] == VIDEO_ANALYZER_NAME


async def test_analyze_single_frame_flow_returns_description(plugin):
    llm = MockVisionLLM()

    with patch("src.plugins.video_analyzer.get_llm_provider", return_value=llm):

        def fake_extract(self, file_path, count=100):
            # Non-OpenAI provider must fall back to a single frame.
            assert count == 1
            fd, path = __import__("tempfile").mkstemp(suffix=".jpg")
            os.close(fd)
            return [path]

        with patch.object(VideoAnalyzerPlugin, "extract_keyframes", fake_extract):
            result = await plugin.analyze(
                "/fake/video.mp4", "video/mp4", {AUDIO_TRANSCRIBER_NAME: {"text": ""}}
            )

    assert result["visual_description"] == "A cat sitting on a mat."
    assert result["model"] == "mock-vision"
    assert result["source"] == VIDEO_ANALYZER_NAME


async def test_cancel_during_extraction_cleans_temp_files(tmp_path, plugin):
    """Cancelling analyze while extract_keyframes runs in a worker thread must
    not leak the temp JPEG files the thread writes once it completes."""
    started = threading.Event()
    release = threading.Event()
    frame = tmp_path / "f.jpg"
    frame.write_bytes(b"x")

    with patch(
        "src.plugins.video_analyzer.get_llm_provider", return_value=MockVisionLLM()
    ):

        def slow_extract(self, file_path, count=100):
            started.set()
            release.wait(5)
            return [str(frame)]

        with patch.object(VideoAnalyzerPlugin, "extract_keyframes", slow_extract):
            task = asyncio.create_task(
                plugin.analyze("/fake/video.mp4", "video/mp4", {})
            )
            # Wait until the worker thread is inside extract_keyframes.
            await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    # Let the worker thread finish so its done-callback cleanup runs.
    release.set()
    for _ in range(50):
        if not frame.exists():
            break
        await asyncio.sleep(0.05)
    assert not frame.exists()


async def test_analyze_raises_when_all_segments_fail(plugin):
    llm = MockVisionLLM(error=RuntimeError("vision exploded"))

    with patch("src.plugins.video_analyzer.get_llm_provider", return_value=llm):

        def fake_extract(self, file_path, count=100):
            fd, path = __import__("tempfile").mkstemp(suffix=".jpg")
            os.close(fd)
            return [path]

        with patch.object(VideoAnalyzerPlugin, "extract_keyframes", fake_extract):
            with pytest.raises(Exception, match="Video analysis failed"):
                await plugin.analyze("/fake/video.mp4", "video/mp4", {})

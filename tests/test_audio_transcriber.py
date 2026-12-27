"""Tests for AudioTranscriberPlugin: decoding, chunking and server transcription."""

import wave
from unittest.mock import AsyncMock, MagicMock, patch

import av
import pytest

from src.core.analyzer_names import TEXT_EXTRACTOR_NAME
from src.plugins.audio_transcriber import (
    SAMPLE_RATE,
    AudioTranscriberPlugin,
    decode_audio_chunks,
    max_tokens_for,
)

PROVIDER = "src.plugins.audio_transcriber.get_asr_provider"


def make_wav(path, seconds, rate=44100, channels=2):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00" * int(seconds * rate) * channels)
    return str(path)


def make_provider(*results, **kwargs):
    provider = MagicMock(model_name="asr-default")
    provider.transcribe = AsyncMock(side_effect=list(results) or None, **kwargs)
    return provider


def test_should_run():
    plugin = AudioTranscriberPlugin()
    assert plugin.should_run("a.mp3", "audio/mpeg", {}) is True
    assert plugin.should_run("a.mp4", "video/mp4", {}) is True
    assert plugin.should_run("a.pdf", "application/pdf", {}) is False
    assert (
        plugin.should_run("a.mp3", "audio/mpeg", {TEXT_EXTRACTOR_NAME: {"text": "x"}})
        is False
    )


def test_decode_splits_and_resamples(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    paths = decode_audio_chunks(
        make_wav(tmp_path / "a.wav", 2.5), str(out), chunk_seconds=1
    )

    durations = []
    for path in paths:
        with wave.open(path, "rb") as wav:
            assert (wav.getframerate(), wav.getnchannels()) == (SAMPLE_RATE, 1)
            durations.append(wav.getnframes() / SAMPLE_RATE)
    assert durations == pytest.approx([1, 1, 0.5], abs=0.01)


@pytest.mark.parametrize(
    "error",
    [
        av.error.InvalidDataError(1094995529, "Invalid data"),
        av.error.PermissionError(1, "Operation not permitted"),
    ],
)
def test_decode_continues_after_damaged_packet(tmp_path, error):
    """One bad packet must not discard the rest of the file."""
    path = make_wav(tmp_path / "a.wav", 2)
    out = tmp_path / "out"
    out.mkdir()
    real_open = av.open

    class DamagedPacket:
        def decode(self):
            raise error

    def open_damaged(file_path):
        container = real_open(file_path)
        packets = list(container.demux(container.streams.audio[0]))
        packets[1] = DamagedPacket()
        wrapper = MagicMock(streams=container.streams)
        wrapper.__enter__.return_value = wrapper
        wrapper.demux.return_value = packets
        return wrapper

    with patch("src.plugins.audio_transcriber.av.open", side_effect=open_damaged):
        paths = decode_audio_chunks(path, str(out))

    with wave.open(paths[0], "rb") as wav:
        assert 1.5 < wav.getnframes() / SAMPLE_RATE < 2


def test_decode_handles_format_change(tmp_path):
    """Files that switch sample rate or channels partway through decode fully."""
    stereo = make_wav(tmp_path / "a.wav", 1)
    mono = make_wav(tmp_path / "b.wav", 1, rate=22050, channels=1)
    out = tmp_path / "out"
    out.mkdir()

    with av.open(stereo) as first, av.open(mono) as second:
        wrapper = MagicMock(streams=first.streams)
        wrapper.__enter__.return_value = wrapper
        wrapper.demux.return_value = [*first.demux(audio=0), *second.demux(audio=0)]
        with patch("src.plugins.audio_transcriber.av.open", return_value=wrapper):
            paths = decode_audio_chunks("mixed.mp3", str(out))

    with wave.open(paths[0], "rb") as wav:
        assert wav.getnframes() / SAMPLE_RATE == pytest.approx(2, abs=0.02)


def test_decode_undecodable_file_returns_nothing(tmp_path):
    bad = tmp_path / "song.mid"
    bad.write_bytes(b"not audio at all")
    assert decode_audio_chunks(str(bad), str(tmp_path)) == []


def test_decode_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        decode_audio_chunks(str(tmp_path / "gone.mp3"), str(tmp_path))


def test_max_tokens_scales_with_duration(tmp_path):
    assert max_tokens_for(make_wav(tmp_path / "a.wav", 10)) == 164


async def test_analyze_limits_tokens_and_collapses_loops(tmp_path):
    path = make_wav(tmp_path / "a.wav", 10)
    provider = make_provider(("Hi there. " + "la la, " * 40 + "Bye bye.", "English"))
    with patch(PROVIDER, return_value=provider):
        result = await AudioTranscriberPlugin().analyze(path, "audio/wav", {})

    assert provider.transcribe.call_args.kwargs["max_tokens"] == 164
    assert result["text"] == "Hi there. la la, Bye bye."


async def test_analyze_joins_chunks(tmp_path):
    provider = make_provider(("hello", None), ("", None), ("world", "English"))
    with (
        patch(PROVIDER, return_value=provider),
        patch("src.plugins.audio_transcriber.decode_audio_chunks", return_value="abc"),
        patch("src.plugins.audio_transcriber.max_tokens_for", return_value=100),
    ):
        result = await AudioTranscriberPlugin().analyze("a.mp3", "audio/mpeg", {})

    assert result == {
        "text": "hello world",
        "extracted": True,
        "language": "English",
        "model": "asr-default",
        "source": "AudioTranscriber",
    }


async def test_analyze_without_audio_is_empty_success(tmp_path):
    bad = tmp_path / "song.mid"
    bad.write_bytes(b"not audio at all")
    provider = make_provider()
    with patch(PROVIDER, return_value=provider):
        result = await AudioTranscriberPlugin().analyze(str(bad), "audio/midi", {})

    assert (result["text"], result["extracted"]) == ("", False)
    provider.transcribe.assert_not_called()


async def test_analyze_raises_on_server_error(tmp_path):
    path = make_wav(tmp_path / "a.wav", 0.2)
    provider = make_provider(RuntimeError("401"))
    with patch(PROVIDER, return_value=provider):
        with pytest.raises(Exception, match="Audio transcription failed: 401"):
            await AudioTranscriberPlugin().analyze(path, "audio/wav", {})


async def test_analyze_raises_without_provider():
    with patch(PROVIDER, return_value="PROVIDER_INIT_FAILED"):
        with pytest.raises(Exception, match="Failed to load speech provider"):
            await AudioTranscriberPlugin().analyze("a.mp3", "audio/mpeg", {})

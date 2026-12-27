import asyncio
import logging
import os
import re
import tempfile
import wave
from typing import Any, Dict

import av

from src.core.analyzer_names import AUDIO_TRANSCRIBER_NAME, TEXT_EXTRACTOR_NAME
from src.core.plugin_registry import AnalyzerBase, register_analyzer
from src.llm.factory import get_asr_provider

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16000
# Ten minutes of 16 kHz mono WAV is about 19 MB, well below the server's upload limit.
CHUNK_SECONDS = 600
# Speech models can loop on music or noise until they hit their token limit, which also
# blocks the server. Fast speech needs well under 10 tokens per second.
MAX_TOKENS_PER_SECOND = 10
MIN_MAX_TOKENS = 64
# A phrase repeated at least 10 times in a row is a decoding loop, not speech.
LOOPED_PHRASE = re.compile(r"(\S.{0,99}?)(?:\s*\1){9,}", re.DOTALL)


def decode_audio_chunks(
    file_path: str, out_dir: str, chunk_seconds: int = CHUNK_SECONDS
) -> list[str]:
    """
    Decode a media file's audio track into 16 kHz mono WAV files.

    Returns the chunk paths in order, or an empty list if there is no decodable audio.
    """
    chunk_bytes = chunk_seconds * SAMPLE_RATE * 2
    paths: list[str] = []
    buffer = bytearray()

    def write_chunk(data: bytes) -> None:
        path = os.path.join(out_dir, f"chunk_{len(paths):04d}.wav")
        with wave.open(path, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE)
            wav.writeframes(data)
        paths.append(path)

    def add_frames(frames: list) -> None:
        for frame in frames:
            buffer.extend(frame.to_ndarray().tobytes())
        while len(buffer) >= chunk_bytes:
            write_chunk(bytes(buffer[:chunk_bytes]))
            del buffer[:chunk_bytes]

    try:
        with av.open(file_path) as container:
            if not container.streams.audio:
                return []
            resampler = None
            source_format = None
            skipped = 0
            for packet in container.demux(container.streams.audio[0]):
                try:
                    frames = packet.decode()
                except av.FFmpegError:
                    # Skip damaged packets; the audio after them is usually fine.
                    # Copy-protected audio fails here with a PermissionError.
                    skipped += 1
                    continue
                for frame in frames:
                    frame_format = (
                        frame.format.name,
                        frame.layout.name,
                        frame.sample_rate,
                    )
                    if frame_format != source_format:
                        # A resampler only accepts one input format, and some files
                        # switch between formats partway through.
                        if resampler:
                            add_frames(resampler.resample(None))
                        resampler = av.AudioResampler(
                            format="s16", layout="mono", rate=SAMPLE_RATE
                        )
                        source_format = frame_format
                    add_frames(resampler.resample(frame))
            if skipped:
                logger.warning(f"Skipped {skipped} damaged packets in {file_path}")
            if resampler:
                add_frames(resampler.resample(None))
    except (FileNotFoundError, PermissionError):
        raise
    except av.FFmpegError as e:
        # Keep whatever decoded before the damage; formats without audio (MIDI) yield nothing.
        logger.warning(f"Could not fully decode audio from {file_path}: {e}")

    if buffer:
        write_chunk(bytes(buffer))
    return paths


def max_tokens_for(wav_path: str) -> int:
    """Limit the transcript length to what fits in the audio's duration."""
    with wave.open(wav_path, "rb") as wav:
        seconds = wav.getnframes() / wav.getframerate()
    return MIN_MAX_TOKENS + int(seconds * MAX_TOKENS_PER_SECOND)


# The version is unchanged from the Whisper implementation so that stored transcripts
# are kept instead of being regenerated.
@register_analyzer(name=AUDIO_TRANSCRIBER_NAME, depends_on=[], version="1.1")
class AudioTranscriberPlugin(AnalyzerBase):
    """
    Transcribes audio and video files with the speech model on the inference server.
    """

    def should_run(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> bool:
        # Avoid running if we somehow already have text (though we shouldn't unless cached)
        if "text" in context.get(TEXT_EXTRACTOR_NAME, {}):
            return False

        return mime_type.startswith(("audio/", "video/"))

    async def analyze(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> Dict[str, Any]:
        logger.info(f"Transcribing audio/video for {file_path}")

        provider = get_asr_provider()
        if isinstance(provider, str):
            raise Exception(f"Failed to load speech provider: {provider}")

        texts: list[str] = []
        language = None
        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                chunks = await asyncio.to_thread(
                    decode_audio_chunks, file_path, tmp_dir
                )
                for chunk in chunks:
                    text, chunk_language = await provider.transcribe(
                        chunk, max_tokens=max_tokens_for(chunk)
                    )
                    text = LOOPED_PHRASE.sub(r"\1", text)
                    if text:
                        texts.append(text)
                    language = language or chunk_language
        except Exception as e:
            logger.error(f"Failed to transcribe {file_path}: {e}")
            raise Exception(f"Audio transcription failed: {str(e)}") from e

        transcript = " ".join(texts)
        return {
            "text": transcript,
            "extracted": bool(transcript),
            "language": language or "unknown",
            "model": getattr(provider, "model_name", "Unknown Model"),
            "source": AUDIO_TRANSCRIBER_NAME,
        }

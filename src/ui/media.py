"""Copies of old videos and recordings in a format that browsers can play."""

import os
import tempfile
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import av
import streamlit as st

# What current browsers play without help: container, video codec, audio codec.
# None means that the file has no such stream.
PLAYABLE_VIDEO_CODECS = {"h264"}
PLAYABLE_AUDIO_CODECS = {
    "mp4": {"aac", "mp3float", "mp3", None},
    "mp3": {"mp3float", "mp3"},
    "wav": {"pcm_s16le", "pcm_u8"},
}
MP4_CLOCK = Fraction(1, 90000)


def load_playable(path: str) -> str | bytes | None:
    """
    Return the path if browsers can play the file, or an MP4 copy of it as bytes.

    Returns None if the file is damaged, copy-protected, or not a video or recording.
    """
    # Damaged files raise many kinds of errors, and none of them should break the page.
    try:
        info = os.stat(path)
        return _load_version(path, info.st_mtime_ns, info.st_size)
    except Exception:  # noqa: BLE001
        return None


@st.cache_data(ttl=3600, max_entries=5, show_spinner="Preparing the file to play...")
def _load_version(path: str, mtime_ns: int, size: int) -> str | bytes:
    """
    Load one version of a file. The time and size make a changed file load again.

    Raises an error if the file can't be played, because errors are not cached. The
    file may only be out of reach for a moment.
    """
    with av.open(path) as source:
        return path if _is_playable(source) else _to_mp4(source)


def _video_stream(source: av.container.InputContainer):
    """Return the video, leaving out the cover picture that a recording can have."""
    cover = av.stream.Disposition.attached_pic
    return next((s for s in source.streams.video if not s.disposition & cover), None)


def _is_playable(source: av.container.InputContainer) -> bool:
    names = source.format.name.split(",")
    container = next((name for name in PLAYABLE_AUDIO_CODECS if name in names), None)
    if not container:
        return False
    video = _video_stream(source)
    audio = source.streams.audio[0].cctx.name if source.streams.audio else None
    return audio in PLAYABLE_AUDIO_CODECS[container] and (
        video is None
        or (
            video.cctx.name in PLAYABLE_VIDEO_CODECS
            and video.cctx.pix_fmt in ("yuv420p", "yuvj420p")
        )
    )


def _to_mp4(source: av.container.InputContainer) -> bytes:
    video = _video_stream(source)
    audio = source.streams.audio[0] if source.streams.audio else None
    if video is None and audio is None:
        raise ValueError("The file has no video or sound")

    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "copy.mp4"
        # faststart puts the index first, so the player can start right away
        with av.open(str(copy), "w", options={"movflags": "faststart"}) as target:
            _convert(source, video, audio, target)
        return copy.read_bytes()


def _convert(source, video, audio, target) -> None:
    """Write the streams to target. Raises ValueError if they are empty."""
    if video is not None:
        video.cctx.thread_type = "AUTO"
        video_out = target.add_stream(
            "libx264", options={"preset": "veryfast", "crf": "23"}
        )
        # The encoder needs even sizes
        width = max(2, video.cctx.width // 2 * 2)
        height = max(2, video.cctx.height // 2 * 2)
        video_out.cctx.width, video_out.cctx.height = width, height
        video_out.cctx.pix_fmt = "yuv420p"
        video_out.cctx.time_base = MP4_CLOCK
    if audio is not None:
        audio_out = target.add_stream("aac", rate=44100, layout="stereo")
        resampler = av.AudioResampler("fltp", "stereo", 44100)

    last_pts = -1
    samples = 0
    for frame in _frames(source, [s for s in (video, audio) if s is not None]):
        if isinstance(frame, av.VideoFrame):
            if frame.time is None:
                continue
            pts = int(frame.time / MP4_CLOCK)
            # Old files can repeat a time or go back, which MP4 doesn't allow
            if pts <= last_pts:
                continue
            last_pts = pts
            picture = frame.reformat(width, height, "yuv420p")
            picture.pts, picture.time_base = pts, MP4_CLOCK
            picture.pict_type = av.video.frame.PictureType.NONE
            target.mux(video_out.encode(picture))
        else:
            for part in resampler.resample(frame):
                # Keep the sound in step when it starts late or has a gap
                if part.time is not None:
                    samples = max(samples, int(part.time * 44100))
                part.pts, part.time_base = samples, Fraction(1, 44100)
                samples += part.samples
                target.mux(audio_out.encode(part))
    if last_pts < 0 and not samples:
        raise ValueError("The file has no picture or sound")
    if video is not None:
        target.mux(video_out.encode(None))
    if audio is not None:
        # The resampler holds back the last few samples
        for part in resampler.resample(None):
            part.pts, part.time_base = samples, Fraction(1, 44100)
            samples += part.samples
            target.mux(audio_out.encode(part))
        target.mux(audio_out.encode(None))


def _frames(source, streams) -> Iterator[av.VideoFrame | av.AudioFrame]:
    """
    Decode every frame, skipping damaged ones.

    Raises ValueError if most of the file can't be read. Copy-protected recordings are
    like that, and the few parts that do decode are only noise.
    """
    good = bad = 0
    for packet in source.demux(streams):
        try:
            frames = packet.decode()
        except av.error.InvalidDataError:
            bad += 1
            continue
        good += bool(frames)
        yield from frames
    if bad > good:
        raise ValueError("Most of the file can't be read")

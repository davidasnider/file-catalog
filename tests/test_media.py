import io
import os
import wave

import av
import pytest

from src.ui.media import load_playable


def _write_video(path, codec, frames=10):
    with av.open(str(path), "w") as target:
        stream = target.add_stream(codec, rate=25)
        stream.cctx.width, stream.cctx.height, stream.cctx.pix_fmt = 64, 48, "yuv420p"
        for index in range(frames):
            frame = av.VideoFrame(64, 48, "yuv420p")
            frame.pts = index
            target.mux(stream.encode(frame))
        target.mux(stream.encode(None))


@pytest.mark.parametrize(
    ("name", "codec"),
    [("old.flv", "flv"), ("old.wmv", "wmv2"), ("old.mpg", "mpeg1video")],
)
def test_old_videos_are_converted(tmp_path, name, codec):
    path = tmp_path / name
    _write_video(path, codec)
    with av.open(io.BytesIO(load_playable(str(path)))) as copy:
        assert copy.streams.video[0].codec_context.name == "h264"
        assert len(list(copy.decode(video=0))) >= 9


def test_files_browsers_can_play_are_not_converted(tmp_path):
    video = tmp_path / "new.mp4"
    _write_video(video, "libx264")
    recording = tmp_path / "new.wav"
    with wave.open(str(recording), "wb") as target:
        target.setparams((1, 2, 8000, 0, "NONE", ""))
        target.writeframes(b"\0\0" * 800)
    assert load_playable(str(video)) == str(video)
    assert load_playable(str(recording)) == str(recording)


def test_old_recording_is_converted_and_damaged_file_is_not(tmp_path):
    path = tmp_path / "old.wma"
    with av.open(str(path), "w", format="asf") as target:
        stream = target.add_stream("wmav2", rate=44100, layout="stereo")
        stream.cctx.bit_rate = 128_000
        for index in range(20):
            frame = av.AudioFrame("fltp", "stereo", 2048)
            for plane in frame.planes:
                plane.update(bytes(plane.buffer_size))
            frame.sample_rate, frame.pts = 44100, index * 2048
            target.mux(stream.encode(frame))
        target.mux(stream.encode(None))
    with av.open(io.BytesIO(load_playable(str(path)))) as copy:
        assert copy.streams.audio[0].codec_context.name == "aac"

    damaged = tmp_path / "damaged.wma"
    damaged.write_bytes(b"not a recording")
    assert load_playable(str(damaged)) is None


def test_the_end_of_a_recording_is_kept(tmp_path):
    """Changing the sample rate holds back a few samples until the end."""
    path = tmp_path / "old.au"
    with av.open(str(path), "w") as target:
        stream = target.add_stream("pcm_mulaw", rate=8000, layout="mono")
        frame = av.AudioFrame("s16", "mono", 8000)
        frame.sample_rate, frame.pts = 8000, 0
        frame.planes[0].update(bytes(frame.planes[0].buffer_size))
        target.mux(stream.encode(frame))
        target.mux(stream.encode(None))
    with av.open(io.BytesIO(load_playable(str(path)))) as copy:
        audio = copy.streams.audio[0]
        assert audio.duration * audio.time_base >= 1


def test_a_file_that_changes_is_read_again(tmp_path):
    path = tmp_path / "video.flv"
    _write_video(path, "flv")
    first = load_playable(str(path))
    _write_video(path, "flv", frames=30)
    os.utime(path, (1, 1))
    assert len(load_playable(str(path))) != len(first)


def test_a_failed_read_is_not_remembered(tmp_path, monkeypatch):
    path = tmp_path / "video.flv"
    _write_video(path, "flv")
    with monkeypatch.context() as patch:
        patch.setattr(av, "open", lambda *_args: (_ for _ in ()).throw(OSError()))
        assert load_playable(str(path)) is None
    assert load_playable(str(path))

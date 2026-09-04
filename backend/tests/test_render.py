"""Tests for worker/render.py and the vertical pipeline routing:

- normalized-region -> pixel math (clamping, even dims, slot math)
- ffmpeg command/filtergraph construction per layout (single encode,
  1080x1920, faststart, argv list, caption burn)
- extract_clip routing: render_spec present -> vertical path (frame-accurate
  download + local filtergraph encode), render_spec null -> unchanged
  copy-first path
- process_job routing and JOB_SUMMARY fields (layout/captions/transcribed)

ffmpeg/yt-dlp/whisper are all mocked; nothing here touches the network.
"""

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.models import ClipJob, ClipStatus, Platform, Video
from app.rendering import (
    OUTPUT_HEIGHT,
    OUTPUT_WIDTH,
    CaptionSpec,
    Layout,
    Region,
    RenderSpec,
)
from worker import clipper, render
from worker import main as worker_main
from worker.clipper import ClipExtractionError, ExtractionResult, extract_clip

SOURCE_URL = "https://www.youtube.com/watch?v=abc123"
START, END = 12.5, 47.25
REQUESTED = END - START
UNPADDED_SECTION = f"*{START:.3f}-{END:.3f}"

SRC_W, SRC_H = 1920, 1080

FULL_FRAME = Region(x=0.0, y=0.0, w=1.0, h=1.0)
CAMERA_REGION = Region(x=0.7, y=0.65, w=0.28, h=0.33)


def spec_for(layout: Layout, captions_enabled: bool = False) -> RenderSpec:
    regions = {"screen": FULL_FRAME}
    if layout in (Layout.split, Layout.pip):
        regions["camera"] = CAMERA_REGION
    return RenderSpec(
        layout=layout,
        regions=regions,
        captions=CaptionSpec(enabled=captions_enabled),
    )


# ---------------------------------------------------------------------------
# Region -> pixel math
# ---------------------------------------------------------------------------


def test_full_frame_region_maps_to_source_dimensions():
    assert render.region_to_pixels(FULL_FRAME, 1920, 1080) == (0, 0, 1920, 1080)


def test_region_pixels_are_scaled_and_even():
    region = Region(x=0.25, y=0.1, w=0.5, h=0.5)
    x, y, w, h = render.region_to_pixels(region, 1920, 1080)
    assert (x, y) == (480, 108)
    assert (w, h) == (960, 540)
    assert w % 2 == 0 and h % 2 == 0


def test_region_odd_source_dimensions_are_clamped_even():
    x, y, w, h = render.region_to_pixels(FULL_FRAME, 1919, 1079)
    assert w % 2 == 0 and h % 2 == 0
    assert x + w <= 1919
    assert y + h <= 1079


def test_region_rounding_never_overflows_source():
    region = Region(x=0.333, y=0.333, w=0.667, h=0.667)
    for src_w, src_h in [(1920, 1080), (1279, 719), (854, 480), (101, 57)]:
        x, y, w, h = render.region_to_pixels(region, src_w, src_h)
        assert x >= 0 and y >= 0
        assert x + w <= src_w
        assert y + h <= src_h
        assert w % 2 == 0 and h % 2 == 0


def test_tiny_region_is_floored_to_two_pixels():
    region = Region(x=0.99, y=0.99, w=0.001, h=0.001)
    x, y, w, h = render.region_to_pixels(region, 100, 100)
    assert (w, h) == (2, 2)
    assert x + w <= 100
    assert y + h <= 100


def test_split_slot_heights_are_even_and_fill_canvas():
    camera_h, screen_h = render.split_slot_heights()
    assert camera_h + screen_h == OUTPUT_HEIGHT
    assert camera_h % 2 == 0 and screen_h % 2 == 0
    assert abs(camera_h - OUTPUT_HEIGHT * render.SPLIT_CAMERA_RATIO) < 2


# ---------------------------------------------------------------------------
# Command / filtergraph construction
# ---------------------------------------------------------------------------

SOURCE = Path("/tmp/job/source.mp4")
OUTPUT = Path("/tmp/job/clip.mp4")


def command_for(layout: Layout, ass_path: Path | None = None) -> list[str]:
    return render.build_render_command(
        SOURCE, OUTPUT, spec_for(layout), SRC_W, SRC_H, ass_path
    )


def graph_of(cmd: list[str]) -> str:
    return cmd[cmd.index("-filter_complex") + 1]


@pytest.mark.parametrize("layout", list(Layout))
def test_command_is_argv_list_with_single_encode_and_faststart(layout):
    cmd = command_for(layout)
    assert isinstance(cmd, list)  # argv, never a shell string
    assert all(isinstance(arg, str) for arg in cmd)
    assert cmd[0] == "ffmpeg"
    assert cmd[cmd.index("-i") + 1] == str(SOURCE)
    assert cmd[-1] == str(OUTPUT)
    # One encode pass: exactly one video codec flag, libx264, yuv420p.
    assert cmd.count("-c:v") == 1
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert cmd[cmd.index("-movflags") + 1] == "+faststart"
    # Source audio is mapped optionally (audio-less sources still render).
    assert "0:a?" in cmd
    assert cmd[cmd.index("-c:a") + 1] == "aac"


@pytest.mark.parametrize("layout", list(Layout))
def test_every_layout_targets_1080x1920(layout):
    graph = graph_of(command_for(layout))
    if layout == Layout.split:
        camera_h, screen_h = render.split_slot_heights()
        assert f"scale={OUTPUT_WIDTH}:{camera_h}:force_original_aspect_ratio=increase" in graph
        assert f"scale={OUTPUT_WIDTH}:{screen_h}:force_original_aspect_ratio=increase" in graph
    else:
        assert f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}" in graph


def test_crop_layout_crops_region_then_covers_canvas():
    graph = graph_of(command_for(Layout.crop))
    assert graph.startswith("[0:v]")
    assert f"crop={SRC_W}:{SRC_H}:0:0" in graph  # full-frame screen region
    assert f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:force_original_aspect_ratio=increase" in graph
    assert f"crop={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}" in graph  # center-crop to cover
    assert graph.endswith("[vout]")


def test_fill_layout_blurred_background_with_contained_foreground():
    graph = graph_of(command_for(Layout.fill))
    assert "split=2" in graph  # one decode, two consumers
    assert "boxblur" in graph
    # Background covers; foreground fits inside with even dims.
    assert "force_original_aspect_ratio=increase" in graph
    assert "force_original_aspect_ratio=decrease:force_divisible_by=2" in graph
    assert "overlay=(W-w)/2:(H-h)/2" in graph  # centered vertically


def test_split_layout_stacks_camera_over_screen():
    graph = graph_of(command_for(Layout.split))
    camera_h, screen_h = render.split_slot_heights()
    cam_px = render.region_to_pixels(CAMERA_REGION, SRC_W, SRC_H)
    assert "vstack=inputs=2" in graph
    # Camera region cropped from the source, then covered into its slot.
    assert f"crop={cam_px[2]}:{cam_px[3]}:{cam_px[0]}:{cam_px[1]}" in graph
    assert f"crop={OUTPUT_WIDTH}:{camera_h}" in graph
    assert f"crop={OUTPUT_WIDTH}:{screen_h}" in graph
    # Camera pad stacked FIRST (on top).
    assert "[camv][scrv]vstack" in graph


def test_pip_layout_overlays_camera_at_top_left_with_margin():
    graph = graph_of(command_for(Layout.pip))
    assert f"scale={render.PIP_WIDTH}:-2" in graph  # small camera, even height
    assert f"overlay={render.PIP_MARGIN}:{render.PIP_MARGIN}" in graph  # top-left default
    # Screen covers the whole canvas behind the pip.
    assert f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:force_original_aspect_ratio=increase" in graph


def test_ass_path_appends_caption_burn_to_same_graph(tmp_path):
    ass = tmp_path / "captions.ass"
    cmd = command_for(Layout.fill, ass_path=ass)
    graph = graph_of(cmd)
    assert "ass=filename=" in graph
    assert str(ass) in graph
    assert cmd[cmd.index("-map") + 1] == "[vcap]"  # burned pad is the mapped one
    assert cmd.count("-c:v") == 1  # still a single encode pass


def test_no_ass_path_means_no_subtitle_filter():
    cmd = command_for(Layout.fill)
    assert "ass=" not in graph_of(cmd)
    assert cmd[cmd.index("-map") + 1] == "[vout]"


# ---------------------------------------------------------------------------
# extract_clip routing (mocked subprocess runner)
# ---------------------------------------------------------------------------


def probe_json(duration, video=("h264",), audio=("aac",), width=SRC_W, height=SRC_H):
    streams = [
        {"codec_type": "video", "codec_name": c, "width": width, "height": height}
        for c in video
    ]
    streams += [{"codec_type": "audio", "codec_name": c} for c in audio]
    return json.dumps({"streams": streams, "format": {"duration": f"{duration:.3f}"}})


class FakeRunner:
    """Stands in for clipper._run_process, dispatching on argv[0]."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.probe_payloads: list[str] = []
        self.ffmpeg_returncode = 0

    def __call__(self, cmd, timeout, **kwargs):
        self.calls.append(list(cmd))
        prog = cmd[0]
        if prog == "yt-dlp":
            template = cmd[cmd.index("-o") + 1]
            Path(template.replace("%(ext)s", "mp4")).write_bytes(b"\x00" * 1024)
            return 0, "", ""
        if prog == "ffprobe":
            return 0, self.probe_payloads.pop(0), ""
        if prog == "ffmpeg":
            if self.ffmpeg_returncode == 0:
                Path(cmd[-1]).write_bytes(b"\x00" * 2048)
            return self.ffmpeg_returncode, "", "boom"
        raise AssertionError(f"unexpected program: {prog}")

    def calls_for(self, prog):
        return [c for c in self.calls if c[0] == prog]


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):
    monkeypatch.setattr(
        clipper.shutil,
        "disk_usage",
        lambda p: SimpleNamespace(total=0, used=0, free=100 * 1024**3),
    )


@pytest.fixture()
def runner(monkeypatch):
    fake = FakeRunner()
    monkeypatch.setattr(clipper, "_run_process", fake)
    return fake


@pytest.fixture()
def no_captions(monkeypatch):
    """Keep faster-whisper completely out of the loop unless a test opts in."""

    def unexpected(*args, **kwargs):
        raise AssertionError("caption generation must not run")

    monkeypatch.setattr(clipper.captions, "generate_captions", unexpected)


def vertical_probes(runner):
    runner.probe_payloads = [
        probe_json(REQUESTED),  # downloaded source section
        probe_json(REQUESTED),  # rendered output
    ]


def test_render_spec_takes_vertical_path_never_stream_copy(runner, no_captions, tmp_path):
    vertical_probes(runner)
    result = extract_clip(
        SOURCE_URL, START, END, tmp_path, render_spec=spec_for(Layout.crop)
    )

    # Exactly one download, frame-accurate (real frames), unpadded section.
    ytdlp_calls = runner.calls_for("yt-dlp")
    assert len(ytdlp_calls) == 1
    dl = ytdlp_calls[0]
    assert "--force-keyframes-at-cuts" in dl
    assert dl[dl.index("--download-sections") + 1] == UNPADDED_SECTION
    assert dl[dl.index("-f") + 1] == clipper.REENCODE_FORMAT  # never the copy format

    # One local ffmpeg encode with the vertical filtergraph.
    ffmpeg_calls = runner.calls_for("ffmpeg")
    assert len(ffmpeg_calls) == 1
    encode = ffmpeg_calls[0]
    assert "-filter_complex" in encode
    assert "-c" not in encode or encode[encode.index("-c") + 1] != "copy"
    assert encode[encode.index("-c:v") + 1] == "libx264"

    assert result.mode == "vertical"
    assert result.output == tmp_path / "clip.mp4"
    assert result.output_bytes == result.output.stat().st_size
    assert result.transcribed is False
    assert result.transcribe_seconds is None


def test_null_render_spec_keeps_copy_first_path_unchanged(runner, no_captions, tmp_path):
    runner.probe_payloads = [
        probe_json(REQUESTED + clipper.SECTION_END_PAD),
        probe_json(REQUESTED),
    ]
    result = extract_clip(SOURCE_URL, START, END, tmp_path, render_spec=None)

    dl = runner.calls_for("yt-dlp")[0]
    assert "--force-keyframes-at-cuts" not in dl  # stream copy download
    assert dl[dl.index("-f") + 1] == clipper.COPY_FORMAT
    remux = runner.calls_for("ffmpeg")[0]
    assert remux[remux.index("-c") + 1] == "copy"  # remux only, no encode
    assert "-filter_complex" not in remux
    assert result.mode == "copy"


def test_vertical_with_captions_burns_ass_into_encode(runner, monkeypatch, tmp_path):
    vertical_probes(runner)

    def fake_generate(clip_path, preset, output_dir):
        ass = output_dir / "captions.ass"
        ass.write_text("[Script Info]\n")
        return ass

    monkeypatch.setattr(clipper.captions, "generate_captions", fake_generate)
    result = extract_clip(
        SOURCE_URL, START, END, tmp_path,
        render_spec=spec_for(Layout.fill, captions_enabled=True),
    )

    encode = runner.calls_for("ffmpeg")[0]
    graph = encode[encode.index("-filter_complex") + 1]
    assert "ass=filename=" in graph
    assert result.transcribed is True
    assert result.transcribe_seconds is not None


def test_vertical_no_speech_renders_without_captions(runner, monkeypatch, tmp_path):
    vertical_probes(runner)
    monkeypatch.setattr(
        clipper.captions, "generate_captions", lambda *a, **kw: None
    )
    result = extract_clip(
        SOURCE_URL, START, END, tmp_path,
        render_spec=spec_for(Layout.crop, captions_enabled=True),
    )

    encode = runner.calls_for("ffmpeg")[0]
    assert "ass=" not in encode[encode.index("-filter_complex") + 1]
    assert result.mode == "vertical"  # no-speech is not an error
    assert result.transcribed is False
    assert result.transcribe_seconds is not None  # transcription DID run


def test_caption_failure_is_retryable_extraction_error(runner, monkeypatch, tmp_path):
    runner.probe_payloads = [probe_json(REQUESTED)]

    def boom(*args, **kwargs):
        raise RuntimeError("model download failed")

    monkeypatch.setattr(clipper.captions, "generate_captions", boom)
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(
            SOURCE_URL, START, END, tmp_path,
            render_spec=spec_for(Layout.crop, captions_enabled=True),
        )
    assert exc_info.value.retryable is True
    assert runner.calls_for("ffmpeg") == []  # failed before the encode


def test_vertical_render_failure_is_retryable(runner, no_captions, tmp_path):
    runner.probe_payloads = [probe_json(REQUESTED)]
    runner.ffmpeg_returncode = 1
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(
            SOURCE_URL, START, END, tmp_path, render_spec=spec_for(Layout.crop)
        )
    assert exc_info.value.retryable is True
    assert "boom" in exc_info.value.stderr_tail


def test_vertical_requires_probed_dimensions(runner, no_captions, tmp_path):
    payload = json.loads(probe_json(REQUESTED))
    for stream in payload["streams"]:
        stream.pop("width", None)
        stream.pop("height", None)
    runner.probe_payloads = [json.dumps(payload)]
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(
            SOURCE_URL, START, END, tmp_path, render_spec=spec_for(Layout.crop)
        )
    assert exc_info.value.retryable is True


def test_vertical_output_is_validated(runner, no_captions, tmp_path):
    runner.probe_payloads = [
        probe_json(REQUESTED),
        probe_json(REQUESTED / 2),  # rendered output too short -> reject
    ]
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(
            SOURCE_URL, START, END, tmp_path, render_spec=spec_for(Layout.crop)
        )
    assert exc_info.value.retryable is True


# ---------------------------------------------------------------------------
# process_job routing + JOB_SUMMARY fields
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_thumbnail(monkeypatch):
    """Keep the poster-frame ffmpeg out of these routing tests (thumbnails
    are covered in test_worker_reliability)."""
    monkeypatch.setattr(worker_main, "generate_thumbnail", lambda *a, **k: None)


@pytest.fixture()
def worker_db(monkeypatch, session_factory):
    monkeypatch.setattr(worker_main, "SessionLocal", session_factory)
    return session_factory


@pytest.fixture()
def worker_s3(monkeypatch):
    uploads: list[tuple] = []

    class _S3:
        def upload_file(self, Filename, Bucket, Key, ExtraArgs=None):
            uploads.append((Filename, Bucket, Key, ExtraArgs))

    monkeypatch.setattr(worker_main, "s3_client", lambda: _S3())
    return uploads


def make_job(session_factory, render_spec: dict | None) -> str:
    with session_factory() as db:
        video = Video(
            platform=Platform.youtube,
            source_url=SOURCE_URL,
            source_id="abc123",
        )
        job = ClipJob(
            video=video,
            start_seconds=START,
            end_seconds=END,
            render_spec=render_spec,
        )
        db.add_all([video, job])
        db.commit()
        return job.id


def patch_extract(monkeypatch, mode="vertical", transcribed=True):
    calls: list[dict] = []

    def fake_extract(source_url, start, end, output_dir, render_spec=None, **kwargs):
        calls.append({"render_spec": render_spec})
        output = Path(output_dir) / "clip.mp4"
        output.write_bytes(b"\x00")
        return ExtractionResult(
            output=output,
            mode=mode,
            download_seconds=0.5,
            process_seconds=0.1,
            output_bytes=1,
            transcribed=transcribed,
            transcribe_seconds=2.5 if mode == "vertical" else None,
        )

    monkeypatch.setattr(worker_main, "extract_clip", fake_extract)
    return calls


def summaries_from(caplog) -> list[dict]:
    prefix = worker_main.JOB_SUMMARY_PREFIX
    return [
        json.loads(r.getMessage()[len(prefix):])
        for r in caplog.records
        if r.getMessage().startswith(prefix)
    ]


def test_process_job_passes_render_spec_to_extraction(
    monkeypatch, worker_db, worker_s3, caplog
):
    spec_dict = spec_for(Layout.split, captions_enabled=True).model_dump(mode="json")
    job_id = make_job(worker_db, render_spec=spec_dict)
    calls = patch_extract(monkeypatch)

    with caplog.at_level(logging.INFO, logger="worker"):
        outcome = worker_main.process_job(job_id)

    assert outcome is worker_main.MessageOutcome.DELETE
    assert len(calls) == 1
    passed = calls[0]["render_spec"]
    assert isinstance(passed, RenderSpec)
    assert passed.layout == Layout.split
    assert passed.captions.enabled is True

    payload = summaries_from(caplog)[0]
    assert payload["path"] == "vertical"
    assert payload["layout"] == "split"
    assert payload["captions"] is True
    assert payload["transcribed"] is True
    assert payload["transcribe_seconds"] == 2.5
    assert payload["outcome"] == "completed"
    assert len(worker_s3) == 1


def test_process_job_null_render_spec_uses_passthrough(
    monkeypatch, worker_db, worker_s3, caplog
):
    job_id = make_job(worker_db, render_spec=None)
    calls = patch_extract(monkeypatch, mode="copy", transcribed=False)

    with caplog.at_level(logging.INFO, logger="worker"):
        worker_main.process_job(job_id)

    assert calls[0]["render_spec"] is None
    payload = summaries_from(caplog)[0]
    assert payload["path"] == "copy"
    assert payload["layout"] is None
    assert payload["captions"] is False
    assert get_status(worker_db, job_id) == ClipStatus.completed


def get_status(session_factory, job_id):
    with session_factory() as db:
        return db.get(ClipJob, job_id).status

"""Tests for worker/clipper.py: error classification, copy/re-encode command
construction, ffprobe validation gate, size guardrails, process-group kill
and environment-driven runtime args (PO tokens / operator overrides, P0-6)."""

import json
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from worker import clipper
from worker.clipper import ClipExtractionError, classify_extraction_error, extract_clip

SOURCE_URL = "https://www.youtube.com/watch?v=abc123"

START, END = 12.5, 47.25
REQUESTED = END - START  # 34.75
PADDED_SECTION = f"*{START:.3f}-{END + clipper.SECTION_END_PAD:.3f}"  # *12.500-57.250
UNPADDED_SECTION = f"*{START:.3f}-{END:.3f}"


# ---------------------------------------------------------------------------
# Fakes and fixtures
# ---------------------------------------------------------------------------


def probe_json(duration, video=("h264",), audio=("aac",)) -> str:
    streams = [{"codec_type": "video", "codec_name": c} for c in video]
    streams += [{"codec_type": "audio", "codec_name": c} for c in audio]
    return json.dumps({"streams": streams, "format": {"duration": f"{duration:.3f}"}})


class FakeRunner:
    """Stands in for clipper._run_process, dispatching on argv[0].

    yt-dlp invocations consume ``ytdlp_results`` in order ("ok" writes the -o
    output file and succeeds; a (returncode, stderr) tuple fails). ffprobe
    invocations consume ``probe_payloads`` in order.
    """

    def __init__(self):
        self.calls: list[list[str]] = []
        self.timeouts: list[float] = []
        self.ytdlp_results: list = []
        self.probe_payloads: list[str] = []
        self.ffmpeg_returncode = 0

    def __call__(self, cmd, timeout, **kwargs):
        self.calls.append(list(cmd))
        self.timeouts.append(timeout)
        prog = cmd[0]
        if prog == "yt-dlp":
            result = self.ytdlp_results.pop(0) if self.ytdlp_results else "ok"
            if result == "ok":
                template = cmd[cmd.index("-o") + 1]
                Path(template.replace("%(ext)s", "mp4")).write_bytes(b"\x00" * 1024)
                return 0, "", ""
            returncode, stderr = result
            return returncode, "", stderr
        if prog == "ffprobe":
            return 0, self.probe_payloads.pop(0), ""
        if prog == "ffmpeg":
            if self.ffmpeg_returncode == 0:
                Path(cmd[-1]).write_bytes(b"\x00" * 1024)
            return self.ffmpeg_returncode, "", ""
        raise AssertionError(f"unexpected program: {prog}")

    @property
    def ytdlp_calls(self):
        return [c for c in self.calls if c[0] == "yt-dlp"]

    @property
    def ffmpeg_calls(self):
        return [c for c in self.calls if c[0] == "ffmpeg"]


@pytest.fixture(autouse=True)
def plenty_of_disk(monkeypatch):
    """Keep the preflight disk check out of the way unless a test overrides it."""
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


def copy_success_probes(runner):
    """Probe payloads for a clean copy-path run: padded download, then trim."""
    runner.probe_payloads = [
        probe_json(REQUESTED + clipper.SECTION_END_PAD),  # pre-trim
        probe_json(REQUESTED),  # post-trim
    ]


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------

PERMANENT_STDERR = [
    "ERROR: [youtube] dQw4w9WgXcQ: Video unavailable. This video has been removed by the uploader",
    "ERROR: [youtube] abc: Video unavailable. This video is no longer available",
    "ERROR: [youtube] abc: Private video. Sign in if you've been granted access to this video",
    "ERROR: [youtube] abc: Join this channel to get access to members-only content",
    "ERROR: [twitch:vod] 123: This video is subscriber-only",
    "ERROR: [youtube] abc: Sign in to confirm your age. This video may be inappropriate",
    "ERROR: [youtube] abc: This video is age-restricted",
    "ERROR: [youtube] abc: The uploader has not made this video available in your country",
    "ERROR: Unsupported URL: https://example.com/not-a-video",
    "ERROR: [twitch:vod] 999: Video 999 does not exist",
]

RETRYABLE_STDERR = [
    "ERROR: unable to download video data: HTTP Error 403: Forbidden",
    "ERROR: HTTP Error 429: Too Many Requests",
    "ERROR: HTTP Error 500: Internal Server Error",
    "ERROR: HTTP Error 503: Service Unavailable",
    "ERROR: [Errno 104] Connection reset by peer",
    "ERROR: [Errno 111] Connection refused",
    "ERROR: [Errno -3] Temporary failure in name resolution",
    "ERROR: fragment 3 not found, unable to continue",
    "ERROR: Giving up after 10 fragment retries",
    "",  # empty stderr: unknown -> retryable by default
    "ERROR: some brand new failure mode nobody has seen before",
]


@pytest.mark.parametrize("stderr", PERMANENT_STDERR)
def test_permanent_errors_are_not_retryable(stderr):
    retryable, reason = classify_extraction_error(stderr)
    assert retryable is False
    assert reason  # sanitized, human-readable
    assert "ERROR:" not in reason  # raw stderr must not leak into the reason


@pytest.mark.parametrize("stderr", RETRYABLE_STDERR)
def test_transient_and_unknown_errors_are_retryable(stderr):
    retryable, _ = classify_extraction_error(stderr)
    assert retryable is True


# ---------------------------------------------------------------------------
# Copy path (default): command construction
# ---------------------------------------------------------------------------


def test_copy_command_construction(runner, tmp_path):
    copy_success_probes(runner)
    result = extract_clip(SOURCE_URL, START, END, tmp_path)

    assert len(runner.ytdlp_calls) == 1
    cmd = runner.ytdlp_calls[0]
    assert isinstance(cmd, list)  # argv list, never a shell string
    assert cmd[0] == "yt-dlp"
    assert cmd[-1] == SOURCE_URL  # URL is the last argument

    # Section padded past the requested end to cover the GOP start shift.
    section_idx = cmd.index("--download-sections")
    assert cmd[section_idx + 1] == PADDED_SECTION

    # Stream copy: no forced keyframes on the default path.
    assert "--force-keyframes-at-cuts" not in cmd

    # MP4-native codec preference.
    fmt_idx = cmd.index("-f")
    assert cmd[fmt_idx + 1] == clipper.COPY_FORMAT
    assert cmd[fmt_idx + 1].startswith("bv*[vcodec^=avc1][height<=1080]+ba[acodec^=mp4a]")
    sort_idx = cmd.index("-S")
    assert cmd[sort_idx + 1] == "res:1080,vcodec:h264,acodec:aac"

    # Both downloader-args: input-side reconnect, output-side faststart.
    dl_args = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--downloader-args"]
    assert "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5" in dl_args
    assert "ffmpeg_o:-movflags +faststart" in dl_args

    assert result.mode == "copy"
    assert result.output == tmp_path / "clip.mp4"
    assert result.output_bytes == result.output.stat().st_size


def test_copy_remux_command_construction(runner, tmp_path):
    copy_success_probes(runner)
    extract_clip(SOURCE_URL, START, END, tmp_path)

    assert len(runner.ffmpeg_calls) == 1
    remux = runner.ffmpeg_calls[0]
    # The padded section must NOT be trimmed to the requested duration: the
    # copy download starts up to one GOP before the requested start, so a
    # duration cut would silently drop the requested ENDING. The remux keeps
    # the padded window and only rewrites the container for faststart.
    assert "-ss" not in remux
    assert "-t" not in remux
    c_idx = remux.index("-c")
    assert remux[c_idx + 1] == "copy"  # no re-encode in the remux pass
    assert "+faststart" in remux
    assert remux[-1] == str(tmp_path / "clip.mp4")
    assert remux[remux.index("-i") + 1] == str(tmp_path / "section.mp4")


# ---------------------------------------------------------------------------
# Re-encode fallback
# ---------------------------------------------------------------------------


def test_retryable_copy_failure_falls_back_to_reencode(runner, tmp_path):
    runner.ytdlp_results = [(1, "ERROR: HTTP Error 403: Forbidden"), "ok"]
    runner.probe_payloads = [probe_json(REQUESTED)]  # re-encode validation only

    result = extract_clip(SOURCE_URL, START, END, tmp_path)

    assert len(runner.ytdlp_calls) == 2
    reencode = runner.ytdlp_calls[1]
    assert "--force-keyframes-at-cuts" in reencode
    section_idx = reencode.index("--download-sections")
    assert reencode[section_idx + 1] == UNPADDED_SECTION  # no padding when precise
    fmt_idx = reencode.index("-f")
    assert reencode[fmt_idx + 1] == clipper.REENCODE_FORMAT
    dl_args = [reencode[i + 1] for i, a in enumerate(reencode) if a == "--downloader-args"]
    assert "ffmpeg_o:-preset veryfast -movflags +faststart" in dl_args
    assert "ffmpeg_i:-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5" in dl_args

    assert result.mode == "reencode"
    assert result.output == tmp_path / "clip.mp4"
    assert runner.ffmpeg_calls == []  # no local trim on the precise path


def test_non_mp4_codecs_fall_back_to_reencode(runner, tmp_path):
    runner.probe_payloads = [
        probe_json(REQUESTED + clipper.SECTION_END_PAD, video=("vp9",), audio=("opus",)),
        probe_json(REQUESTED),  # re-encode validation
    ]

    result = extract_clip(SOURCE_URL, START, END, tmp_path)

    assert len(runner.ytdlp_calls) == 2
    assert result.mode == "reencode"
    assert runner.ffmpeg_calls == []  # copy path bailed before trimming


def test_permanent_failure_does_not_fall_back(runner, tmp_path):
    stderr = "some earlier noise\nERROR: [youtube] abc: Video unavailable"
    runner.ytdlp_results = [(1, stderr)]

    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, START, END, tmp_path)

    exc = exc_info.value
    assert exc.retryable is False
    assert "Video unavailable" in str(exc)
    assert "ERROR:" not in str(exc)  # message is sanitized
    assert "ERROR: [youtube] abc: Video unavailable" in exc.stderr_tail  # raw kept for logs
    assert len(runner.ytdlp_calls) == 1  # a gone video is gone for re-encode too


def test_timeout_raises_retryable_error(monkeypatch, tmp_path):
    def fake_run(cmd, timeout, **kwargs):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(clipper, "_run_process", fake_run)
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, 0.0, 10.0, tmp_path)
    assert exc_info.value.retryable is True


# ---------------------------------------------------------------------------
# Runtime args: PO token provider + operator escape hatch (P0-6)
# ---------------------------------------------------------------------------

POT_URL = "http://localhost:4416"
POT_EXTRACTOR_ARG = f"youtubepot-bgutilhttp:base_url={POT_URL}"


def override_settings(monkeypatch, **kwargs):
    """Replace clipper's settings lookup (get_settings is lru_cached, so the
    module-level name is swapped rather than mutating the cached instance).
    Explicit kwargs also shield the tests from a developer's real env/.env."""
    settings = Settings(
        _env_file=None,
        pot_provider_url=kwargs.pop("pot_provider_url", None),
        ytdlp_extra_args=kwargs.pop("ytdlp_extra_args", None),
        **kwargs,
    )
    monkeypatch.setattr(clipper, "get_settings", lambda: settings)
    return settings


def extractor_args_of(cmd):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "--extractor-args"]


def test_pot_provider_url_adds_extractor_args_on_both_paths(monkeypatch, runner, tmp_path):
    override_settings(monkeypatch, pot_provider_url=POT_URL)
    # Copy attempt fails retryably so the re-encode fallback also runs.
    runner.ytdlp_results = [(1, "ERROR: HTTP Error 403: Forbidden"), "ok"]
    runner.probe_payloads = [probe_json(REQUESTED)]

    extract_clip(SOURCE_URL, START, END, tmp_path)

    assert len(runner.ytdlp_calls) == 2
    for cmd in runner.ytdlp_calls:  # copy and re-encode alike
        assert POT_EXTRACTOR_ARG in extractor_args_of(cmd)
        assert cmd[-1] == SOURCE_URL  # URL stays the last argument


def test_no_pot_provider_url_leaves_commands_unchanged(monkeypatch, runner, tmp_path):
    override_settings(monkeypatch, pot_provider_url=None)
    copy_success_probes(runner)

    extract_clip(SOURCE_URL, START, END, tmp_path)

    cmd = runner.ytdlp_calls[0]
    assert "--extractor-args" not in cmd
    assert cmd[-1] == SOURCE_URL


def test_ytdlp_extra_args_are_shell_lexed_and_appended(monkeypatch, runner, tmp_path):
    override_settings(
        monkeypatch,
        ytdlp_extra_args=(
            '--proxy http://proxy.internal:8080 '
            '--extractor-args "youtube:player_client=default,-tv"'
        ),
    )
    copy_success_probes(runner)

    extract_clip(SOURCE_URL, START, END, tmp_path)

    cmd = runner.ytdlp_calls[0]
    proxy_idx = cmd.index("--proxy")
    assert cmd[proxy_idx + 1] == "http://proxy.internal:8080"
    # shlex strips the quotes; the quoted value is one argv element.
    assert "youtube:player_client=default,-tv" in extractor_args_of(cmd)
    assert cmd[-1] == SOURCE_URL


def test_pot_and_extra_args_combine_with_url_last(monkeypatch, runner, tmp_path):
    override_settings(
        monkeypatch,
        pot_provider_url=POT_URL,
        ytdlp_extra_args="--proxy http://proxy.internal:8080",
    )
    copy_success_probes(runner)

    extract_clip(SOURCE_URL, START, END, tmp_path)

    cmd = runner.ytdlp_calls[0]
    assert POT_EXTRACTOR_ARG in extractor_args_of(cmd)
    assert "--proxy" in cmd
    assert cmd[-1] == SOURCE_URL


def test_bot_check_stderr_is_retryable():
    """The P0-6 failure mode itself: bot challenges must redeliver, not fail."""
    retryable, reason = classify_extraction_error(
        "ERROR: [youtube] abc: Sign in to confirm you're not a bot. "
        "Use --cookies-from-browser or --cookies for the authentication."
    )
    assert retryable is True
    assert "ERROR:" not in reason


# ---------------------------------------------------------------------------
# ffprobe validation gate (P1-2)
# ---------------------------------------------------------------------------


def make_file(tmp_path, size=1024) -> Path:
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00" * size)
    return path


def test_validate_output_accepts_good_clip(runner, tmp_path):
    path = make_file(tmp_path)
    runner.probe_payloads = [probe_json(10.0)]
    info = clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert info.duration == 10.0
    assert info.video_codecs == ["h264"]
    assert info.audio_codecs == ["aac"]


def test_validate_output_allows_missing_audio_but_logs(runner, tmp_path, caplog):
    path = make_file(tmp_path)
    runner.probe_payloads = [probe_json(10.0, audio=())]
    with caplog.at_level("WARNING", logger="worker.clipper"):
        info = clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert info.audio_codecs == []
    assert any("no audio stream" in r.getMessage() for r in caplog.records)


def test_validate_output_rejects_missing_video(runner, tmp_path):
    path = make_file(tmp_path)
    runner.probe_payloads = [probe_json(10.0, video=())]
    with pytest.raises(ClipExtractionError) as exc_info:
        clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert exc_info.value.retryable is True  # truncated download: transient


def test_validate_output_rejects_short_duration(runner, tmp_path):
    path = make_file(tmp_path)
    runner.probe_payloads = [probe_json(4.0)]  # requested 10s, tolerance 2s
    with pytest.raises(ClipExtractionError) as exc_info:
        clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert exc_info.value.retryable is True


def test_validate_output_rejects_empty_file(runner, tmp_path):
    path = make_file(tmp_path, size=0)
    with pytest.raises(ClipExtractionError) as exc_info:
        clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert exc_info.value.retryable is True
    assert runner.calls == []  # rejected before ffprobe even runs


def test_validate_output_rejects_oversized_file_permanently(monkeypatch, runner, tmp_path):
    monkeypatch.setattr(clipper, "MAX_OUTPUT_BYTES", 512)
    path = make_file(tmp_path, size=1024)
    with pytest.raises(ClipExtractionError) as exc_info:
        clipper._validate_output(path, 10.0, under_tolerance=2.0, over_tolerance=2.0)
    assert exc_info.value.retryable is False  # retrying would produce the same bytes


def test_oversized_copy_output_fails_without_fallback(monkeypatch, runner, tmp_path):
    monkeypatch.setattr(clipper, "MAX_OUTPUT_BYTES", 512)  # fake yt-dlp writes 1024
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, START, END, tmp_path)
    assert exc_info.value.retryable is False
    assert len(runner.ytdlp_calls) == 1  # permanent: no re-encode attempt


# ---------------------------------------------------------------------------
# Size guardrails: disk preflight (P1-2)
# ---------------------------------------------------------------------------


def test_insufficient_disk_space_fails_before_any_subprocess(monkeypatch, runner, tmp_path):
    monkeypatch.setattr(
        clipper.shutil,
        "disk_usage",
        lambda p: SimpleNamespace(total=0, used=0, free=clipper.MIN_FREE_DISK_BYTES - 1),
    )
    with pytest.raises(ClipExtractionError) as exc_info:
        extract_clip(SOURCE_URL, START, END, tmp_path)
    assert exc_info.value.retryable is True  # another worker may have space
    assert runner.calls == []


# ---------------------------------------------------------------------------
# Process-group kill on timeout (P1-4)
# ---------------------------------------------------------------------------


def test_run_process_kills_process_group_on_timeout(monkeypatch):
    events: list[tuple] = []

    class FakeProc:
        pid = 4242

        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(["yt-dlp"], timeout)

        def wait(self, timeout=None):
            events.append(("wait", timeout))
            waits = [e for e in events if e[0] == "wait"]
            if len(waits) == 1:
                # Group ignored SIGTERM within the grace period.
                raise subprocess.TimeoutExpired(["yt-dlp"], timeout)
            return 0

    popen_kwargs: dict = {}

    def fake_popen(cmd, **kwargs):
        popen_kwargs.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(clipper.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(clipper.os, "getpgid", lambda pid: 999)
    monkeypatch.setattr(
        clipper.os, "killpg", lambda pgid, sig: events.append(("killpg", pgid, sig))
    )

    with pytest.raises(subprocess.TimeoutExpired):
        clipper._run_process(["yt-dlp", "--version"], timeout=1, kill_grace=0.01)

    # Own process group so the kill reaches ffmpeg grandchildren.
    assert popen_kwargs["start_new_session"] is True
    assert ("killpg", 999, signal.SIGTERM) in events
    assert ("killpg", 999, signal.SIGKILL) in events  # escalated after grace


def test_run_process_never_uses_shell(monkeypatch):
    popen_kwargs: dict = {}

    class FakeProc:
        returncode = 0

        def communicate(self, timeout=None):
            return "", ""

    def fake_popen(cmd, **kwargs):
        popen_kwargs.update(kwargs)
        assert isinstance(cmd, list)
        return FakeProc()

    monkeypatch.setattr(clipper.subprocess, "Popen", fake_popen)
    clipper._run_process(["ffprobe", "-v", "error"], timeout=5)
    assert "shell" not in popen_kwargs  # never shell=True

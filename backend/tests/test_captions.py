"""Tests for worker/captions.py: ASS generation per preset, transcript
mapping, lazy model loading and the no-speech path.

faster-whisper is never imported for real: the model is faked via sys.modules
so no model download or inference happens in unit tests.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.rendering import CaptionPreset
from worker import captions
from worker.captions import Segment, Word

# ---------------------------------------------------------------------------
# Fixtures / fake transcript
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def fresh_model_cache(monkeypatch):
    """Each test starts without a cached WhisperModel."""
    monkeypatch.setattr(captions, "_model", None)


def make_transcript() -> list[Segment]:
    return [
        Segment(
            start=0.5,
            end=2.0,
            text="hello there world",
            words=[
                Word(start=0.5, end=0.9, text="hello"),
                Word(start=1.0, end=1.4, text="there"),
                Word(start=1.5, end=2.0, text="world"),
            ],
        ),
        Segment(
            start=3.0,
            end=4.5,
            text="second line here now again",
            words=[
                Word(start=3.0, end=3.2, text="second"),
                Word(start=3.2, end=3.5, text="line"),
                Word(start=3.5, end=3.8, text="here"),
                Word(start=3.8, end=4.1, text="now"),
                Word(start=4.1, end=4.5, text="again"),
            ],
        ),
    ]


def style_line(ass_text: str) -> str:
    return next(l for l in ass_text.splitlines() if l.startswith("Style:"))


def dialogue_lines(ass_text: str) -> list[str]:
    return [l for l in ass_text.splitlines() if l.startswith("Dialogue:")]


def alignment_of(style: str) -> str:
    # Format: ..., Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
    return style.split(",")[-5]


# ---------------------------------------------------------------------------
# Timestamps
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (0.0, "0:00:00.00"),
        (1.5, "0:00:01.50"),
        (59.999, "0:01:00.00"),
        (3661.25, "1:01:01.25"),
        (-0.4, "0:00:00.00"),  # never negative
    ],
)
def test_ass_time_format(seconds, expected):
    assert captions._ass_time(seconds) == expected


# ---------------------------------------------------------------------------
# ASS generation per preset
# ---------------------------------------------------------------------------


def test_ass_header_targets_output_canvas():
    ass = captions.build_ass(make_transcript(), CaptionPreset.minimal_bottom)
    assert "PlayResX: 1080" in ass
    assert "PlayResY: 1920" in ass
    assert "[V4+ Styles]" in ass
    assert "[Events]" in ass


def test_bold_center_style_is_large_bold_centered():
    ass = captions.build_ass(make_transcript(), CaptionPreset.bold_center)
    style = style_line(ass)
    fields = style.split(",")
    assert fields[2] == "96"  # Fontsize: largest of the presets
    assert fields[7] == "-1"  # Bold on
    assert alignment_of(style) == "5"  # middle-center


def test_bold_center_groups_words_into_short_cards():
    ass = captions.build_ass(make_transcript(), CaptionPreset.bold_center)
    lines = dialogue_lines(ass)
    # Segment 1 (3 words) -> 1 card; segment 2 (5 words) -> 2 cards of <=4.
    assert len(lines) == 3
    assert "hello there world" in lines[0]
    assert lines[0].startswith("Dialogue: 0,0:00:00.50,0:00:02.00")
    assert "second line here now" in lines[1]
    assert "again" in lines[2]
    # Card boundaries follow word timestamps, not segment bounds.
    assert lines[2].startswith("Dialogue: 0,0:00:04.10,0:00:04.50")


def test_karaoke_bottom_uses_word_level_kf_tags():
    ass = captions.build_ass(make_transcript(), CaptionPreset.karaoke_bottom)
    style = style_line(ass)
    assert alignment_of(style) == "2"  # bottom-center
    lines = dialogue_lines(ass)
    assert len(lines) == 2  # one line per segment
    # Word slots run to the next word's start: hello 0.5->1.0 = 50cs.
    assert "{\\kf50}hello" in lines[0]
    assert "{\\kf50}there" in lines[0]
    assert "{\\kf50}world" in lines[0]  # last word keeps spoken duration


def test_karaoke_without_word_timestamps_falls_back_to_plain_text():
    segment = Segment(start=0.0, end=2.0, text="no words here", words=[])
    ass = captions.build_ass([segment], CaptionPreset.karaoke_bottom)
    line = dialogue_lines(ass)[0]
    assert "\\kf" not in line
    assert "no words here" in line


def test_minimal_bottom_is_one_plain_line_per_segment():
    ass = captions.build_ass(make_transcript(), CaptionPreset.minimal_bottom)
    style = style_line(ass)
    assert alignment_of(style) == "2"
    assert style.split(",")[7] == "0"  # not bold
    lines = dialogue_lines(ass)
    assert len(lines) == 2
    assert "\\kf" not in ass
    assert "hello there world" in lines[0]
    assert "second line here now again" in lines[1]


def test_transcript_text_cannot_inject_ass_overrides():
    segment = Segment(start=0.0, end=1.0, text=r"evil {\an8}{\fs300} text", words=[])
    for preset in CaptionPreset:
        ass = captions.build_ass([segment], preset)
        body = dialogue_lines(ass)[0]
        assert "{\\an8}" not in body
        assert "{\\fs300}" not in body
        assert "\\" not in body.split(",,")[-1]  # no raw override escapes


# ---------------------------------------------------------------------------
# Transcription mapping + lazy model
# ---------------------------------------------------------------------------


class FakeWhisperModel:
    instances: list["FakeWhisperModel"] = []
    result: list = []

    def __init__(self, model_size, device=None, compute_type=None):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        FakeWhisperModel.instances.append(self)

    def transcribe(self, path, **kwargs):
        self.transcribe_kwargs = kwargs
        return iter(FakeWhisperModel.result), SimpleNamespace(language="en")


@pytest.fixture()
def fake_whisper(monkeypatch):
    FakeWhisperModel.instances = []
    FakeWhisperModel.result = []
    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel)
    )
    return FakeWhisperModel


def raw_segment(text, start=0.0, end=1.0, words=()):
    return SimpleNamespace(
        text=text,
        start=start,
        end=end,
        words=[SimpleNamespace(word=w[0], start=w[1], end=w[2]) for w in words],
    )


def test_model_is_loaded_lazily_once_with_settings(fake_whisper, monkeypatch):
    from app.config import Settings

    settings = Settings(
        _env_file=None,
        faster_whisper_model="small",
        faster_whisper_compute_type="int8",
    )
    monkeypatch.setattr(captions, "get_settings", lambda: settings)

    assert fake_whisper.instances == []  # nothing loaded at import time
    model_a = captions._get_model()
    model_b = captions._get_model()
    assert model_a is model_b
    assert len(fake_whisper.instances) == 1
    loaded = fake_whisper.instances[0]
    assert loaded.model_size == "small"
    assert loaded.device == "cpu"
    assert loaded.compute_type == "int8"


def test_transcribe_maps_segments_and_words(fake_whisper, tmp_path):
    fake_whisper.result = [
        raw_segment(
            "  hello world ",
            start=0.0,
            end=1.2,
            words=[(" hello", 0.0, 0.5), (" world", 0.6, 1.2)],
        ),
        raw_segment("   ", start=2.0, end=2.5),  # whitespace-only: dropped
    ]
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00")

    segments = captions.transcribe(clip)

    assert len(segments) == 1
    seg = segments[0]
    assert seg.text == "hello world"
    assert [w.text for w in seg.words] == ["hello", "world"]
    assert seg.words[0].start == 0.0
    # Word timestamps requested from the model (needed for karaoke/cards).
    assert fake_whisper.instances[0].transcribe_kwargs["word_timestamps"] is True


def test_generate_captions_writes_ass_file(fake_whisper, monkeypatch, tmp_path):
    monkeypatch.setattr(
        captions, "transcribe", lambda path: make_transcript()
    )
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00")

    ass_path = captions.generate_captions(
        clip, CaptionPreset.karaoke_bottom, tmp_path
    )

    assert ass_path == tmp_path / "captions.ass"
    content = ass_path.read_text(encoding="utf-8")
    assert "Dialogue:" in content
    assert "\\kf" in content


def test_generate_captions_returns_none_on_no_speech(fake_whisper, monkeypatch, tmp_path):
    monkeypatch.setattr(captions, "transcribe", lambda path: [])
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00")

    assert captions.generate_captions(clip, CaptionPreset.bold_center, tmp_path) is None
    assert not (tmp_path / "captions.ass").exists()

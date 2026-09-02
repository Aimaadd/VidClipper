"""Auto-captions: transcribe a clip with faster-whisper, emit a styled .ass.

The .ass file is burned into the vertical render's single encode pass via the
`ass` filter (see worker/render.py), so captions never cost extra encoding.

Transcription always runs on the already-extracted clip (<= 5 minutes of
audio, CPU-only int8 inference), never on the full source. The WhisperModel
is loaded lazily once per worker process and reused across jobs; model size
and compute type come from settings so operators can trade accuracy for
speed without a code change.

No speech (silent gameplay, music-only) is a normal outcome: transcribe()
returns no segments and the pipeline simply skips the caption burn.
"""

import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app.config import get_settings
from app.rendering import OUTPUT_HEIGHT, OUTPUT_WIDTH, CaptionPreset

logger = logging.getLogger(__name__)

# bold_center shows short word-groups (TikTok-style cards) instead of full
# sentences; longer runs of text belong to the bottom presets.
MAX_WORDS_PER_CARD = 4

ASS_FILENAME = "captions.ass"

# Styles target the 1080x1920 canvas (PlayResX/Y below). Field order follows
# the V4+ Format line in _HEADER. Colors are ASS &HAABBGGRR.
_PRESET_STYLES: dict[CaptionPreset, str] = {
    # Large bold white, centered mid-frame (alignment 5), heavy outline.
    CaptionPreset.bold_center: (
        "Style: Default,Arial,96,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,6,2,5,60,60,0,1"
    ),
    # Word-highlight near the bottom: unsung text is white (Secondary),
    # sung text turns yellow (Primary) via \kf timing.
    CaptionPreset.karaoke_bottom: (
        "Style: Default,Arial,72,&H0000E0FF,&H00FFFFFF,&H00000000,&H80000000,"
        "-1,0,0,0,100,100,0,0,1,4,2,2,60,60,280,1"
    ),
    # Simple small white text at the bottom.
    CaptionPreset.minimal_bottom: (
        "Style: Default,Arial,54,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,3,1,2,60,60,220,1"
    ),
}

_HEADER = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {OUTPUT_WIDTH}
PlayResY: {OUTPUT_HEIGHT}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{{style}}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


@dataclass
class Word:
    start: float
    end: float
    text: str


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list[Word] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Lazy model
# ---------------------------------------------------------------------------

_model = None
_model_lock = threading.Lock()


def _get_model():
    """Load the WhisperModel once per process (CPU, settings-driven size)."""
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                from faster_whisper import WhisperModel

                settings = get_settings()
                logger.info(
                    "Loading faster-whisper model=%s compute_type=%s",
                    settings.faster_whisper_model,
                    settings.faster_whisper_compute_type,
                )
                _model = WhisperModel(
                    settings.faster_whisper_model,
                    device="cpu",
                    compute_type=settings.faster_whisper_compute_type,
                )
    return _model


def transcribe(clip_path: Path) -> list[Segment]:
    """Transcribe the clip's audio; empty list means no detectable speech."""
    model = _get_model()
    raw_segments, info = model.transcribe(
        str(clip_path),
        word_timestamps=True,
        vad_filter=True,
    )
    segments: list[Segment] = []
    for seg in raw_segments:  # generator: consuming it runs the inference
        text = seg.text.strip()
        if not text:
            continue
        words = [
            Word(start=w.start, end=w.end, text=w.word.strip())
            for w in (seg.words or [])
            if w.word.strip()
        ]
        segments.append(Segment(start=seg.start, end=seg.end, text=text, words=words))
    logger.info(
        "Transcribed %s: %d segment(s), language=%s",
        clip_path.name,
        len(segments),
        getattr(info, "language", "?"),
    )
    return segments


# ---------------------------------------------------------------------------
# ASS generation
# ---------------------------------------------------------------------------


def _ass_time(seconds: float) -> str:
    """Seconds -> ASS H:MM:SS.cc timestamp."""
    cs = max(0, int(round(seconds * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _escape_text(text: str) -> str:
    """Neutralize ASS override/injection characters in transcript text."""
    return (
        text.replace("\\", "")
        .replace("{", "(")
        .replace("}", ")")
        .replace("\n", " ")
    )


def _dialogue(start: float, end: float, text: str) -> str:
    return f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Default,,0,0,0,,{text}"


def _events_bold_center(segments: list[Segment]) -> list[str]:
    """Short word-group cards; falls back to full segments without words."""
    events: list[str] = []
    for seg in segments:
        if not seg.words:
            events.append(_dialogue(seg.start, seg.end, _escape_text(seg.text)))
            continue
        for i in range(0, len(seg.words), MAX_WORDS_PER_CARD):
            group = seg.words[i : i + MAX_WORDS_PER_CARD]
            text = _escape_text(" ".join(w.text for w in group))
            events.append(_dialogue(group[0].start, group[-1].end, text))
    return events


def _events_karaoke(segments: list[Segment]) -> list[str]:
    """One line per segment with \\kf word timing (fill sweep highlight)."""
    events: list[str] = []
    for seg in segments:
        if not seg.words:
            events.append(_dialogue(seg.start, seg.end, _escape_text(seg.text)))
            continue
        parts: list[str] = []
        for i, word in enumerate(seg.words):
            # \kf durations are consecutive from the line start, so each
            # word's slot runs until the NEXT word begins (absorbing gaps);
            # the last word keeps its own spoken duration.
            if i + 1 < len(seg.words):
                slot_end = seg.words[i + 1].start
            else:
                slot_end = word.end
            duration_cs = max(1, int(round((slot_end - word.start) * 100)))
            parts.append(f"{{\\kf{duration_cs}}}{_escape_text(word.text)}")
        events.append(_dialogue(seg.words[0].start, seg.end, " ".join(parts)))
    return events


def _events_minimal(segments: list[Segment]) -> list[str]:
    return [_dialogue(s.start, s.end, _escape_text(s.text)) for s in segments]


_EVENT_BUILDERS = {
    CaptionPreset.bold_center: _events_bold_center,
    CaptionPreset.karaoke_bottom: _events_karaoke,
    CaptionPreset.minimal_bottom: _events_minimal,
}


def build_ass(segments: list[Segment], preset: CaptionPreset) -> str:
    header = _HEADER.format(style=_PRESET_STYLES[preset])
    events = _EVENT_BUILDERS[preset](segments)
    return header + "\n".join(events) + "\n"


def generate_captions(
    clip_path: Path, preset: CaptionPreset, output_dir: Path
) -> Path | None:
    """Transcribe and write the .ass file; None when there is no speech."""
    segments = transcribe(clip_path)
    if not segments:
        logger.info("No speech detected in %s; skipping captions", clip_path.name)
        return None
    ass_path = output_dir / ASS_FILENAME
    ass_path.write_text(build_ass(segments, preset), encoding="utf-8")
    return ass_path

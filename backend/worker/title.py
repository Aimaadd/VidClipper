"""Title overlay: the user's text as an .ass subtitle shown for the whole
clip, burned in by the same `ass` filter as captions (see render.py).

Sizes are fractions of the output frame, so the title looks the same on the
1080x1920 vertical canvas and on an original 16:9 frame of any resolution.
"""

from pathlib import Path

from app.rendering import TitlePosition, TitleSpec

TITLE_FILENAME = "title.ass"

# Text height relative to the frame's shorter side, and margins relative to
# the frame. A 16:9 frame is wide, so the same share of its height reads as
# a similar size to the eye as on the tall vertical canvas.
FONT_SIZE_RATIO = 0.066
VERTICAL_MARGIN_RATIO = 0.07
SIDE_MARGIN_RATIO = 0.06
# Padding of the opaque box around the text, relative to the font size.
BOX_PADDING_RATIO = 0.3

# ASS numpad alignment: 8 = top center, 5 = middle center, 2 = bottom center.
_ALIGNMENT = {TitlePosition.top: 8, TitlePosition.center: 5, TitlePosition.bottom: 2}

# Shown from the first frame until the clip ends (longer than any clip).
_START = "0:00:00.00"
_END = "9:59:59.99"


def _escape(text: str) -> str:
    """Neutralize ASS override characters; keep the user's line breaks."""
    lines = (
        line.replace("\\", "").replace("{", "(").replace("}", ")")
        for line in text.split("\n")
    )
    return "\\N".join(lines)


def build_title_ass(title: TitleSpec, width: int, height: int) -> str:
    font_size = round(min(width, height) * FONT_SIZE_RATIO)
    margin_v = round(height * VERTICAL_MARGIN_RATIO)
    margin_side = round(width * SIDE_MARGIN_RATIO)
    padding = max(2, round(font_size * BOX_PADDING_RATIO))
    # BorderStyle 3 draws an opaque box behind the text in OutlineColour
    # (here black at ~60% opacity; ASS alpha 00 = opaque, FF = clear).
    style = (
        f"Style: Title,Arial,{font_size},&H00FFFFFF,&H00FFFFFF,&H64000000,&H00000000,"
        f"-1,0,0,0,100,100,0,0,3,{padding},0,{_ALIGNMENT[title.position]},"
        f"{margin_side},{margin_side},{margin_v},1"
    )
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{style}\n"
        "\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 1,{_START},{_END},Title,,0,0,0,,{_escape(title.text)}\n"
    )


def write_title(title: TitleSpec, width: int, height: int, output_dir: Path) -> Path:
    path = output_dir / TITLE_FILENAME
    path.write_text(build_title_ass(title, width, height), encoding="utf-8")
    return path

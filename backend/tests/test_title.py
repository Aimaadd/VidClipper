"""Title overlay: spec validation, the .ass it produces, how it chains into
the render graph, and one real ffmpeg render (skipped without ffmpeg)."""

import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.rendering import (
    CaptionSpec,
    Layout,
    Region,
    RenderSpec,
    TitlePosition,
    TitleSpec,
)
from worker import render, title

FULL = {"screen": Region(x=0, y=0, w=1, h=1)}


class TestTitleSpec:
    def test_whitespace_is_collapsed_and_blank_lines_dropped(self):
        spec = TitleSpec(text="  Best   play\n\n of the  night  ")
        assert spec.text == "Best play\nof the night"

    @pytest.mark.parametrize("text", ["", "   ", "\n\n"])
    def test_empty_title_is_rejected(self, text):
        with pytest.raises(ValidationError):
            TitleSpec(text=text)

    def test_more_than_three_lines_is_rejected(self):
        with pytest.raises(ValidationError):
            TitleSpec(text="a\nb\nc\nd")

    def test_overlong_title_is_rejected(self):
        with pytest.raises(ValidationError):
            TitleSpec(text="x" * 101)

    def test_position_defaults_to_top(self):
        assert TitleSpec(text="Hi").position == TitlePosition.top


class TestRenderSpecWithTitle:
    def test_original_layout_with_title_is_valid(self):
        spec = RenderSpec(layout=Layout.original, title=TitleSpec(text="Hi"))
        assert not spec.is_vertical

    def test_original_layout_without_title_is_rejected(self):
        with pytest.raises(ValidationError, match="requires a title"):
            RenderSpec(layout=Layout.original)

    def test_original_layout_rejects_captions(self):
        with pytest.raises(ValidationError, match="vertical layout"):
            RenderSpec(
                layout=Layout.original,
                title=TitleSpec(text="Hi"),
                captions=CaptionSpec(enabled=True),
            )

    def test_vertical_layout_takes_an_optional_title(self):
        spec = RenderSpec(layout=Layout.crop, regions=FULL, title=TitleSpec(text="Hi"))
        assert spec.is_vertical and spec.title.text == "Hi"


class TestTitleAss:
    def test_canvas_matches_the_output_frame(self):
        ass = title.build_title_ass(TitleSpec(text="Hi"), 1280, 720)
        assert "PlayResX: 1280" in ass and "PlayResY: 720" in ass

    @pytest.mark.parametrize(
        ("position", "alignment"),
        [(TitlePosition.top, 8), (TitlePosition.center, 5), (TitlePosition.bottom, 2)],
    )
    def test_position_maps_to_ass_alignment(self, position, alignment):
        ass = title.build_title_ass(TitleSpec(text="Hi", position=position), 1080, 1920)
        style = next(line for line in ass.splitlines() if line.startswith("Style: Title"))
        assert style.split(",")[18] == str(alignment)

    def test_opaque_box_style(self):
        ass = title.build_title_ass(TitleSpec(text="Hi"), 1080, 1920)
        style = next(line for line in ass.splitlines() if line.startswith("Style: Title"))
        assert style.split(",")[15] == "3"  # BorderStyle 3 = box behind text

    def test_font_scales_with_the_frame(self):
        def font_size(w, h):
            ass = title.build_title_ass(TitleSpec(text="Hi"), w, h)
            style = next(line for line in ass.splitlines() if line.startswith("Style: Title"))
            return int(style.split(",")[2])

        assert font_size(1920, 1080) == font_size(1080, 1920)
        assert font_size(1280, 720) < font_size(1920, 1080)

    def test_line_breaks_become_ass_newlines(self):
        ass = title.build_title_ass(TitleSpec(text="Line one\nLine two"), 1080, 1920)
        assert ass.rstrip().endswith(",,Line one\\NLine two")

    def test_override_tags_cannot_be_injected(self):
        ass = title.build_title_ass(TitleSpec(text="{\\pos(0,0)}Hacked\\N"), 1080, 1920)
        dialogue = ass.rstrip().splitlines()[-1]
        assert "{" not in dialogue and "\\pos" not in dialogue
        assert dialogue.endswith("(pos(0,0))HackedN")

    def test_title_spans_the_whole_clip(self):
        ass = title.build_title_ass(TitleSpec(text="Hi"), 1080, 1920)
        assert "Dialogue: 1,0:00:00.00,9:59:59.99,Title," in ass


class TestGraph:
    def test_original_layout_keeps_the_source_frame(self):
        spec = RenderSpec(layout=Layout.original, title=TitleSpec(text="Hi"))
        graph, label = render.build_filtergraph(spec, 1280, 720, title_path=Path("/t/title.ass"))
        assert graph.startswith("[0:v]crop=1280:720:0:0,setsar=1[vout]")
        assert graph.endswith("[vout]ass=filename='/t/title.ass'[vtitle]")
        assert label == "vtitle"

    def test_odd_source_sizes_round_down_to_even(self):
        spec = RenderSpec(layout=Layout.original, title=TitleSpec(text="Hi"))
        assert render.output_size(spec, 853, 481) == (852, 480)

    def test_title_is_drawn_after_captions(self):
        spec = RenderSpec(layout=Layout.crop, regions=FULL, title=TitleSpec(text="Hi"))
        graph, label = render.build_filtergraph(
            spec, 1920, 1080, ass_path=Path("/t/captions.ass"), title_path=Path("/t/title.ass")
        )
        assert "[vout]ass=filename='/t/captions.ass'[vcap]" in graph
        assert graph.endswith("[vcap]ass=filename='/t/title.ass'[vtitle]")
        assert label == "vtitle"

    def test_vertical_output_is_the_9_16_canvas(self):
        spec = RenderSpec(layout=Layout.fill, regions=FULL)
        assert render.output_size(spec, 1920, 1080) == (1080, 1920)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_title_is_burned_into_the_pixels(tmp_path):
    """A black source with a white title must come out with bright pixels in
    the top band (where the title is) and a dark bottom band."""
    source = tmp_path / "source.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=black:s=640x360:d=1",
         "-pix_fmt", "yuv420p", str(source)],
        check=True, capture_output=True,
    )
    spec = RenderSpec(layout=Layout.original, title=TitleSpec(text="BIG TITLE"))
    title_path = title.write_title(spec.title, 640, 360, tmp_path)
    output = tmp_path / "clip.mp4"
    cmd = render.build_render_command(source, output, spec, 640, 360, title_path=title_path)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 and "No such filter: 'ass'" in result.stderr:
        pytest.skip("ffmpeg built without libass")
    assert result.returncode == 0, result.stderr[-500:]

    def band_brightness(y: int) -> int:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(output), "-frames:v", "1",
             "-vf", f"crop=640:60:0:{y},format=gray", "-f", "rawvideo", "-"],
            check=True, capture_output=True,
        ).stdout
        return max(raw)

    assert band_brightness(0) > 200  # title text
    assert band_brightness(300) < 40  # untouched black frame

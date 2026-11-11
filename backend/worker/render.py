"""Build the single-pass ffmpeg command for rendered clips.

Pure command construction — no subprocess runs here. clipper.py executes the
returned argv with its process-group runner and validates the output, so all
timeout/kill/validation behavior stays in one place.

Every layout produces one filtergraph and ONE encode pass:

    crop   source region scaled-to-cover the full 1080x1920 canvas
    fill   region fit to width, blurred scaled-to-cover copy behind it
    split  camera slot stacked on top of the screen slot (vstack)
    pip    screen covers the canvas, camera overlaid small in a corner
    original  the source frame unchanged (only overlays are added)

Caption and title burn-in (`ass` filters) are appended to the same graph so
overlays never cost a second encode.
"""

from pathlib import Path

from app.rendering import (
    CAMERA,
    OUTPUT_HEIGHT,
    OUTPUT_WIDTH,
    SCREEN,
    Layout,
    Region,
    RenderSpec,
)

# Split layout: fraction of the output height given to the camera slot (top).
# The screen slot gets the remainder. Module constant so a later RenderSpec
# field can override it without touching the graph builders.
SPLIT_CAMERA_RATIO = 0.33

# PiP layout: overlay width and margin from the frame edges, output pixels.
PIP_WIDTH = 420
PIP_MARGIN = 40

# Fill layout: background blur. boxblur is much cheaper on CPU than gblur and
# the background is decorative, so cheap is right.
FILL_BLUR = "boxblur=luma_radius=24:luma_power=2:chroma_radius=12:chroma_power=2"

# One x264 software encode (no GPU): veryfast/23 matches the quality/CPU
# trade-off already used on the re-encode download path.
VIDEO_PRESET = "veryfast"
VIDEO_CRF = "23"
AUDIO_BITRATE = "128k"

# Worst case is a 5-minute 1080x1920 software encode with four filter chains
# on a modest CPU.
RENDER_TIMEOUT_SECONDS = 600

_PIP_POSITIONS = {
    "top-left": (f"{PIP_MARGIN}", f"{PIP_MARGIN}"),
    "top-right": (f"main_w-overlay_w-{PIP_MARGIN}", f"{PIP_MARGIN}"),
    "bottom-left": (f"{PIP_MARGIN}", f"main_h-overlay_h-{PIP_MARGIN}"),
    "bottom-right": (
        f"main_w-overlay_w-{PIP_MARGIN}",
        f"main_h-overlay_h-{PIP_MARGIN}",
    ),
}


def region_to_pixels(region: Region, src_w: int, src_h: int) -> tuple[int, int, int, int]:
    """Normalized [0,1] region -> integer (x, y, w, h) in source pixels.

    Clamped to the source frame and forced to even dimensions (>= 2x2) so
    every derived crop is valid for yuv420p subsampling.
    """
    x = int(region.x * src_w)
    y = int(region.y * src_h)
    w = int(region.w * src_w)
    h = int(region.h * src_h)
    x = max(0, min(x, src_w - 2))
    y = max(0, min(y, src_h - 2))
    w = max(2, min(w, src_w - x))
    h = max(2, min(h, src_h - y))
    w -= w % 2
    h -= h % 2
    return x, y, w, h


def split_slot_heights() -> tuple[int, int]:
    """(camera_h, screen_h) for the split layout; even, summing to 1920."""
    camera_h = int(OUTPUT_HEIGHT * SPLIT_CAMERA_RATIO)
    camera_h -= camera_h % 2
    return camera_h, OUTPUT_HEIGHT - camera_h


def _crop_expr(px: tuple[int, int, int, int]) -> str:
    x, y, w, h = px
    return f"crop={w}:{h}:{x}:{y}"


def _cover(px: tuple[int, int, int, int], slot_w: int, slot_h: int) -> str:
    """Crop the source region, scale to cover slot_w x slot_h, center-crop."""
    return (
        f"{_crop_expr(px)},"
        f"scale={slot_w}:{slot_h}:force_original_aspect_ratio=increase,"
        f"crop={slot_w}:{slot_h},setsar=1"
    )


def output_size(spec: RenderSpec, src_w: int, src_h: int) -> tuple[int, int]:
    """Pixel size of the rendered clip: the 9:16 canvas for vertical layouts,
    the source size (rounded down to even, as yuv420p requires) otherwise."""
    if spec.is_vertical:
        return OUTPUT_WIDTH, OUTPUT_HEIGHT
    return max(2, src_w - src_w % 2), max(2, src_h - src_h % 2)


def _graph_original(spec: RenderSpec, src_w: int, src_h: int) -> list[str]:
    w, h = output_size(spec, src_w, src_h)
    return [f"[0:v]crop={w}:{h}:0:0,setsar=1[vout]"]


def _graph_crop(spec: RenderSpec, src_w: int, src_h: int) -> list[str]:
    px = region_to_pixels(spec.regions[SCREEN], src_w, src_h)
    return [f"[0:v]{_cover(px, OUTPUT_WIDTH, OUTPUT_HEIGHT)}[vout]"]


def _graph_fill(spec: RenderSpec, src_w: int, src_h: int) -> list[str]:
    px = region_to_pixels(spec.regions[SCREEN], src_w, src_h)
    return [
        "[0:v]split=2[bg][fg]",
        f"[bg]{_cover(px, OUTPUT_WIDTH, OUTPUT_HEIGHT)},{FILL_BLUR}[bgv]",
        # Foreground fits INSIDE the canvas (width 1080 for landscape
        # regions); decrease + force_divisible_by keeps dims even.
        f"[fg]{_crop_expr(px)},"
        f"scale={OUTPUT_WIDTH}:{OUTPUT_HEIGHT}:"
        f"force_original_aspect_ratio=decrease:force_divisible_by=2,"
        f"setsar=1[fgv]",
        "[bgv][fgv]overlay=(W-w)/2:(H-h)/2[vout]",
    ]


def _graph_split(spec: RenderSpec, src_w: int, src_h: int) -> list[str]:
    camera_h, screen_h = split_slot_heights()
    cam_px = region_to_pixels(spec.regions[CAMERA], src_w, src_h)
    scr_px = region_to_pixels(spec.regions[SCREEN], src_w, src_h)
    return [
        "[0:v]split=2[cam][scr]",
        f"[cam]{_cover(cam_px, OUTPUT_WIDTH, camera_h)}[camv]",
        f"[scr]{_cover(scr_px, OUTPUT_WIDTH, screen_h)}[scrv]",
        "[camv][scrv]vstack=inputs=2[vout]",
    ]


def _graph_pip(spec: RenderSpec, src_w: int, src_h: int) -> list[str]:
    scr_px = region_to_pixels(spec.regions[SCREEN], src_w, src_h)
    cam_px = region_to_pixels(spec.regions[CAMERA], src_w, src_h)
    x, y = _PIP_POSITIONS[spec.pip_corner]
    return [
        "[0:v]split=2[scr][cam]",
        f"[scr]{_cover(scr_px, OUTPUT_WIDTH, OUTPUT_HEIGHT)}[scrv]",
        f"[cam]{_crop_expr(cam_px)},scale={PIP_WIDTH}:-2,setsar=1[camv]",
        f"[scrv][camv]overlay={x}:{y}[vout]",
    ]


_GRAPH_BUILDERS = {
    Layout.original: _graph_original,
    Layout.crop: _graph_crop,
    Layout.fill: _graph_fill,
    Layout.split: _graph_split,
    Layout.pip: _graph_pip,
}


def _escape_filter_path(path: Path) -> str:
    """Quote a filename for use inside a filtergraph argument.

    The path is worker-generated (tempdir), never user input; quoting guards
    against filtergraph metacharacters in temp prefixes, not against attack.
    """
    escaped = str(path).replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def build_filtergraph(
    spec: RenderSpec,
    src_w: int,
    src_h: int,
    ass_path: Path | None = None,
    title_path: Path | None = None,
) -> tuple[str, str]:
    """Return (filter_complex string, output pad label). The title is drawn
    after the captions so it stays on top where they meet."""
    chains = _GRAPH_BUILDERS[spec.layout](spec, src_w, src_h)
    label = "vout"
    for path, next_label in ((ass_path, "vcap"), (title_path, "vtitle")):
        if path is not None:
            chains.append(f"[{label}]ass=filename={_escape_filter_path(path)}[{next_label}]")
            label = next_label
    return ";".join(chains), label


def build_render_command(
    source: Path,
    output: Path,
    spec: RenderSpec,
    src_w: int,
    src_h: int,
    ass_path: Path | None = None,
    title_path: Path | None = None,
) -> list[str]:
    """Full ffmpeg argv: source clip -> rendered H.264/AAC faststart MP4."""
    graph, label = build_filtergraph(spec, src_w, src_h, ass_path, title_path)
    return [
        "ffmpeg",
        "-y",
        "-i", str(source),
        "-filter_complex", graph,
        "-map", f"[{label}]",
        "-map", "0:a?",  # keep source audio; tolerate audio-less sources
        "-c:v", "libx264",
        "-preset", VIDEO_PRESET,
        "-crf", VIDEO_CRF,
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-b:a", AUDIO_BITRATE,
        "-movflags", "+faststart",
        str(output),
    ]

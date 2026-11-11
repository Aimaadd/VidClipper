"""Shared render-spec contract for rendered clips: vertical (9:16) layouts,
captions and a title overlay.

This is the single source of truth for the request/DB/worker boundary:
- the API validates incoming ClipCreateRequest.render_spec against it,
- it is stored verbatim on ClipJob.render_spec (JSON),
- the worker reads it back to build the ffmpeg filtergraph and overlays.

A null render_spec means "original passthrough" (16:9 stream-copy path). A
present render_spec always means a re-encode: a vertical layout, or the
`original` layout, which keeps the source frame and only adds a title.

Region coordinates are normalized to [0, 1] relative to the SOURCE video's
width/height, so they are resolution-independent and the frontend can draw
them on a preview frame of any size.
"""

import enum

from pydantic import BaseModel, Field, field_validator, model_validator

# Output canvas. 1080x1920 is the standard TikTok/Reels/Shorts vertical frame.
OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920


class Layout(str, enum.Enum):
    # keep the source frame as-is; only overlays (the title) are rendered
    original = "original"
    # facecam on top, gameplay below (classic Twitch vertical)
    split = "split"
    # gameplay fills the frame, facecam as a picture-in-picture overlay
    pip = "pip"
    # single source centered, a blurred scaled copy fills the top/bottom
    fill = "fill"
    # single source scaled to fill 9:16, user positions the crop
    crop = "crop"


class CaptionPreset(str, enum.Enum):
    bold_center = "bold_center"
    karaoke_bottom = "karaoke_bottom"
    minimal_bottom = "minimal_bottom"


# Region keys used per layout.
SCREEN = "screen"  # gameplay / main content
CAMERA = "camera"  # facecam / webcam

_REQUIRED_REGIONS: dict[Layout, tuple[str, ...]] = {
    Layout.original: (),
    Layout.split: (SCREEN, CAMERA),
    Layout.pip: (SCREEN, CAMERA),
    Layout.fill: (SCREEN,),
    Layout.crop: (SCREEN,),
}


class Region(BaseModel):
    """A crop rectangle in normalized source coordinates."""

    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)
    w: float = Field(gt=0, le=1, allow_inf_nan=False)
    h: float = Field(gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def _within_bounds(self) -> "Region":
        if self.x + self.w > 1.0001 or self.y + self.h > 1.0001:
            raise ValueError("region extends beyond the source frame")
        return self


class CaptionSpec(BaseModel):
    enabled: bool = False
    preset: CaptionPreset = CaptionPreset.bold_center


class TitlePosition(str, enum.Enum):
    top = "top"
    center = "center"
    bottom = "bottom"


TITLE_MAX_CHARS = 100
TITLE_MAX_LINES = 3


class TitleSpec(BaseModel):
    """Text burned over the whole clip."""

    text: str = Field(max_length=TITLE_MAX_CHARS)
    position: TitlePosition = TitlePosition.top

    @field_validator("text")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        lines = [" ".join(line.split()) for line in value.splitlines()]
        lines = [line for line in lines if line]
        if not lines:
            raise ValueError("title text is empty")
        if len(lines) > TITLE_MAX_LINES:
            raise ValueError(f"title is limited to {TITLE_MAX_LINES} lines")
        return "\n".join(lines)


class RenderSpec(BaseModel):
    """Render configuration. Presence implies a re-encode."""

    layout: Layout
    regions: dict[str, Region] = Field(default_factory=dict)
    captions: CaptionSpec = Field(default_factory=CaptionSpec)
    title: TitleSpec | None = None

    @model_validator(mode="after")
    def _regions_match_layout(self) -> "RenderSpec":
        required = _REQUIRED_REGIONS[self.layout]
        missing = [k for k in required if k not in self.regions]
        if missing:
            raise ValueError(
                f"layout '{self.layout.value}' requires region(s): {', '.join(missing)}"
            )
        return self

    @model_validator(mode="after")
    def _original_needs_an_overlay(self) -> "RenderSpec":
        # Captions are styled for the 9:16 canvas; an original-layout render
        # exists only to add a title (otherwise send no render_spec at all).
        if self.layout == Layout.original:
            if self.captions.enabled:
                raise ValueError("captions require a vertical layout")
            if self.title is None:
                raise ValueError("the original layout requires a title")
        return self

    @property
    def is_vertical(self) -> bool:
        return self.layout != Layout.original

    @property
    def pip_corner(self) -> str:
        return "top-left"

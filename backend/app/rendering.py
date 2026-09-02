"""Shared render-spec contract for vertical (9:16) clips with captions.

This is the single source of truth for the request/DB/worker boundary:
- the API validates incoming ClipCreateRequest.render_spec against it,
- it is stored verbatim on ClipJob.render_spec (JSON),
- the worker reads it back to build the ffmpeg filtergraph and captions.

A null render_spec means "original passthrough" (16:9 stream-copy path,
the pre-existing behavior). A present render_spec always means a vertical
re-encode.

Region coordinates are normalized to [0, 1] relative to the SOURCE video's
width/height, so they are resolution-independent and the frontend can draw
them on a preview frame of any size.
"""

import enum

from pydantic import BaseModel, Field, model_validator

# Output canvas. 1080x1920 is the standard TikTok/Reels/Shorts vertical frame.
OUTPUT_WIDTH = 1080
OUTPUT_HEIGHT = 1920


class Layout(str, enum.Enum):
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


class RenderSpec(BaseModel):
    """Vertical render configuration. Presence implies a 9:16 re-encode."""

    layout: Layout
    regions: dict[str, Region] = Field(default_factory=dict)
    captions: CaptionSpec = Field(default_factory=CaptionSpec)

    @model_validator(mode="after")
    def _regions_match_layout(self) -> "RenderSpec":
        required = _REQUIRED_REGIONS[self.layout]
        missing = [k for k in required if k not in self.regions]
        if missing:
            raise ValueError(
                f"layout '{self.layout.value}' requires region(s): {', '.join(missing)}"
            )
        return self

    @property
    def pip_corner(self) -> str:
        return "top-left"

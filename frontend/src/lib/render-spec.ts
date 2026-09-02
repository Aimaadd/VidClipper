/**
 * Client-side mirror of the vertical render contract in
 * backend/app/rendering.py. Keep the two in sync: layouts, caption presets,
 * required regions per layout and the normalized-[0,1] coordinate space are
 * defined by the backend.
 *
 * Everything here is pure math/state — no React, no DOM — so it is unit
 * testable and the drag component stays thin.
 */

export type VerticalLayout = "split" | "pip" | "fill" | "crop";
export type CaptionPreset = "bold_center" | "karaoke_bottom" | "minimal_bottom";
export type RegionKey = "screen" | "camera";

/** A crop rectangle in coordinates normalized to the source frame. */
export interface Region {
  x: number;
  y: number;
  w: number;
  h: number;
}

export type Regions = Partial<Record<RegionKey, Region>>;

/** Payload sent to the API as `render_spec`. Present = vertical re-encode. */
export interface RenderSpec {
  layout: VerticalLayout;
  regions: Regions;
  captions: {
    enabled: boolean;
    preset: CaptionPreset;
  };
}

/** Mirrors _REQUIRED_REGIONS in backend/app/rendering.py. */
export const REQUIRED_REGIONS: Record<VerticalLayout, readonly RegionKey[]> = {
  split: ["screen", "camera"],
  pip: ["screen", "camera"],
  fill: ["screen"],
  crop: ["screen"],
};

/** Smallest normalized width/height a region may be resized to. */
export const MIN_REGION_SIZE = 0.05;

export const LAYOUT_OPTIONS: readonly {
  value: VerticalLayout;
  label: string;
  description: string;
}[] = [
  { value: "split", label: "Split", description: "Facecam top, gameplay below" },
  { value: "pip", label: "PiP", description: "Facecam overlaid on gameplay" },
  { value: "fill", label: "Fill", description: "Blurred background fills the frame" },
  { value: "crop", label: "Crop", description: "One crop fills the frame" },
];

export const CAPTION_PRESET_OPTIONS: readonly {
  value: CaptionPreset;
  label: string;
}[] = [
  { value: "bold_center", label: "Bold Center" },
  { value: "karaoke_bottom", label: "Karaoke" },
  { value: "minimal_bottom", label: "Minimal" },
];

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), hi);

/** Round to 4 decimals so specs serialize cleanly and stay within bounds. */
function round4(v: number): number {
  return Math.round(v * 10000) / 10000;
}

export function roundRegion(r: Region): Region {
  return { x: round4(r.x), y: round4(r.y), w: round4(r.w), h: round4(r.h) };
}

/** Force a region to be at least MIN_REGION_SIZE and fully inside the frame. */
export function clampRegion(r: Region): Region {
  const w = clamp(r.w, MIN_REGION_SIZE, 1);
  const h = clamp(r.h, MIN_REGION_SIZE, 1);
  return {
    x: clamp(r.x, 0, 1 - w),
    y: clamp(r.y, 0, 1 - h),
    w,
    h,
  };
}

/** Translate a region by a normalized delta, keeping it inside the frame. */
export function moveRegion(r: Region, dx: number, dy: number): Region {
  return {
    ...r,
    x: clamp(r.x + dx, 0, 1 - r.w),
    y: clamp(r.y + dy, 0, 1 - r.h),
  };
}

export type ResizeCorner = "nw" | "ne" | "sw" | "se";

/**
 * Move one corner of a region by a normalized delta. The opposite corner is
 * fixed; the moved edges are clamped to the frame and to MIN_REGION_SIZE.
 */
export function resizeRegion(
  r: Region,
  corner: ResizeCorner,
  dx: number,
  dy: number,
): Region {
  let x1 = r.x;
  let y1 = r.y;
  let x2 = r.x + r.w;
  let y2 = r.y + r.h;

  if (corner === "nw" || corner === "sw") {
    x1 = clamp(x1 + dx, 0, x2 - MIN_REGION_SIZE);
  } else {
    x2 = clamp(x2 + dx, x1 + MIN_REGION_SIZE, 1);
  }
  if (corner === "nw" || corner === "ne") {
    y1 = clamp(y1 + dy, 0, y2 - MIN_REGION_SIZE);
  } else {
    y2 = clamp(y2 + dy, y1 + MIN_REGION_SIZE, 1);
  }

  return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
}

export interface PixelBox {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** Normalized region -> pixel box inside a rendered frame of the given size. */
export function regionToPixels(
  r: Region,
  frameWidth: number,
  frameHeight: number,
): PixelBox {
  return {
    left: r.x * frameWidth,
    top: r.y * frameHeight,
    width: r.w * frameWidth,
    height: r.h * frameHeight,
  };
}

/** Pixel box inside a rendered frame -> clamped normalized region. */
export function regionFromPixels(
  box: PixelBox,
  frameWidth: number,
  frameHeight: number,
): Region {
  return clampRegion({
    x: box.left / frameWidth,
    y: box.top / frameHeight,
    w: box.width / frameWidth,
    h: box.height / frameHeight,
  });
}

/** Default camera crop: bottom-left corner, where facecams usually sit. */
const DEFAULT_CAMERA: Region = { x: 0.02, y: 0.6, w: 0.25, h: 0.35 };
const FULL_FRAME: Region = { x: 0, y: 0, w: 1, h: 1 };

/** Sensible starting regions for a layout. */
export function defaultRegions(layout: VerticalLayout): Regions {
  const regions: Regions = { screen: { ...FULL_FRAME } };
  if (REQUIRED_REGIONS[layout].includes("camera")) {
    regions.camera = { ...DEFAULT_CAMERA };
  }
  return regions;
}

/**
 * Regions to use after switching layouts: keep boxes the user already
 * positioned (including ones the new layout doesn't need, so switching back
 * is lossless) and add defaults for newly required ones.
 */
export function regionsForLayout(
  layout: VerticalLayout,
  existing: Regions,
): Regions {
  const next: Regions = { ...existing };
  for (const key of REQUIRED_REGIONS[layout]) {
    if (!next[key]) next[key] = { ...defaultRegions(layout)[key]! };
  }
  return next;
}

/** True when the region is inside the frame with positive size. */
export function isRegionValid(r: Region): boolean {
  return (
    r.x >= 0 &&
    r.y >= 0 &&
    r.w > 0 &&
    r.h > 0 &&
    r.x + r.w <= 1.0001 &&
    r.y + r.h <= 1.0001
  );
}

/** Required regions the layout is still missing or that are invalid. */
export function missingRegions(
  layout: VerticalLayout,
  regions: Regions,
): RegionKey[] {
  return REQUIRED_REGIONS[layout].filter((key) => {
    const r = regions[key];
    return !r || !isRegionValid(r);
  });
}

/** Everything the Output section needs to remember between renders. */
export interface OutputState {
  mode: "original" | "vertical";
  layout: VerticalLayout;
  regions: Regions;
  captionsEnabled: boolean;
  captionPreset: CaptionPreset;
}

export function defaultOutputState(): OutputState {
  return {
    mode: "original",
    layout: "split",
    regions: defaultRegions("split"),
    captionsEnabled: true,
    captionPreset: "bold_center",
  };
}

/** Mirrors the backend validator: can this state be submitted? */
export function isOutputReady(state: OutputState): boolean {
  if (state.mode === "original") return true;
  return missingRegions(state.layout, state.regions).length === 0;
}

/**
 * Build the render_spec payload, or null for the original 16:9 path (or when
 * a required region is missing — gate submission with isOutputReady first).
 * Only the regions the layout requires are sent.
 */
export function renderSpecFromState(state: OutputState): RenderSpec | null {
  if (state.mode === "original") return null;
  if (!isOutputReady(state)) return null;

  const regions: Regions = {};
  for (const key of REQUIRED_REGIONS[state.layout]) {
    regions[key] = roundRegion(state.regions[key]!);
  }
  return {
    layout: state.layout,
    regions,
    captions: {
      enabled: state.captionsEnabled,
      preset: state.captionPreset,
    },
  };
}

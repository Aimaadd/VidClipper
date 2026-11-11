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
/** `original` keeps the source frame; it is only sent to carry a title. */
export type RenderLayout = VerticalLayout | "original";
export type TitlePosition = "top" | "center" | "bottom";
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

export interface TitleSpec {
  text: string;
  position: TitlePosition;
}

/** Payload sent to the API as `render_spec`. Present = re-encode. */
export interface RenderSpec {
  layout: RenderLayout;
  regions: Regions;
  captions: {
    enabled: boolean;
    preset: CaptionPreset;
  };
  title?: TitleSpec;
}

/** Mirrors TITLE_MAX_CHARS / TITLE_MAX_LINES in backend/app/rendering.py. */
export const TITLE_MAX_CHARS = 100;
export const TITLE_MAX_LINES = 3;

/**
 * Title sizing as fractions of the output frame, mirrored from
 * backend/worker/title.py so the preview matches the render.
 */
export const TITLE_FONT_SIZE_RATIO = 0.066;
export const TITLE_VERTICAL_MARGIN_RATIO = 0.07;
export const TITLE_SIDE_MARGIN_RATIO = 0.06;
export const TITLE_BOX_PADDING_RATIO = 0.3;

export const TITLE_POSITION_OPTIONS: readonly {
  value: TitlePosition;
  label: string;
}[] = [
  { value: "top", label: "Top" },
  { value: "center", label: "Center" },
  { value: "bottom", label: "Bottom" },
];

/** The title as the backend will store it: whitespace collapsed, blank lines
 * dropped. Null when there is nothing to show. */
export function normalizeTitle(text: string): string | null {
  const lines = text
    .split("\n")
    .map((line) => line.split(/\s+/).filter(Boolean).join(" "))
    .filter(Boolean);
  return lines.length > 0 ? lines.join("\n") : null;
}

export function isTitleValid(text: string): boolean {
  const normalized = normalizeTitle(text);
  if (normalized === null) return true; // no title is fine
  return (
    normalized.length <= TITLE_MAX_CHARS &&
    normalized.split("\n").length <= TITLE_MAX_LINES
  );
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

// --- Output geometry, mirrored from backend/worker/render.py -----------------

export const OUTPUT_WIDTH = 1080;
export const OUTPUT_HEIGHT = 1920;
/** Fraction of the output height given to the camera slot in split layout. */
export const SPLIT_CAMERA_RATIO = 0.33;
/** PiP overlay width and margin from the frame edges, in output pixels. */
export const PIP_WIDTH = 420;
export const PIP_MARGIN = 40;
/**
 * The editor frame is a 16:9 box and the source frame is stretched to fill it
 * (object-fill), so normalized [0,1] coordinates map linearly onto the source
 * and a region's source-pixel crop aspect equals its on-screen aspect.
 */
export const EDITOR_FRAME_ASPECT = 16 / 9;

/** (cameraH, screenH) for split layout: even pixels summing to 1920. */
export function splitSlotHeights(): [number, number] {
  let cameraH = Math.floor(OUTPUT_HEIGHT * SPLIT_CAMERA_RATIO);
  cameraH -= cameraH % 2;
  return [cameraH, OUTPUT_HEIGHT - cameraH];
}

/**
 * Normalized w/h a region must keep so its crop exactly fills its output slot
 * (the worker scale-COVERS each region, silently center-cropping mismatches).
 * Null when the slot preserves the region's own aspect, so any shape is fine:
 * fill fits the region inside a blurred pad, and the pip camera is scaled to
 * a fixed width with height following.
 *
 * A slot of pixel ratio R needs a source crop of ratio R; under the 16:9
 * editor model that is a normalized box of w/h = R / (16/9).
 */
export function regionAspect(
  layout: VerticalLayout,
  key: RegionKey,
): number | null {
  let slotRatio: number | null = null;
  if (key === "screen") {
    if (layout === "crop" || layout === "pip") {
      slotRatio = OUTPUT_WIDTH / OUTPUT_HEIGHT;
    } else if (layout === "split") {
      slotRatio = OUTPUT_WIDTH / splitSlotHeights()[1];
    }
  } else if (key === "camera" && layout === "split") {
    slotRatio = OUTPUT_WIDTH / splitSlotHeights()[0];
  }
  return slotRatio === null ? null : slotRatio / EDITOR_FRAME_ASPECT;
}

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
 *
 * With an `aspect` (normalized w/h, from regionAspect) the box keeps exactly
 * that ratio: the dominant axis of the delta drives the size and the other
 * axis follows. Frame and minimum-size clamps shrink/grow both axes together
 * so the ratio is never violated.
 */
export function resizeRegion(
  r: Region,
  corner: ResizeCorner,
  dx: number,
  dy: number,
  aspect?: number | null,
): Region {
  if (aspect != null) return resizeRegionWithAspect(r, corner, dx, dy, aspect);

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

function resizeRegionWithAspect(
  r: Region,
  corner: ResizeCorner,
  dx: number,
  dy: number,
  aspect: number,
): Region {
  const east = corner === "ne" || corner === "se";
  const south = corner === "sw" || corner === "se";
  // The corner opposite the dragged one stays fixed.
  const ax = east ? r.x : r.x + r.w;
  const ay = south ? r.y : r.y + r.h;
  // Where the dragged corner wants to go.
  const mx = (east ? r.x + r.w : r.x) + dx;
  const my = (south ? r.y + r.h : r.y) + dy;

  // Candidate widths from each axis (negative = pointer crossed the anchor).
  const wFromX = Math.max(east ? mx - ax : ax - mx, 0);
  const wFromY = Math.max(south ? my - ay : ay - my, 0) * aspect;
  // The dominant delta drives, so single-axis gestures (Shift+arrow) can
  // shrink as well as grow.
  let w = Math.abs(dx) >= Math.abs(dy) * aspect ? wFromX : wFromY;

  // Frame bounds win over minimum size; both preserve the ratio.
  const minW = Math.max(MIN_REGION_SIZE, MIN_REGION_SIZE * aspect);
  const spaceX = east ? 1 - ax : ax;
  const spaceY = south ? 1 - ay : ay;
  const maxW = Math.max(Math.min(spaceX, spaceY * aspect), 0);
  w = clamp(w, minW, maxW);
  const h = w / aspect;

  return {
    x: east ? ax : ax - w,
    y: south ? ay : ay - h,
    w,
    h,
  };
}

/**
 * Force a region to the given w/h ratio: keep its center and (roughly) its
 * height, scale uniformly to fit the frame and MIN_REGION_SIZE, then pull the
 * box back inside the frame. The ratio is exact in the result.
 */
export function snapRegionToAspect(r: Region, aspect: number): Region {
  let h = Math.max(r.h, MIN_REGION_SIZE);
  let w = h * aspect;
  // Uniform scaling keeps the ratio exact through both clamps.
  const shrink = Math.min(1 / w, 1 / h, 1);
  w *= shrink;
  h *= shrink;
  const grow = Math.max(MIN_REGION_SIZE / w, MIN_REGION_SIZE / h, 1);
  w *= grow;
  h *= grow;

  const cx = r.x + r.w / 2;
  const cy = r.y + r.h / 2;
  return {
    x: clamp(cx - w / 2, 0, 1 - w),
    y: clamp(cy - h / 2, 0, 1 - h),
    w,
    h,
  };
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

/** Margin the default split camera keeps from the frame corner. */
const CORNER_MARGIN = 0.02;

/** Sensible starting regions for a layout; locked slots get exact aspects. */
export function defaultRegions(layout: VerticalLayout): Regions {
  const regions: Regions = {};

  const screenAspect = regionAspect(layout, "screen");
  regions.screen =
    screenAspect === null
      ? { ...FULL_FRAME }
      : // Full height, centered — the tallest crop that fills the slot.
        { x: (1 - screenAspect) / 2, y: 0, w: screenAspect, h: 1 };

  if (REQUIRED_REGIONS[layout].includes("camera")) {
    const cameraAspect = regionAspect(layout, "camera");
    if (cameraAspect === null) {
      regions.camera = { ...DEFAULT_CAMERA };
    } else {
      // Aspect-correct box in the bottom-left corner, like DEFAULT_CAMERA.
      const w = 0.4;
      const h = w / cameraAspect;
      regions.camera = { x: CORNER_MARGIN, y: 1 - CORNER_MARGIN - h, w, h };
    }
  }
  return regions;
}

/** True when the region's w/h already matches the aspect within rounding. */
function matchesAspect(r: Region, aspect: number): boolean {
  // round4 perturbs w and h by at most 5e-5 each; 1e-3 comfortably covers
  // serialization noise while still catching genuinely free-form boxes.
  return Math.abs(r.w - r.h * aspect) <= 1e-3;
}

/**
 * Regions to use after switching layouts: keep boxes the user already
 * positioned (including ones the new layout doesn't need, so switching back
 * is lossless), add defaults for newly required ones, and snap boxes that
 * violate the new layout's locked aspect (keep center, fit within bounds).
 */
export function regionsForLayout(
  layout: VerticalLayout,
  existing: Regions,
): Regions {
  const next: Regions = { ...existing };
  for (const key of REQUIRED_REGIONS[layout]) {
    const current = next[key];
    const aspect = regionAspect(layout, key);
    if (!current) {
      next[key] = { ...defaultRegions(layout)[key]! };
    } else if (aspect !== null && !matchesAspect(current, aspect)) {
      next[key] = snapRegionToAspect(current, aspect);
    }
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
  titleText: string;
  titlePosition: TitlePosition;
}

export function defaultOutputState(): OutputState {
  return {
    mode: "original",
    layout: "split",
    regions: defaultRegions("split"),
    captionsEnabled: true,
    captionPreset: "bold_center",
    titleText: "",
    titlePosition: "top",
  };
}

/** Mirrors the backend validator: can this state be submitted? */
export function isOutputReady(state: OutputState): boolean {
  if (!isTitleValid(state.titleText)) return false;
  if (state.mode === "original") return true;
  return missingRegions(state.layout, state.regions).length === 0;
}

function titleFromState(state: OutputState): TitleSpec | undefined {
  const text = normalizeTitle(state.titleText);
  return text === null ? undefined : { text, position: state.titlePosition };
}

/**
 * Build the render_spec payload, or null for the untouched original path
 * (stream copy) or when the state isn't submittable — gate submission with
 * isOutputReady first. A titled original clip is sent as the `original`
 * layout. Only the regions the layout requires are sent.
 */
export function renderSpecFromState(state: OutputState): RenderSpec | null {
  if (!isOutputReady(state)) return null;
  const title = titleFromState(state);
  if (state.mode === "original") {
    if (!title) return null;
    return {
      layout: "original",
      regions: {},
      captions: { enabled: false, preset: state.captionPreset },
      title,
    };
  }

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
    ...(title ? { title } : {}),
  };
}

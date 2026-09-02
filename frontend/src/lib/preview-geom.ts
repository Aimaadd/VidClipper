/**
 * Pure geometry for the live 9:16 layout preview: which rectangles of the
 * output canvas each region fills (mirroring the filtergraphs in
 * backend/worker/render.py) and how to position the full preview-frame image
 * inside a slot so exactly the chosen region shows.
 *
 * All rects are in output pixels (1080x1920); the component converts them to
 * CSS percentages. No React, no DOM — unit testable.
 */

import {
  EDITOR_FRAME_ASPECT,
  OUTPUT_HEIGHT,
  OUTPUT_WIDTH,
  PIP_MARGIN,
  PIP_WIDTH,
  splitSlotHeights,
  type Region,
  type RegionKey,
  type Regions,
  type VerticalLayout,
} from "@/lib/render-spec";

/** Rectangle in output pixels, origin at the canvas top-left. */
export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export type FitMode = "stretch" | "cover" | "contain";

export interface PreviewSlot {
  /** Unique per layout — fill shows the screen region twice (bg + fg). */
  id: string;
  key: RegionKey;
  rect: Rect;
  fit: FitMode;
  /** Blurred decorative copy (fill background). */
  blur: boolean;
}

/**
 * Aspect (w/h) of the region's source-pixel crop. The editor treats the
 * source as 16:9 stretched to fill, so on-screen aspect == crop aspect.
 */
export function regionSourceAspect(r: Region): number {
  return (r.w / r.h) * EDITOR_FRAME_ASPECT;
}

const FULL_CANVAS: Rect = {
  left: 0,
  top: 0,
  width: OUTPUT_WIDTH,
  height: OUTPUT_HEIGHT,
};

/**
 * Slots to composite for a layout, in paint order (later entries on top).
 * Mirrors backend/worker/render.py: crop covers the canvas; split stacks the
 * camera slot on the screen slot; pip overlays a fixed-width camera at the
 * top-left; fill layers a fit-inside copy over a blurred cover copy.
 */
export function previewSlots(
  layout: VerticalLayout,
  regions: Regions,
): PreviewSlot[] {
  if (layout === "crop") {
    return [
      { id: "screen", key: "screen", rect: FULL_CANVAS, fit: "cover", blur: false },
    ];
  }

  if (layout === "split") {
    const [cameraH, screenH] = splitSlotHeights();
    return [
      {
        id: "camera",
        key: "camera",
        rect: { left: 0, top: 0, width: OUTPUT_WIDTH, height: cameraH },
        fit: "cover",
        blur: false,
      },
      {
        id: "screen",
        key: "screen",
        rect: { left: 0, top: cameraH, width: OUTPUT_WIDTH, height: screenH },
        fit: "cover",
        blur: false,
      },
    ];
  }

  if (layout === "pip") {
    const slots: PreviewSlot[] = [
      { id: "screen", key: "screen", rect: FULL_CANVAS, fit: "cover", blur: false },
    ];
    const camera = regions.camera;
    if (camera) {
      // Worker scales the camera crop to PIP_WIDTH preserving its aspect.
      slots.push({
        id: "camera",
        key: "camera",
        rect: {
          left: PIP_MARGIN,
          top: PIP_MARGIN,
          width: PIP_WIDTH,
          height: PIP_WIDTH / regionSourceAspect(camera),
        },
        fit: "cover",
        blur: false,
      });
    }
    return slots;
  }

  // fill
  const slots: PreviewSlot[] = [
    { id: "background", key: "screen", rect: FULL_CANVAS, fit: "cover", blur: true },
  ];
  const screen = regions.screen;
  if (screen) {
    // Foreground fits INSIDE the canvas at the region's own aspect, centered.
    const a = regionSourceAspect(screen);
    const width = Math.min(OUTPUT_WIDTH, OUTPUT_HEIGHT * a);
    const height = width / a;
    slots.push({
      id: "foreground",
      key: "screen",
      rect: {
        left: (OUTPUT_WIDTH - width) / 2,
        top: (OUTPUT_HEIGHT - height) / 2,
        width,
        height,
      },
      fit: "cover",
      blur: false,
    });
  }
  return slots;
}

/**
 * Position of the FULL preview-frame image inside an overflow-hidden slot so
 * that the given region shows. Same pixel units as the slot; left/top are
 * relative to the slot's origin (negative pulls the image up/left).
 *
 * - stretch: region exactly fills the slot (distorts if aspects differ).
 * - cover:   uniform scale, region center-cropped to the slot (render.py's
 *            _cover). Equal to stretch — hence distortion-free — whenever the
 *            region's aspect matches the slot's.
 * - contain: uniform scale, region letterboxed inside the slot.
 */
export function regionImagePlacement(
  region: Region,
  slotW: number,
  slotH: number,
  fit: FitMode = "stretch",
): Rect {
  let displayW = slotW;
  let displayH = slotH;
  if (fit !== "stretch") {
    const a = regionSourceAspect(region);
    if (fit === "cover") {
      displayW = Math.max(slotW, slotH * a);
      displayH = Math.max(slotH, slotW / a);
    } else {
      displayW = Math.min(slotW, slotH * a);
      displayH = Math.min(slotH, slotW / a);
    }
  }
  const width = displayW / region.w;
  const height = displayH / region.h;
  return {
    width,
    height,
    left: (slotW - displayW) / 2 - region.x * width,
    top: (slotH - displayH) / 2 - region.y * height,
  };
}

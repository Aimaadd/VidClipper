import { describe, expect, it } from "vitest";

import {
  previewSlots,
  regionImagePlacement,
  regionSourceAspect,
} from "@/lib/preview-geom";
import {
  EDITOR_FRAME_ASPECT,
  OUTPUT_HEIGHT,
  OUTPUT_WIDTH,
  PIP_MARGIN,
  PIP_WIDTH,
  defaultRegions,
  regionAspect,
  splitSlotHeights,
  type Region,
} from "@/lib/render-spec";

const FULL: Region = { x: 0, y: 0, w: 1, h: 1 };

describe("regionSourceAspect", () => {
  it("maps a normalized box to its source crop aspect via the 16:9 model", () => {
    expect(regionSourceAspect(FULL)).toBeCloseTo(16 / 9, 10);
    expect(regionSourceAspect({ x: 0, y: 0, w: 0.5, h: 1 })).toBeCloseTo(8 / 9, 10);
  });

  it("gives a locked region exactly its slot's pixel ratio", () => {
    const aspect = regionAspect("split", "camera")!;
    const region: Region = { x: 0, y: 0, w: aspect * 0.5, h: 0.5 };
    const [cameraH] = splitSlotHeights();
    expect(regionSourceAspect(region)).toBeCloseTo(OUTPUT_WIDTH / cameraH, 10);
  });
});

describe("previewSlots", () => {
  it("crop: one slot covering the whole canvas", () => {
    const slots = previewSlots("crop", { screen: FULL });
    expect(slots).toHaveLength(1);
    expect(slots[0]).toMatchObject({
      key: "screen",
      fit: "cover",
      blur: false,
      rect: { left: 0, top: 0, width: OUTPUT_WIDTH, height: OUTPUT_HEIGHT },
    });
  });

  it("split: camera on top, screen below, exactly tiling the canvas", () => {
    const [cameraH, screenH] = splitSlotHeights();
    const [camera, screen] = previewSlots("split", defaultRegions("split"));
    expect(camera.key).toBe("camera");
    expect(camera.rect).toEqual({
      left: 0,
      top: 0,
      width: OUTPUT_WIDTH,
      height: cameraH,
    });
    expect(screen.key).toBe("screen");
    expect(screen.rect).toEqual({
      left: 0,
      top: cameraH,
      width: OUTPUT_WIDTH,
      height: screenH,
    });
    expect(camera.rect.height + screen.rect.height).toBe(OUTPUT_HEIGHT);
  });

  it("pip: full screen slot plus a fixed-width top-left camera overlay", () => {
    const camera: Region = { x: 0.02, y: 0.6, w: 0.25, h: 0.35 };
    const [screen, pip] = previewSlots("pip", { screen: FULL, camera });
    expect(screen.rect.width).toBe(OUTPUT_WIDTH);
    expect(screen.rect.height).toBe(OUTPUT_HEIGHT);
    expect(pip.key).toBe("camera");
    expect(pip.rect.left).toBe(PIP_MARGIN);
    expect(pip.rect.top).toBe(PIP_MARGIN);
    expect(pip.rect.width).toBe(PIP_WIDTH);
    // Height follows the camera crop's own aspect, like scale=420:-2.
    expect(pip.rect.height).toBeCloseTo(PIP_WIDTH / regionSourceAspect(camera), 8);
  });

  it("pip: omits the overlay while the camera region is missing", () => {
    const slots = previewSlots("pip", { screen: FULL });
    expect(slots).toHaveLength(1);
    expect(slots[0].key).toBe("screen");
  });

  it("fill: blurred cover background under a centered fit-inside copy", () => {
    const [bg, fg] = previewSlots("fill", { screen: FULL });
    expect(bg).toMatchObject({ key: "screen", blur: true, fit: "cover" });
    expect(bg.rect.width).toBe(OUTPUT_WIDTH);
    expect(bg.rect.height).toBe(OUTPUT_HEIGHT);

    // A 16:9 region fits to the canvas width: 1080 x 607.5, centered.
    expect(fg.blur).toBe(false);
    expect(fg.rect.width).toBe(OUTPUT_WIDTH);
    expect(fg.rect.height).toBeCloseTo(OUTPUT_WIDTH / (16 / 9), 8);
    expect(fg.rect.left).toBe(0);
    expect(fg.rect.top).toBeCloseTo((OUTPUT_HEIGHT - fg.rect.height) / 2, 8);
    // The foreground rect keeps the region's own aspect (fit inside).
    expect(fg.rect.width / fg.rect.height).toBeCloseTo(regionSourceAspect(FULL), 8);
  });
});

describe("regionImagePlacement", () => {
  const region: Region = { x: 0.2, y: 0.1, w: 0.4, h: 0.5 };

  it("stretch: sizes the full image so the region exactly fills the slot", () => {
    const p = regionImagePlacement(region, 200, 300, "stretch");
    expect(p.width).toBeCloseTo(200 / 0.4, 10);
    expect(p.height).toBeCloseTo(300 / 0.5, 10);
    expect(p.left).toBeCloseTo(-0.2 * (200 / 0.4), 10);
    expect(p.top).toBeCloseTo(-0.1 * (300 / 0.5), 10);
  });

  it("cover equals stretch when the region matches the slot's aspect", () => {
    // A crop-locked region in its 1080x1920 slot.
    const aspect = regionAspect("crop", "screen")!;
    const locked: Region = { x: 0.3, y: 0, w: aspect, h: 1 };
    const cover = regionImagePlacement(locked, OUTPUT_WIDTH, OUTPUT_HEIGHT, "cover");
    const stretch = regionImagePlacement(
      locked,
      OUTPUT_WIDTH,
      OUTPUT_HEIGHT,
      "stretch",
    );
    expect(cover.width).toBeCloseTo(stretch.width, 6);
    expect(cover.height).toBeCloseTo(stretch.height, 6);
    expect(cover.left).toBeCloseTo(stretch.left, 6);
    expect(cover.top).toBeCloseTo(stretch.top, 6);
  });

  it("cover is always distortion-free (image keeps the 16:9 model aspect)", () => {
    for (const [slotW, slotH] of [
      [OUTPUT_WIDTH, OUTPUT_HEIGHT],
      [1080, 632],
      [420, 200],
    ]) {
      const p = regionImagePlacement(region, slotW, slotH, "cover");
      expect(p.width / p.height).toBeCloseTo(EDITOR_FRAME_ASPECT, 8);
    }
  });

  it("cover fills the slot and center-crops the overflow", () => {
    const p = regionImagePlacement(region, 100, 100, "cover");
    const displayW = p.width * region.w;
    const displayH = p.height * region.h;
    expect(Math.min(displayW, displayH)).toBeGreaterThanOrEqual(100 - 1e-9);
    // The region's display box is centered on the slot.
    expect(p.left + region.x * p.width).toBeCloseTo((100 - displayW) / 2, 8);
    expect(p.top + region.y * p.height).toBeCloseTo((100 - displayH) / 2, 8);
  });

  it("contain letterboxes the region inside the slot without distortion", () => {
    const p = regionImagePlacement(region, 100, 100, "contain");
    const displayW = p.width * region.w;
    const displayH = p.height * region.h;
    expect(Math.max(displayW, displayH)).toBeLessThanOrEqual(100 + 1e-9);
    expect(p.width / p.height).toBeCloseTo(EDITOR_FRAME_ASPECT, 8);
  });
});

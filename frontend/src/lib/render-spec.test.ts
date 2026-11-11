import { describe, expect, it } from "vitest";

import {
  EDITOR_FRAME_ASPECT,
  MIN_REGION_SIZE,
  OUTPUT_HEIGHT,
  OUTPUT_WIDTH,
  REQUIRED_REGIONS,
  clampRegion,
  defaultOutputState,
  defaultRegions,
  isOutputReady,
  isTitleValid,
  isRegionValid,
  missingRegions,
  moveRegion,
  normalizeTitle,
  regionAspect,
  regionFromPixels,
  regionToPixels,
  regionsForLayout,
  renderSpecFromState,
  resizeRegion,
  roundRegion,
  snapRegionToAspect,
  splitSlotHeights,
  type OutputState,
  type Region,
  type VerticalLayout,
} from "@/lib/render-spec";

const LAYOUTS: VerticalLayout[] = ["split", "pip", "fill", "crop"];

/** Per-field comparison with float tolerance (0.1 + 0.2 style artifacts). */
function expectRegionClose(actual: Region, expected: Region) {
  expect(actual.x).toBeCloseTo(expected.x, 10);
  expect(actual.y).toBeCloseTo(expected.y, 10);
  expect(actual.w).toBeCloseTo(expected.w, 10);
  expect(actual.h).toBeCloseTo(expected.h, 10);
}

describe("splitSlotHeights", () => {
  it("mirrors render.py: floor to even, slots sum to the output height", () => {
    const [cameraH, screenH] = splitSlotHeights();
    expect(cameraH).toBe(632); // floor(1920 * 0.33) = 633, made even
    expect(screenH).toBe(1288);
    expect(cameraH + screenH).toBe(OUTPUT_HEIGHT);
    expect(cameraH % 2).toBe(0);
  });
});

describe("regionAspect", () => {
  it("locks full-canvas screen slots (crop, pip) to 9:16", () => {
    const expected = OUTPUT_WIDTH / OUTPUT_HEIGHT / EDITOR_FRAME_ASPECT;
    expect(regionAspect("crop", "screen")).toBeCloseTo(expected, 10);
    expect(regionAspect("pip", "screen")).toBeCloseTo(expected, 10);
    expect(expected).toBeCloseTo(0.31641, 4);
  });

  it("locks the split slots to the rounded slot heights", () => {
    expect(regionAspect("split", "camera")).toBeCloseTo(0.96123, 4);
    expect(regionAspect("split", "screen")).toBeCloseTo(0.47166, 4);
  });

  it("leaves aspect-preserving slots free", () => {
    expect(regionAspect("fill", "screen")).toBeNull();
    expect(regionAspect("pip", "camera")).toBeNull();
    // Regions the layout does not use are free too.
    expect(regionAspect("crop", "camera")).toBeNull();
    expect(regionAspect("fill", "camera")).toBeNull();
  });
});

describe("defaultRegions", () => {
  it.each(LAYOUTS)("provides exactly the regions '%s' requires", (layout) => {
    const regions = defaultRegions(layout);
    expect(Object.keys(regions).sort()).toEqual(
      [...REQUIRED_REGIONS[layout]].sort(),
    );
  });

  it("uses the full frame for the free fill screen region", () => {
    expect(defaultRegions("fill").screen).toEqual({ x: 0, y: 0, w: 1, h: 1 });
  });

  it("starts locked screen regions full-height, centered, aspect-correct", () => {
    for (const layout of ["crop", "pip", "split"] as const) {
      const aspect = regionAspect(layout, "screen")!;
      const screen = defaultRegions(layout).screen!;
      expect(screen.h).toBe(1);
      expect(screen.w).toBeCloseTo(aspect, 10);
      expect(screen.x).toBeCloseTo((1 - aspect) / 2, 10);
      expect(screen.y).toBe(0);
    }
  });

  it("starts the split camera as an aspect-correct corner box", () => {
    const aspect = regionAspect("split", "camera")!;
    const camera = defaultRegions("split").camera!;
    expect(camera.w / camera.h).toBeCloseTo(aspect, 10);
    expect(camera.w).toBeCloseTo(0.4, 10);
  });

  it("keeps the free pip camera as the small corner default", () => {
    expect(defaultRegions("pip").camera).toEqual({
      x: 0.02,
      y: 0.6,
      w: 0.25,
      h: 0.35,
    });
  });

  it("produces valid regions for every layout", () => {
    for (const layout of LAYOUTS) {
      for (const region of Object.values(defaultRegions(layout))) {
        expect(isRegionValid(region)).toBe(true);
      }
    }
  });

  it("places the default camera inside the frame with usable size", () => {
    for (const layout of ["split", "pip"] as const) {
      const camera = defaultRegions(layout).camera!;
      expect(camera.x + camera.w).toBeLessThanOrEqual(1);
      expect(camera.y + camera.h).toBeLessThanOrEqual(1);
      expect(camera.w).toBeGreaterThanOrEqual(MIN_REGION_SIZE);
      expect(camera.h).toBeGreaterThanOrEqual(MIN_REGION_SIZE);
    }
  });
});

describe("clampRegion", () => {
  it("keeps an in-bounds region unchanged", () => {
    const r: Region = { x: 0.1, y: 0.2, w: 0.3, h: 0.4 };
    expect(clampRegion(r)).toEqual(r);
  });

  it("pulls an out-of-bounds region back inside the frame", () => {
    expect(clampRegion({ x: 0.9, y: 0.95, w: 0.3, h: 0.2 })).toEqual({
      x: 0.7,
      y: 0.8,
      w: 0.3,
      h: 0.2,
    });
  });

  it("enforces the minimum size", () => {
    const r = clampRegion({ x: 0.5, y: 0.5, w: 0.001, h: 0 });
    expect(r.w).toBe(MIN_REGION_SIZE);
    expect(r.h).toBe(MIN_REGION_SIZE);
  });

  it("caps oversized regions at the full frame", () => {
    expect(clampRegion({ x: -1, y: -1, w: 5, h: 5 })).toEqual({
      x: 0,
      y: 0,
      w: 1,
      h: 1,
    });
  });
});

describe("moveRegion", () => {
  const r: Region = { x: 0.4, y: 0.4, w: 0.2, h: 0.2 };

  it("translates freely inside the frame", () => {
    expectRegionClose(moveRegion(r, 0.1, -0.1), { x: 0.5, y: 0.3, w: 0.2, h: 0.2 });
  });

  it("stops at the frame edges and preserves size", () => {
    expect(moveRegion(r, 5, 5)).toEqual({ x: 0.8, y: 0.8, w: 0.2, h: 0.2 });
    expect(moveRegion(r, -5, -5)).toEqual({ x: 0, y: 0, w: 0.2, h: 0.2 });
  });
});

describe("resizeRegion", () => {
  const r: Region = { x: 0.2, y: 0.2, w: 0.4, h: 0.4 };

  it("grows from the south-east corner", () => {
    const next = resizeRegion(r, "se", 0.1, 0.2);
    expectRegionClose(next, { x: 0.2, y: 0.2, w: 0.5, h: 0.6 });
  });

  it("moves the north-west corner while pinning the opposite one", () => {
    const next = resizeRegion(r, "nw", -0.1, 0.1);
    expect(next.x).toBeCloseTo(0.1);
    expect(next.y).toBeCloseTo(0.3);
    expect(next.x + next.w).toBeCloseTo(0.6);
    expect(next.y + next.h).toBeCloseTo(0.6);
  });

  it("never shrinks below the minimum size", () => {
    const next = resizeRegion(r, "se", -5, -5);
    expect(next.w).toBeCloseTo(MIN_REGION_SIZE);
    expect(next.h).toBeCloseTo(MIN_REGION_SIZE);
  });

  it("never extends beyond the frame", () => {
    const next = resizeRegion(r, "se", 5, 5);
    expect(next.x + next.w).toBeLessThanOrEqual(1);
    expect(next.y + next.h).toBeLessThanOrEqual(1);
  });

  it("handles the mixed corners", () => {
    const ne = resizeRegion(r, "ne", 0.1, -0.1);
    expectRegionClose(ne, { x: 0.2, y: 0.1, w: 0.5, h: 0.5 });
    const sw = resizeRegion(r, "sw", -0.1, 0.1);
    expect(sw.x).toBeCloseTo(0.1);
    expect(sw.h).toBeCloseTo(0.5);
  });

  it("a null aspect behaves exactly like the free path", () => {
    expect(resizeRegion(r, "se", 0.1, 0.2, null)).toEqual(
      resizeRegion(r, "se", 0.1, 0.2),
    );
  });
});

describe("resizeRegion with a locked aspect", () => {
  const ASPECT = regionAspect("crop", "screen")!; // ≈ 0.3164
  // An aspect-correct starting box away from the edges.
  const r: Region = { x: 0.3, y: 0.2, w: 0.4 * ASPECT, h: 0.4 };
  const corners = ["nw", "ne", "sw", "se"] as const;

  /** The ratio must hold for every result, no matter the gesture. */
  function expectLocked(next: Region) {
    expect(next.w / next.h).toBeCloseTo(ASPECT, 10);
    expect(isRegionValid(next)).toBe(true);
  }

  it.each(corners)("keeps the ratio when dragging '%s'", (corner) => {
    for (const [dx, dy] of [
      [0.1, 0.02],
      [-0.06, 0.1],
      [0.03, -0.08],
      [-0.1, -0.1],
    ]) {
      expectLocked(resizeRegion(r, corner, dx, dy, ASPECT));
    }
  });

  it("anchors the corner opposite the dragged one", () => {
    const se = resizeRegion(r, "se", 0.05, 0.05, ASPECT);
    expect(se.x).toBeCloseTo(r.x, 10);
    expect(se.y).toBeCloseTo(r.y, 10);
    const nw = resizeRegion(r, "nw", -0.05, -0.05, ASPECT);
    expect(nw.x + nw.w).toBeCloseTo(r.x + r.w, 10);
    expect(nw.y + nw.h).toBeCloseTo(r.y + r.h, 10);
  });

  it("recomputes the other axis when a frame bound clips one", () => {
    // Huge drag: the box must stop at the frame without the ratio drifting.
    for (const corner of corners) {
      const next = resizeRegion(r, corner, 5, 5, ASPECT);
      expectLocked(next);
      const opposite = resizeRegion(r, corner, -5, -5, ASPECT);
      expectLocked(opposite);
    }
  });

  it("grows to at most the space available from the anchor", () => {
    const next = resizeRegion(r, "se", 5, 5, ASPECT);
    // Anchor (nw corner) is at y=0.2, so height maxes out at 0.8.
    expect(next.h).toBeCloseTo(1 - r.y, 10);
    expect(next.w).toBeCloseTo((1 - r.y) * ASPECT, 10);
  });

  it("respects the minimum size on both axes", () => {
    const next = resizeRegion(r, "se", -5, -5, ASPECT);
    expectLocked(next);
    expect(next.w).toBeGreaterThanOrEqual(MIN_REGION_SIZE - 1e-12);
    expect(next.h).toBeGreaterThanOrEqual(MIN_REGION_SIZE - 1e-12);
  });

  it("single-axis deltas (Shift+arrow keys) grow and shrink", () => {
    const wider = resizeRegion(r, "se", 0.01, 0, ASPECT);
    expect(wider.w).toBeGreaterThan(r.w);
    expectLocked(wider);

    const narrower = resizeRegion(r, "se", -0.01, 0, ASPECT);
    expect(narrower.w).toBeLessThan(r.w);
    expectLocked(narrower);

    const shorter = resizeRegion(r, "se", 0, -0.01, ASPECT);
    expect(shorter.h).toBeLessThan(r.h);
    expectLocked(shorter);
  });
});

describe("snapRegionToAspect", () => {
  const ASPECT = regionAspect("split", "camera")!; // ≈ 0.9612

  it("keeps the center and produces the exact ratio", () => {
    const r: Region = { x: 0.2, y: 0.3, w: 0.4, h: 0.2 };
    const snapped = snapRegionToAspect(r, ASPECT);
    expect(snapped.w / snapped.h).toBeCloseTo(ASPECT, 10);
    expect(snapped.x + snapped.w / 2).toBeCloseTo(r.x + r.w / 2, 10);
    expect(snapped.y + snapped.h / 2).toBeCloseTo(r.y + r.h / 2, 10);
    expect(isRegionValid(snapped)).toBe(true);
  });

  it("pulls the box back inside the frame when the center is near an edge", () => {
    const snapped = snapRegionToAspect({ x: 0.9, y: 0.85, w: 0.1, h: 0.15 }, ASPECT);
    expect(snapped.w / snapped.h).toBeCloseTo(ASPECT, 10);
    expect(isRegionValid(snapped)).toBe(true);
  });

  it("scales an oversized box down uniformly to fit", () => {
    const snapped = snapRegionToAspect({ x: 0, y: 0, w: 1, h: 1 }, ASPECT);
    expect(snapped.w / snapped.h).toBeCloseTo(ASPECT, 10);
    expect(snapped.h).toBeCloseTo(1, 10);
    expect(isRegionValid(snapped)).toBe(true);
  });

  it("bumps a too-small box up to the minimum size", () => {
    const tiny = snapRegionToAspect(
      { x: 0.5, y: 0.5, w: 0.01, h: 0.01 },
      regionAspect("crop", "screen")!,
    );
    expect(tiny.w).toBeGreaterThanOrEqual(MIN_REGION_SIZE - 1e-12);
    expect(tiny.h).toBeGreaterThanOrEqual(MIN_REGION_SIZE - 1e-12);
    expect(isRegionValid(tiny)).toBe(true);
  });
});

describe("pixel conversion", () => {
  it("round-trips normalized -> pixels -> normalized", () => {
    const r: Region = { x: 0.125, y: 0.25, w: 0.5, h: 0.5 };
    const box = regionToPixels(r, 640, 360);
    expect(box).toEqual({ left: 80, top: 90, width: 320, height: 180 });
    expect(regionFromPixels(box, 640, 360)).toEqual(r);
  });

  it("clamps pixel boxes that fall outside the frame", () => {
    const region = regionFromPixels(
      { left: -50, top: 300, width: 800, height: 200 },
      640,
      360,
    );
    expect(isRegionValid(region)).toBe(true);
    expect(region.x).toBe(0);
    expect(region.y + region.h).toBeLessThanOrEqual(1);
  });
});

describe("regionsForLayout", () => {
  it("adds a default camera when switching to a two-region layout", () => {
    const fromCrop = regionsForLayout("split", {
      screen: { x: 0.1, y: 0.1, w: 0.5, h: 0.5 },
    });
    expect(fromCrop.screen).toBeDefined();
    expect(fromCrop.camera).toBeDefined();
  });

  it("preserves an existing camera when switching to crop and back", () => {
    // pip's camera slot is free, so the box survives the round trip as-is.
    const camera: Region = { x: 0.5, y: 0.5, w: 0.2, h: 0.2 };
    const regions = { screen: { x: 0, y: 0, w: 1, h: 1 }, camera };
    const afterCrop = regionsForLayout("crop", regions);
    expect(afterCrop.camera).toEqual(camera);
    expect(regionsForLayout("pip", afterCrop).camera).toEqual(camera);
  });

  it("snaps a box that violates the new layout's locked aspect", () => {
    const aspect = regionAspect("split", "screen")!;
    const next = regionsForLayout("split", {
      screen: { x: 0.1, y: 0.1, w: 0.5, h: 0.5 },
    });
    expect(next.screen!.w / next.screen!.h).toBeCloseTo(aspect, 10);
    // The snap keeps the box's center.
    expect(next.screen!.x + next.screen!.w / 2).toBeCloseTo(0.35, 10);
    expect(isRegionValid(next.screen!)).toBe(true);
  });

  it("keeps a box that already matches the locked aspect, even round-tripped", () => {
    const aspect = regionAspect("crop", "screen")!;
    const screen: Region = { x: 0.3, y: 0.1, w: round4Region(0.8 * aspect), h: 0.8 };
    const next = regionsForLayout("crop", { screen });
    expect(next.screen).toEqual(screen);
  });

  it("never snaps regions of free slots", () => {
    const screen: Region = { x: 0, y: 0, w: 1, h: 1 };
    const camera: Region = { x: 0.7, y: 0.1, w: 0.2, h: 0.3 };
    expect(regionsForLayout("fill", { screen }).screen).toEqual(screen);
    expect(regionsForLayout("pip", { camera }).camera).toEqual(camera);
  });
});

/** Serialize like roundRegion does, to model payload round-trips. */
function round4Region(v: number): number {
  return Math.round(v * 10000) / 10000;
}

describe("validity gating", () => {
  it("flags missing required regions per layout", () => {
    expect(missingRegions("split", {})).toEqual(["screen", "camera"]);
    expect(
      missingRegions("split", { screen: { x: 0, y: 0, w: 1, h: 1 } }),
    ).toEqual(["camera"]);
    expect(missingRegions("crop", { screen: { x: 0, y: 0, w: 1, h: 1 } })).toEqual(
      [],
    );
  });

  it("treats an out-of-bounds region as missing", () => {
    expect(
      missingRegions("crop", { screen: { x: 0.8, y: 0, w: 0.5, h: 1 } }),
    ).toEqual(["screen"]);
  });

  it("original mode is always ready, even with no regions", () => {
    const state: OutputState = {
      ...defaultOutputState(),
      mode: "original",
      regions: {},
    };
    expect(isOutputReady(state)).toBe(true);
  });

  it("vertical mode is gated on the layout's required regions", () => {
    const state: OutputState = {
      ...defaultOutputState(),
      mode: "vertical",
      layout: "pip",
      regions: { screen: { x: 0, y: 0, w: 1, h: 1 } },
    };
    expect(isOutputReady(state)).toBe(false);
    expect(
      isOutputReady({ ...state, regions: regionsForLayout("pip", state.regions) }),
    ).toBe(true);
  });
});

describe("renderSpecFromState", () => {
  it("returns null for original output (no render_spec sent)", () => {
    expect(renderSpecFromState(defaultOutputState())).toBeNull();
  });

  it("returns null when a required region is missing", () => {
    const state: OutputState = {
      ...defaultOutputState(),
      mode: "vertical",
      layout: "split",
      regions: { screen: { x: 0, y: 0, w: 1, h: 1 } },
    };
    expect(renderSpecFromState(state)).toBeNull();
  });

  it("builds the backend contract shape for a vertical clip", () => {
    const state: OutputState = {
      mode: "vertical",
      layout: "split",
      regions: {
        screen: { x: 0, y: 0, w: 1, h: 1 },
        camera: { x: 0.02, y: 0.6, w: 0.25, h: 0.35 },
      },
      captionsEnabled: true,
      captionPreset: "karaoke_bottom",
      titleText: "",
      titlePosition: "top",
    };
    expect(renderSpecFromState(state)).toEqual({
      layout: "split",
      regions: {
        screen: { x: 0, y: 0, w: 1, h: 1 },
        camera: { x: 0.02, y: 0.6, w: 0.25, h: 0.35 },
      },
      captions: { enabled: true, preset: "karaoke_bottom" },
    });
  });

  it("only sends the regions the layout requires", () => {
    const state: OutputState = {
      ...defaultOutputState(),
      mode: "vertical",
      layout: "crop",
      regions: {
        screen: { x: 0.1, y: 0, w: 0.5, h: 1 },
        // Kept in UI state so switching back to split is lossless, but the
        // crop payload must not include it.
        camera: { x: 0.5, y: 0.5, w: 0.2, h: 0.2 },
      },
    };
    expect(renderSpecFromState(state)?.regions).toEqual({
      screen: { x: 0.1, y: 0, w: 0.5, h: 1 },
    });
  });

  it("rounds coordinates so the payload stays within backend bounds", () => {
    const third = 1 / 3;
    const rounded = roundRegion({ x: third, y: third, w: 2 * third, h: 2 * third });
    expect(rounded).toEqual({ x: 0.3333, y: 0.3333, w: 0.6667, h: 0.6667 });
    // Backend rejects x + w > 1.0001; rounding must not push past it.
    expect(rounded.x + rounded.w).toBeLessThanOrEqual(1.0001);
  });
});

describe("title", () => {
  const vertical: OutputState = {
    ...defaultOutputState(),
    mode: "vertical",
    layout: "fill",
    regions: { screen: { x: 0, y: 0, w: 1, h: 1 } },
  };

  it("normalizes whitespace like the backend", () => {
    expect(normalizeTitle("  Best   play\n\n of the  night ")).toBe("Best play\nof the night");
    expect(normalizeTitle("   \n ")).toBeNull();
  });

  it("an untitled original clip keeps the stream-copy path", () => {
    expect(renderSpecFromState({ ...defaultOutputState(), titleText: "   " })).toBeNull();
  });

  it("a titled original clip is sent as the original layout", () => {
    const spec = renderSpecFromState({
      ...defaultOutputState(),
      titleText: "Big moment",
      titlePosition: "bottom",
    });
    expect(spec).toEqual({
      layout: "original",
      regions: {},
      captions: { enabled: false, preset: "bold_center" },
      title: { text: "Big moment", position: "bottom" },
    });
  });

  it("vertical clips carry the title alongside captions", () => {
    const spec = renderSpecFromState({ ...vertical, titleText: "Hi" });
    expect(spec?.title).toEqual({ text: "Hi", position: "top" });
    expect(spec?.captions.enabled).toBe(true);
    expect(renderSpecFromState(vertical)?.title).toBeUndefined();
  });

  it("more than three lines blocks submission", () => {
    const state = { ...defaultOutputState(), titleText: "a\nb\nc\nd" };
    expect(isTitleValid(state.titleText)).toBe(false);
    expect(isOutputReady(state)).toBe(false);
    expect(renderSpecFromState(state)).toBeNull();
  });
});

import { describe, expect, it } from "vitest";

import {
  MIN_REGION_SIZE,
  REQUIRED_REGIONS,
  clampRegion,
  defaultOutputState,
  defaultRegions,
  isOutputReady,
  isRegionValid,
  missingRegions,
  moveRegion,
  regionFromPixels,
  regionToPixels,
  regionsForLayout,
  renderSpecFromState,
  resizeRegion,
  roundRegion,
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

describe("defaultRegions", () => {
  it.each(LAYOUTS)("provides exactly the regions '%s' requires", (layout) => {
    const regions = defaultRegions(layout);
    expect(Object.keys(regions).sort()).toEqual(
      [...REQUIRED_REGIONS[layout]].sort(),
    );
  });

  it("uses the full frame for the screen region", () => {
    for (const layout of LAYOUTS) {
      expect(defaultRegions(layout).screen).toEqual({ x: 0, y: 0, w: 1, h: 1 });
    }
  });

  it("produces valid regions for every layout", () => {
    for (const layout of LAYOUTS) {
      for (const region of Object.values(defaultRegions(layout))) {
        expect(isRegionValid(region)).toBe(true);
      }
    }
  });

  it("places the default camera inside the frame with usable size", () => {
    const camera = defaultRegions("split").camera!;
    expect(camera.x + camera.w).toBeLessThanOrEqual(1);
    expect(camera.y + camera.h).toBeLessThanOrEqual(1);
    expect(camera.w).toBeGreaterThanOrEqual(MIN_REGION_SIZE);
    expect(camera.h).toBeGreaterThanOrEqual(MIN_REGION_SIZE);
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
    expect(fromCrop.screen).toEqual({ x: 0.1, y: 0.1, w: 0.5, h: 0.5 });
    expect(fromCrop.camera).toBeDefined();
  });

  it("preserves an existing camera when switching to crop and back", () => {
    const camera: Region = { x: 0.5, y: 0.5, w: 0.2, h: 0.2 };
    const regions = { screen: { x: 0, y: 0, w: 1, h: 1 }, camera };
    const afterCrop = regionsForLayout("crop", regions);
    expect(afterCrop.camera).toEqual(camera);
    expect(regionsForLayout("pip", afterCrop).camera).toEqual(camera);
  });
});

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

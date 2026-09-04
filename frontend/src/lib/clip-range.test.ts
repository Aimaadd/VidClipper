import { describe, expect, it } from "vitest";

import { MIN_CLIP_GAP_SECONDS, clampClipRange } from "@/lib/clip-range";

describe("clampClipRange", () => {
  it("moves the start while keeping it before the end", () => {
    expect(clampClipRange("start", 5, [0, 20], 600)).toEqual([5, 20]);
  });

  it("moves the end while keeping it after the start", () => {
    expect(clampClipRange("end", 30, [10, 20], 600)).toEqual([10, 30]);
  });

  it("clamps values to the known duration", () => {
    expect(clampClipRange("end", 9999, [10, 20], 600)).toEqual([10, 600]);
    expect(clampClipRange("start", 9999, [10, 20], 600)).toEqual([
      20 - MIN_CLIP_GAP_SECONDS,
      20,
    ]);
  });

  it("clamps negative inputs to zero", () => {
    expect(clampClipRange("start", -5, [10, 20], 600)).toEqual([0, 20]);
  });

  it("never produces a negative start on sub-second ranges", () => {
    // End at 0.3s: the start clamps to 0 and the end keeps the minimum gap.
    expect(clampClipRange("start", 0, [0, 0.3], 600)).toEqual([
      0,
      MIN_CLIP_GAP_SECONDS,
    ]);
    expect(clampClipRange("start", 0.2, [0.1, 0.3], 600)).toEqual([
      0,
      MIN_CLIP_GAP_SECONDS,
    ]);
  });

  it("keeps the end at least the minimum gap after the start", () => {
    expect(clampClipRange("end", 10, [10, 20], 600)).toEqual([
      10,
      10 + MIN_CLIP_GAP_SECONDS,
    ]);
    expect(clampClipRange("end", 0, [10, 20], 600)).toEqual([
      10,
      10 + MIN_CLIP_GAP_SECONDS,
    ]);
  });

  it("skips the upper bound when the duration is unknown", () => {
    expect(clampClipRange("end", 99_999, [0, 15], null)).toEqual([0, 99_999]);
    expect(clampClipRange("start", 50_000, [0, 99_999], null)).toEqual([
      50_000,
      99_999,
    ]);
  });
});

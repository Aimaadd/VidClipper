import { describe, expect, it } from "vitest";

import type { ClipStatus } from "@/lib/api";
import {
  STATUS_LABELS,
  formatTime,
  parseTime,
  sliderLargeStep,
} from "@/lib/format";

describe("formatTime", () => {
  it.each([
    [0, "0:00"],
    [59, "0:59"],
    [60, "1:00"],
    [3599, "59:59"],
    [3600, "1:00:00"],
    [7325, "2:02:05"],
    // Negative input clamps to zero.
    [-5, "0:00"],
  ])("formatTime(%d) -> %s", (input, expected) => {
    expect(formatTime(input)).toBe(expected);
  });
});

describe("parseTime", () => {
  it.each([
    ["90", 90],
    ["1:30", 90],
    ["1:02:03", 3723],
    ["", null],
    ["abc", null],
    ["1:-5", null],
    // Known quirk: out-of-range minute/second parts are not rejected,
    // "1:99" parses as 1*60 + 99 = 159. Pinned to current behavior.
    ["1:99", 159],
  ])("parseTime(%j) -> %j", (input, expected) => {
    expect(parseTime(input)).toBe(expected);
  });
});

describe("STATUS_LABELS", () => {
  it.each([
    ["queued", "Queued"],
    ["processing", "Processing"],
    ["completed", "Ready"],
    ["failed", "Failed"],
  ] satisfies [ClipStatus, string][])(
    "maps %s to %s",
    (status, label) => {
      expect(STATUS_LABELS[status]).toBe(label);
    },
  );

  it("covers every clip status", () => {
    expect(Object.keys(STATUS_LABELS).sort()).toEqual([
      "completed",
      "failed",
      "processing",
      "queued",
    ]);
  });
});

describe("sliderLargeStep", () => {
  it.each([
    // Short videos never step finer than 5 seconds.
    [0, 5],
    [60, 5],
    [499, 5],
    // ~1% of the duration once videos are long enough.
    [600, 6],
    [3600, 36],
    [7 * 3600, 252],
  ])("sliderLargeStep(%d) -> %d", (duration, expected) => {
    expect(sliderLargeStep(duration)).toBe(expected);
  });
});

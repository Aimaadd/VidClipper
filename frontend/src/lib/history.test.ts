import { beforeEach, describe, expect, it } from "vitest";

import {
  MAX_HISTORY,
  addToHistory,
  getHistoryIds,
  removeFromHistory,
} from "@/lib/history";

describe("browser clip history", () => {
  beforeEach(() => window.localStorage.clear());

  it("starts empty", () => {
    expect(getHistoryIds()).toEqual([]);
  });

  it("keeps the newest clip first and moves re-added ids to the front", () => {
    addToHistory("a");
    addToHistory("b");
    addToHistory("a");
    expect(getHistoryIds()).toEqual(["a", "b"]);
  });

  it(`caps the list at ${MAX_HISTORY} ids`, () => {
    for (let i = 0; i < MAX_HISTORY + 5; i++) addToHistory(`clip-${i}`);
    const ids = getHistoryIds();
    expect(ids).toHaveLength(MAX_HISTORY);
    expect(ids[0]).toBe(`clip-${MAX_HISTORY + 4}`);
  });

  it("removes an id", () => {
    addToHistory("a");
    addToHistory("b");
    removeFromHistory("a");
    expect(getHistoryIds()).toEqual(["b"]);
  });

  it("ignores corrupted storage", () => {
    window.localStorage.setItem("vidclipper:history", "{not json");
    expect(getHistoryIds()).toEqual([]);
    window.localStorage.setItem("vidclipper:history", JSON.stringify(["ok", 7, null]));
    expect(getHistoryIds()).toEqual(["ok"]);
  });
});

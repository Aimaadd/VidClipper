import { describe, expect, it } from "vitest";

import type { Connection, PublishJob, PublishStatus } from "@/lib/api";
import {
  PUBLISH_POLL_TIMEOUT_MS,
  PUBLISH_STATUS_LABELS,
  PUBLISH_TARGETS,
  TARGET_LABELS,
  TIKTOK_PRIVACY_OPTIONS,
  buildPublishPayload,
  connectionFor,
  isPublishable,
  publishableTargets,
  shouldContinuePollingPublishes,
  defaultScheduleTime,
  isAwaitingSchedule,
  localInputToIso,
  toLocalInputValue,
  type TargetSelection,
} from "@/lib/share";

function conn(overrides: Partial<Connection> & Pick<Connection, "target">): Connection {
  return { configured: true, redirect_uri: "", connected: true, can_publish: true, username: "user", ...overrides };
}

function job(status: PublishStatus, id = "j1", scheduled_at: string | null = null): PublishJob {
  return {
    id,
    clip_id: "c1",
    target: "youtube",
    status,
    external_url: null,
    error: null,
    scheduled_at,
    created_at: "2026-01-01T00:00:00Z",
  };
}

function selection(overrides: Partial<TargetSelection>): TargetSelection {
  return {
    target: "youtube",
    selected: true,
    text: "",
    privacy: "PUBLIC_TO_EVERYONE",
    ...overrides,
  };
}

describe("target metadata", () => {
  it("has a label for every publish target", () => {
    for (const target of PUBLISH_TARGETS) {
      expect(TARGET_LABELS[target]).toBeTruthy();
    }
  });

  it("has a label for every publish status", () => {
    for (const status of ["queued", "processing", "completed", "failed", "canceled"] as const) {
      expect(PUBLISH_STATUS_LABELS[status]).toBeTruthy();
    }
  });

  it("maps TikTok privacy labels to the API enum values", () => {
    expect(TIKTOK_PRIVACY_OPTIONS).toEqual([
      { value: "PUBLIC_TO_EVERYONE", label: "Public" },
      { value: "MUTUAL_FOLLOW_FRIENDS", label: "Friends" },
      { value: "SELF_ONLY", label: "Private" },
    ]);
  });
});

describe("connectionFor", () => {
  it("returns the matching connection", () => {
    const c = conn({ target: "tiktok", username: "tt" });
    expect(connectionFor([c], "tiktok")).toBe(c);
  });

  it("falls back to a disconnected row for unknown targets", () => {
    expect(connectionFor([], "instagram")).toEqual({
      target: "instagram",
      configured: false,
      redirect_uri: "",
      connected: false,
      can_publish: false,
      username: null,
    });
  });
});

describe("publishable state", () => {
  it("requires both connected and can_publish", () => {
    expect(isPublishable(conn({ target: "x" }))).toBe(true);
    expect(isPublishable(conn({ target: "x", can_publish: false }))).toBe(false);
    expect(
      isPublishable(conn({ target: "x", connected: false, can_publish: false })),
    ).toBe(false);
  });

  it("lists publishable targets in display order", () => {
    const connections = [
      conn({ target: "instagram" }),
      conn({ target: "youtube" }),
      conn({ target: "tiktok", can_publish: false }),
    ];
    expect(publishableTargets(connections)).toEqual(["youtube", "instagram"]);
  });
});

describe("buildPublishPayload", () => {
  it("only includes selected targets", () => {
    const payload = buildPublishPayload([
      selection({ target: "youtube", selected: false }),
      selection({ target: "x", text: "hi" }),
    ]);
    expect(payload).toEqual([{ target: "x", caption: "hi" }]);
  });

  it("maps text to title for YouTube and caption elsewhere", () => {
    const payload = buildPublishPayload([
      selection({ target: "youtube", text: "My Title" }),
      selection({ target: "instagram", text: "My Caption" }),
    ]);
    expect(payload).toEqual([
      { target: "youtube", title: "My Title" },
      { target: "instagram", caption: "My Caption" },
    ]);
  });

  it("omits blank text and trims whitespace", () => {
    const payload = buildPublishPayload([
      selection({ target: "youtube", text: "   " }),
      selection({ target: "x", text: "  padded  " }),
    ]);
    expect(payload).toEqual([{ target: "youtube" }, { target: "x", caption: "padded" }]);
  });

  it("sends privacy only for TikTok", () => {
    const payload = buildPublishPayload([
      selection({ target: "tiktok", text: "clip", privacy: "SELF_ONLY" }),
      selection({ target: "youtube", text: "clip" }),
    ]);
    expect(payload).toEqual([
      { target: "tiktok", caption: "clip", privacy: "SELF_ONLY" },
      { target: "youtube", title: "clip" },
    ]);
  });
});

describe("shouldContinuePollingPublishes", () => {
  it("continues while a job is pending and under the timeout", () => {
    expect(shouldContinuePollingPublishes([job("queued")], 0)).toBe(true);
    expect(
      shouldContinuePollingPublishes([job("completed"), job("processing", "j2")], 1000),
    ).toBe(true);
  });

  it("stops when every job is settled", () => {
    expect(
      shouldContinuePollingPublishes([job("completed"), job("failed", "j2")], 0),
    ).toBe(false);
  });

  it("stops at the timeout cutoff", () => {
    expect(
      shouldContinuePollingPublishes([job("queued")], PUBLISH_POLL_TIMEOUT_MS),
    ).toBe(false);
  });

  it("has nothing to poll for an empty job list", () => {
    expect(shouldContinuePollingPublishes([], 0)).toBe(false);
  });
});

describe("scheduled posts", () => {
  const now = Date.parse("2026-11-11T12:00:00Z");
  const later = "2026-11-11T15:00:00Z";
  const earlier = "2026-11-11T09:00:00Z";

  it("a queued post with a future time is awaiting its schedule", () => {
    expect(isAwaitingSchedule(job("queued", "j1", later), now)).toBe(true);
    expect(isAwaitingSchedule(job("queued", "j1", earlier), now)).toBe(false);
    expect(isAwaitingSchedule(job("queued"), now)).toBe(false);
    expect(isAwaitingSchedule(job("canceled", "j1", later), now)).toBe(false);
  });

  it("stops polling when the only pending posts are waiting for their time", () => {
    expect(shouldContinuePollingPublishes([job("queued", "j1", later)], 0, now)).toBe(false);
    expect(
      shouldContinuePollingPublishes([job("queued", "j1", later), job("queued", "j2")], 0, now),
    ).toBe(true);
  });

  it("canceled posts are settled", () => {
    expect(shouldContinuePollingPublishes([job("canceled")], 0, now)).toBe(false);
  });

  it("round-trips a local datetime input value", () => {
    const date = new Date(2026, 10, 12, 9, 30);
    const value = toLocalInputValue(date);
    expect(value).toBe("2026-11-12T09:30");
    expect(localInputToIso(value)).toBe(date.toISOString());
  });

  it("rejects empty or malformed input values", () => {
    expect(localInputToIso("")).toBeNull();
    expect(localInputToIso("not a date")).toBeNull();
  });

  it("suggests the next full hour at least 30 minutes out", () => {
    const at = (h: number, m: number) => new Date(2026, 10, 11, h, m);
    expect(defaultScheduleTime(at(15, 10)).getHours()).toBe(16);
    expect(defaultScheduleTime(at(15, 40)).getHours()).toBe(17);
    expect(defaultScheduleTime(at(15, 40)).getMinutes()).toBe(0);
  });
});

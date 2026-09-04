import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Clip, ClipStatus } from "@/lib/api";
import {
  POLL_BACKOFF_AFTER_MS,
  POLL_INTERVAL_MS,
  POLL_SLOW_INTERVAL_MS,
  POLL_TIMEOUT_MS,
  nextPollDelay,
  shouldContinuePolling,
  usePollClip,
} from "@/lib/use-poll-clip";

function makeClip(status: ClipStatus): Clip {
  return {
    id: "clip-1",
    share_slug: "abc123",
    status,
    start_seconds: 0,
    end_seconds: 10,
    error: status === "failed" ? "boom" : null,
    clip_url: status === "completed" ? "https://cdn.example/clip.mp4" : null,
    created_at: "2026-09-02T00:00:00Z",
    video: {
      id: "video-1",
      platform: "youtube",
      source_url: "https://youtube.com/watch?v=x",
      source_id: "x",
      title: "Test video",
      duration_seconds: 600,
      thumbnail_url: null,
      channel: null,
    },
  };
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe("nextPollDelay", () => {
  it("polls every 2s while the clip is fresh", () => {
    expect(nextPollDelay(0)).toBe(POLL_INTERVAL_MS);
    expect(nextPollDelay(POLL_BACKOFF_AFTER_MS - 1)).toBe(POLL_INTERVAL_MS);
  });

  it("backs off to 5s once 30s have elapsed", () => {
    expect(nextPollDelay(POLL_BACKOFF_AFTER_MS)).toBe(POLL_SLOW_INTERVAL_MS);
    expect(nextPollDelay(POLL_TIMEOUT_MS)).toBe(POLL_SLOW_INTERVAL_MS);
  });
});

describe("shouldContinuePolling", () => {
  it("continues while queued/processing before the cutoff", () => {
    expect(shouldContinuePolling("queued", 0)).toBe(true);
    expect(shouldContinuePolling("processing", POLL_TIMEOUT_MS - 1)).toBe(true);
  });

  it("stops on settled statuses regardless of elapsed time", () => {
    expect(shouldContinuePolling("completed", 0)).toBe(false);
    expect(shouldContinuePolling("failed", 0)).toBe(false);
  });

  it("stops at and after the cutoff", () => {
    expect(shouldContinuePolling("processing", POLL_TIMEOUT_MS)).toBe(false);
    expect(shouldContinuePolling("queued", POLL_TIMEOUT_MS + 1)).toBe(false);
  });
});

describe("usePollClip", () => {
  // Created once: the hook keys polling on the clip object identity, so
  // building a fresh object inside the render callback would restart
  // polling and discard results on every render.
  const initialClip = makeClip("queued");

  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("polls every interval while the clip is processing before the cutoff", async () => {
    const fetchClip = vi.fn().mockResolvedValue(makeClip("processing"));
    const { result } = renderHook(() => usePollClip(initialClip, fetchClip));

    await advance(POLL_INTERVAL_MS * 3);

    expect(fetchClip).toHaveBeenCalledTimes(3);
    expect(fetchClip).toHaveBeenCalledWith("clip-1");
    expect(result.current.clip?.status).toBe("processing");
    expect(result.current.timedOut).toBe(false);
  });

  it("stops polling once the clip completes", async () => {
    const fetchClip = vi
      .fn()
      .mockResolvedValueOnce(makeClip("processing"))
      .mockResolvedValue(makeClip("completed"));
    const { result } = renderHook(() => usePollClip(initialClip, fetchClip));

    await advance(POLL_INTERVAL_MS * 2);
    expect(result.current.clip?.status).toBe("completed");

    await advance(POLL_INTERVAL_MS * 5);
    expect(fetchClip).toHaveBeenCalledTimes(2);
    expect(result.current.timedOut).toBe(false);
  });

  it("stops polling once the clip fails", async () => {
    const fetchClip = vi.fn().mockResolvedValue(makeClip("failed"));
    const { result } = renderHook(() => usePollClip(initialClip, fetchClip));

    await advance(POLL_INTERVAL_MS);
    expect(result.current.clip?.status).toBe("failed");

    await advance(POLL_INTERVAL_MS * 5);
    expect(fetchClip).toHaveBeenCalledTimes(1);
    expect(result.current.timedOut).toBe(false);
  });

  it("does not poll at all when the created clip is already settled", async () => {
    const fetchClip = vi.fn();
    const completedClip = makeClip("completed");
    renderHook(() => usePollClip(completedClip, fetchClip));

    await advance(POLL_INTERVAL_MS * 3);
    expect(fetchClip).not.toHaveBeenCalled();
  });

  it("stops after the 5-minute cutoff and exposes the timed-out state", async () => {
    const fetchClip = vi.fn().mockResolvedValue(makeClip("processing"));
    const { result } = renderHook(() => usePollClip(initialClip, fetchClip));

    await advance(POLL_TIMEOUT_MS);
    expect(result.current.timedOut).toBe(true);
    expect(result.current.clip?.status).toBe("processing");

    const callsAtCutoff = fetchClip.mock.calls.length;
    await advance(POLL_INTERVAL_MS * 5);
    expect(fetchClip).toHaveBeenCalledTimes(callsAtCutoff);
  });

  it("polls at a custom delay when one is provided", async () => {
    const fetchClip = vi.fn().mockResolvedValue(makeClip("processing"));
    renderHook(() => usePollClip(initialClip, fetchClip, () => 3_000));

    await advance(POLL_INTERVAL_MS);
    expect(fetchClip).not.toHaveBeenCalled();

    await advance(1_000);
    expect(fetchClip).toHaveBeenCalledTimes(1);

    await advance(3_000);
    expect(fetchClip).toHaveBeenCalledTimes(2);
  });

  it("backs off from 2s to 5s polls after 30s of waiting", async () => {
    const fetchClip = vi.fn().mockResolvedValue(makeClip("processing"));
    renderHook(() => usePollClip(initialClip, fetchClip));

    // 2s cadence up to the 30s mark: polls at 2s, 4s, …, 30s.
    await advance(POLL_BACKOFF_AFTER_MS);
    expect(fetchClip).toHaveBeenCalledTimes(
      POLL_BACKOFF_AFTER_MS / POLL_INTERVAL_MS,
    );

    // The next poll only fires a full slow interval later, not at +2s.
    await advance(POLL_INTERVAL_MS);
    expect(fetchClip).toHaveBeenCalledTimes(
      POLL_BACKOFF_AFTER_MS / POLL_INTERVAL_MS,
    );
    await advance(POLL_SLOW_INTERVAL_MS - POLL_INTERVAL_MS);
    expect(fetchClip).toHaveBeenCalledTimes(
      POLL_BACKOFF_AFTER_MS / POLL_INTERVAL_MS + 1,
    );
  });

  it("keeps polling through transient fetch errors", async () => {
    const fetchClip = vi
      .fn()
      .mockRejectedValueOnce(new Error("network"))
      .mockResolvedValue(makeClip("processing"));
    const { result } = renderHook(() => usePollClip(initialClip, fetchClip));

    await advance(POLL_INTERVAL_MS * 2);
    expect(fetchClip).toHaveBeenCalledTimes(2);
    expect(result.current.clip?.status).toBe("processing");
  });
});

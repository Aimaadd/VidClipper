"use client";

import { useEffect, useState } from "react";

import { getClip, type Clip, type ClipStatus } from "@/lib/api";

export const POLL_INTERVAL_MS = 2_000;
export const POLL_SLOW_INTERVAL_MS = 5_000;
export const POLL_BACKOFF_AFTER_MS = 30_000;
export const POLL_TIMEOUT_MS = 5 * 60_000;

/**
 * Delay before the next status poll: 2s while the clip is fresh (most clips
 * finish within seconds), backing off to 5s once we have waited 30s.
 */
export function nextPollDelay(elapsedMs: number): number {
  return elapsedMs < POLL_BACKOFF_AFTER_MS
    ? POLL_INTERVAL_MS
    : POLL_SLOW_INTERVAL_MS;
}

/**
 * A clip is worth polling while it is still queued/processing and we have
 * not yet waited past the timeout cutoff.
 */
export function shouldContinuePolling(
  status: ClipStatus,
  elapsedMs: number,
): boolean {
  if (status === "completed" || status === "failed") return false;
  return elapsedMs < POLL_TIMEOUT_MS;
}

export interface PollClipResult {
  /** Latest known state of the clip (starts as the created clip). */
  clip: Clip | null;
  /** True when polling stopped at the cutoff while the clip was still pending. */
  timedOut: boolean;
}

/**
 * Polls the clip status until it settles (completed/failed) or
 * POLL_TIMEOUT_MS has elapsed, whichever comes first. The delay between
 * polls comes from `delayFor` (default: 2s backing off to 5s after 30s).
 *
 * Poll results are keyed to the `createdClip` object they originated from,
 * so passing a new clip automatically discards stale results and restarts.
 *
 * `fetchClip` is injectable for tests and alternate endpoints (e.g. the
 * share page polls by slug); it defaults to the real API call.
 */
export function usePollClip(
  createdClip: Clip | null,
  fetchClip: (id: string) => Promise<Clip> = getClip,
  delayFor: (elapsedMs: number) => number = nextPollDelay,
): PollClipResult {
  const [polled, setPolled] = useState<{ source: Clip; latest: Clip } | null>(
    null,
  );
  const [timedOutSource, setTimedOutSource] = useState<Clip | null>(null);

  useEffect(() => {
    if (!createdClip || !shouldContinuePolling(createdClip.status, 0)) return;

    const startedAt = Date.now();
    let status: ClipStatus = createdClip.status;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    const schedule = () => {
      timer = setTimeout(tick, delayFor(Date.now() - startedAt));
    };

    const tick = async () => {
      if (cancelled) return;
      if (!shouldContinuePolling(status, Date.now() - startedAt)) {
        // Status is necessarily still pending here: settled statuses stop
        // scheduling below, so this branch is only reached at the cutoff.
        setTimedOutSource(createdClip);
        return;
      }
      try {
        const next = await fetchClip(createdClip.id);
        if (cancelled) return;
        status = next.status;
        setPolled({ source: createdClip, latest: next });
      } catch {
        // transient polling error; keep trying until the cutoff
      }
      if (status !== "completed" && status !== "failed") schedule();
    };

    schedule();

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [createdClip, fetchClip, delayFor]);

  const clip =
    polled && createdClip && polled.source === createdClip
      ? polled.latest
      : createdClip;
  const timedOut = createdClip !== null && timedOutSource === createdClip;

  return { clip, timedOut };
}

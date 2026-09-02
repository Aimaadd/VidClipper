"use client";

import { useEffect, useState } from "react";

import { getClip, type Clip, type ClipStatus } from "@/lib/api";

export const POLL_INTERVAL_MS = 2_000;
export const POLL_TIMEOUT_MS = 5 * 60_000;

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
 * Polls the clip status every POLL_INTERVAL_MS until it settles
 * (completed/failed) or POLL_TIMEOUT_MS has elapsed, whichever comes first.
 *
 * Poll results are keyed to the `createdClip` object they originated from,
 * so passing a new clip automatically discards stale results and restarts.
 *
 * `fetchClip` is injectable for tests and alternate endpoints (e.g. the
 * share page polls by slug); it defaults to the real API call. `intervalMs`
 * overrides the polling cadence.
 */
export function usePollClip(
  createdClip: Clip | null,
  fetchClip: (id: string) => Promise<Clip> = getClip,
  intervalMs: number = POLL_INTERVAL_MS,
): PollClipResult {
  const [polled, setPolled] = useState<{ source: Clip; latest: Clip } | null>(
    null,
  );
  const [timedOutSource, setTimedOutSource] = useState<Clip | null>(null);

  useEffect(() => {
    if (!createdClip || !shouldContinuePolling(createdClip.status, 0)) return;

    const startedAt = Date.now();
    let status: ClipStatus = createdClip.status;

    const interval = setInterval(async () => {
      if (!shouldContinuePolling(status, Date.now() - startedAt)) {
        // Status is necessarily still pending here: settled statuses clear
        // the interval below, so this branch is only reached at the cutoff.
        clearInterval(interval);
        setTimedOutSource(createdClip);
        return;
      }
      try {
        const next = await fetchClip(createdClip.id);
        status = next.status;
        setPolled({ source: createdClip, latest: next });
        if (status === "completed" || status === "failed") {
          clearInterval(interval);
        }
      } catch {
        // transient polling error; keep trying until the cutoff
      }
    }, intervalMs);

    return () => clearInterval(interval);
  }, [createdClip, fetchClip, intervalMs]);

  const clip =
    polled && createdClip && polled.source === createdClip
      ? polled.latest
      : createdClip;
  const timedOut = createdClip !== null && timedOutSource === createdClip;

  return { clip, timedOut };
}

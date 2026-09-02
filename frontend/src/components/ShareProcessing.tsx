"use client";

import Image from "next/image";
import { useCallback } from "react";

import { IndeterminateProgress } from "@/components/IndeterminateProgress";
import { SharedClipPlayer } from "@/components/SharedClipPlayer";
import { getSharedClip, type Clip } from "@/lib/api";
import { STATUS_LABELS } from "@/lib/format";
import { usePollClip } from "@/lib/use-poll-clip";

const SHARE_POLL_INTERVAL_MS = 3_000;

/**
 * Live media block for a share page whose clip is still queued/processing:
 * shows the dimmed source thumbnail with progress, polls the share endpoint,
 * and swaps in the player when the clip is ready. Polling stops after the
 * usePollClip cutoff (5 minutes).
 */
export function ShareProcessing({ clip: initialClip }: { clip: Clip }) {
  const fetchBySlug = useCallback(
    () => getSharedClip(initialClip.share_slug),
    [initialClip.share_slug],
  );
  const { clip: latest, timedOut } = usePollClip(
    initialClip,
    fetchBySlug,
    SHARE_POLL_INTERVAL_MS,
  );
  const clip = latest ?? initialClip;

  if (clip.status === "completed") {
    return clip.clip_url ? (
      <SharedClipPlayer clip={clip} />
    ) : (
      <p className="text-muted-foreground">This clip has expired.</p>
    );
  }

  if (clip.status === "failed") {
    return <p className="text-destructive">This clip could not be created.</p>;
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="relative aspect-video w-full overflow-hidden rounded-lg bg-muted">
        {clip.video.thumbnail_url && (
          <Image
            src={clip.video.thumbnail_url}
            alt=""
            width={1280}
            height={720}
            unoptimized
            className="h-full w-full object-cover opacity-40"
          />
        )}
      </div>
      {!timedOut && <IndeterminateProgress label="Clip processing" />}
      <p className="text-sm text-muted-foreground" aria-live="polite">
        {timedOut
          ? "This is taking longer than expected — check back later."
          : `${STATUS_LABELS[clip.status]} — this page updates automatically once the clip is ready.`}
      </p>
    </div>
  );
}

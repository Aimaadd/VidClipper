"use client";

import Image from "next/image";
import { useCallback } from "react";

import { IndeterminateProgress } from "@/components/IndeterminateProgress";
import { SharedClipPlayer } from "@/components/SharedClipPlayer";
import { Alert } from "@/components/ui/alert";
import { getSharedClip, type Clip } from "@/lib/api";
import { STATUS_LABELS, phaseLabel } from "@/lib/format";
import { usePollClip } from "@/lib/use-poll-clip";

/**
 * Live media block for a share page whose clip is still queued/processing:
 * shows the dimmed source thumbnail with progress, polls the share endpoint,
 * and swaps in the player when the clip is ready. Polling uses the default
 * backoff (2s → 5s) and stops after the usePollClip cutoff (5 minutes).
 */
export function ShareProcessing({ clip: initialClip }: { clip: Clip }) {
  const fetchBySlug = useCallback(
    () => getSharedClip(initialClip.share_slug),
    [initialClip.share_slug],
  );
  const { clip: latest, timedOut } = usePollClip(initialClip, fetchBySlug);
  const clip = latest ?? initialClip;

  if (clip.status === "completed") {
    return clip.clip_url ? (
      <SharedClipPlayer clip={clip} />
    ) : (
      <p className="text-muted-foreground">This clip has expired.</p>
    );
  }

  if (clip.status === "failed") {
    return <Alert variant="error">This clip could not be created.</Alert>;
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
      {!timedOut && (
        <>
          <IndeterminateProgress label="Clip processing" />
          <div
            aria-live="polite"
            className="text-sm text-muted-foreground empty:hidden"
          >
            {phaseLabel(clip.phase)}
          </div>
        </>
      )}
      <p className="text-sm text-muted-foreground" aria-live="polite">
        {timedOut
          ? "This is taking longer than expected — check back later."
          : `${STATUS_LABELS[clip.status]} — this page updates automatically once the clip is ready.`}
      </p>
    </div>
  );
}

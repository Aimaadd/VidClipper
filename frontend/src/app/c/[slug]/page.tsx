import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { cache } from "react";

import { BrandMark } from "@/components/BrandMark";
import { SharedClipPlayer } from "@/components/SharedClipPlayer";
import { ShareProcessing } from "@/components/ShareProcessing";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { SERVER_API_URL, type Clip } from "@/lib/api";
import { formatTime } from "@/lib/format";

interface PageProps {
  params: Promise<{ slug: string }>;
}

type ShareFetchResult =
  | { kind: "found"; clip: Clip }
  | { kind: "not-found" }
  | { kind: "unavailable" };

// React cache() dedupes the generateMetadata + page fetches within a render
// pass (the AbortSignal below opts the raw fetch out of Next's memoization);
// revalidate: 60 keeps responses in the data cache across requests.
const fetchClip = cache(async (slug: string): Promise<ShareFetchResult> => {
  try {
    const res = await fetch(`${SERVER_API_URL}/api/clips/share/${slug}`, {
      next: { revalidate: 60 },
      // A stalled API must not hang the page render indefinitely.
      signal: AbortSignal.timeout(5000),
    });
    if (res.status === 404) return { kind: "not-found" };
    if (!res.ok) return { kind: "unavailable" };
    return { kind: "found", clip: await res.json() };
  } catch {
    // API unreachable or timed out — branded error state instead of a 500.
    return { kind: "unavailable" };
  }
});

/** Expired via the API flag, or completed but the file is gone (retention sweep). */
function isExpired(clip: Clip): boolean {
  return clip.expired === true || (clip.status === "completed" && !clip.clip_url);
}

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { slug } = await params;
  const result = await fetchClip(slug);
  if (result.kind !== "found") return { title: "Clip not found — VidClipper" };
  const clip = result.clip;

  const title = clip.video.title
    ? `Clip from “${clip.video.title}” — VidClipper`
    : "VidClipper clip";
  const description = `${formatTime(clip.end_seconds - clip.start_seconds)} clip${
    clip.video.channel ? ` from ${clip.video.channel}` : ""
  }, made with VidClipper.`;

  // Prefer the clip's own poster frame; fall back to the source video's.
  const poster = clip.thumbnail_url ?? clip.video.thumbnail_url;

  return {
    title,
    description,
    openGraph: {
      title,
      description,
      type: "video.other",
      images: poster ? [poster] : undefined,
      videos: clip.clip_url
        ? [{ url: clip.clip_url, type: "video/mp4", width: 1280, height: 720 }]
        : undefined,
    },
    twitter: {
      card: clip.clip_url ? "player" : "summary_large_image",
      title,
      description,
    },
  };
}

function StatusPage({
  title,
  message,
}: {
  title: string;
  message: string;
}) {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col items-center gap-4 px-4 py-24 text-center">
      <BrandMark className="size-8 text-muted-foreground" />
      <h1 className="text-2xl font-bold tracking-tight text-balance">{title}</h1>
      <p className="max-w-md text-muted-foreground text-balance">{message}</p>
      <Button nativeButton={false} render={<Link href="/" />}>
        Clip Your Own Moment
      </Button>
    </main>
  );
}

export default async function SharePage({ params }: PageProps) {
  const { slug } = await params;
  const result = await fetchClip(slug);
  if (result.kind === "not-found") notFound();
  if (result.kind === "unavailable") {
    return (
      <StatusPage
        title="This Clip Isn't Loading"
        message="Something went wrong on our side. Refresh in a moment — or make a clip of your own."
      />
    );
  }

  const clip = result.clip;
  if (isExpired(clip)) {
    return (
      <StatusPage
        title="This Clip Has Expired"
        message="This clip's file was deleted by the retention setting, but the source video is still out there — clip it again in seconds."
      />
    );
  }

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-12">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-balance">
          {clip.video.title ?? "Clip"}
        </h1>
        <p className="text-sm text-muted-foreground tabular-nums">
          {clip.video.channel && <>{clip.video.channel} · </>}
          {formatTime(clip.start_seconds)} – {formatTime(clip.end_seconds)} (
          {formatTime(clip.end_seconds - clip.start_seconds)})
        </p>
      </div>

      {clip.status === "completed" && clip.clip_url ? (
        <SharedClipPlayer clip={clip} />
      ) : clip.status === "failed" ? (
        <Alert variant="error">This clip could not be created.</Alert>
      ) : (
        <ShareProcessing clip={clip} />
      )}

      <div className="mt-2 flex flex-col items-start gap-3 border-t pt-6 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm text-muted-foreground">
          Made with VidClipper — clip any moment from YouTube, Twitch and Kick.
        </p>
        <Button
          variant="secondary"
          nativeButton={false}
          render={<Link href="/" />}
        >
          Clip Your Own Moment
        </Button>
      </div>
    </main>
  );
}

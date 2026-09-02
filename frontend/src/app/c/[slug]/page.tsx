import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { Button } from "@/components/ui/button";
import { API_URL, type Clip } from "@/lib/api";
import { formatTime } from "@/lib/format";

interface PageProps {
  params: Promise<{ slug: string }>;
}

async function fetchClip(slug: string): Promise<Clip | null> {
  const res = await fetch(`${API_URL}/api/clips/share/${slug}`, {
    cache: "no-store",
  });
  if (!res.ok) return null;
  return res.json();
}

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { slug } = await params;
  const clip = await fetchClip(slug);
  if (!clip) return { title: "Clip not found — VidClipper" };

  const title = clip.video.title
    ? `Clip from “${clip.video.title}” — VidClipper`
    : "VidClipper clip";
  const description = `${formatTime(clip.end_seconds - clip.start_seconds)} clip${
    clip.video.channel ? ` from ${clip.video.channel}` : ""
  }, made with VidClipper.`;

  return {
    title,
    description,
    openGraph: {
      title,
      description,
      type: "video.other",
      images: clip.video.thumbnail_url ? [clip.video.thumbnail_url] : undefined,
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

export default async function SharePage({ params }: PageProps) {
  const { slug } = await params;
  const clip = await fetchClip(slug);
  if (!clip) notFound();

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-12">
      <div>
        <h1 className="text-2xl font-bold tracking-tight text-balance">
          {clip.video.title ?? "Shared clip"}
        </h1>
        <p className="text-sm text-muted-foreground tabular-nums">
          {clip.video.channel && <>{clip.video.channel} · </>}
          {formatTime(clip.start_seconds)} – {formatTime(clip.end_seconds)} (
          {formatTime(clip.end_seconds - clip.start_seconds)})
        </p>
      </div>

      {clip.status === "completed" && clip.clip_url ? (
        <>
          {/* muted is required for autoplay to work under browser policies */}
          <video
            src={clip.clip_url}
            controls
            autoPlay
            muted
            playsInline
            className="aspect-video w-full rounded-lg bg-black"
          />
          <div className="flex gap-2">
            <Button
              nativeButton={false}
              render={<a href={clip.clip_url} download />}
            >
              Download MP4
            </Button>
            <Button
              variant="outline"
              nativeButton={false}
              render={
                <a href={clip.video.source_url} target="_blank" rel="noopener" />
              }
            >
              Watch the full video
            </Button>
          </div>
        </>
      ) : clip.status === "failed" ? (
        <p className="text-destructive">This clip could not be created.</p>
      ) : (
        <p className="text-muted-foreground">
          This clip is still processing — check back in a few seconds.
        </p>
      )}

      <p className="text-sm text-muted-foreground">
        Made with{" "}
        <Link href="/" className="underline">
          VidClipper
        </Link>{" "}
        — clip any moment from YouTube, Twitch and Kick.
      </p>
    </main>
  );
}

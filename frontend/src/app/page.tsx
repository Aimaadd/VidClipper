"use client";

import { useState } from "react";

import { ClipEditor } from "@/components/ClipEditor";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { resolveVideo, type Video } from "@/lib/api";

export default function Home() {
  const [url, setUrl] = useState("");
  const [video, setVideo] = useState<Video | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!url.trim()) return;
    setLoading(true);
    setError(null);
    setVideo(null);
    try {
      setVideo(await resolveVideo(url.trim()));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load this video");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-8 px-4 py-12">
      <div className="flex flex-col gap-2 text-center">
        <h1 className="text-3xl font-bold tracking-tight text-balance">
          Clip any moment. Skip the download.
        </h1>
        <p className="text-muted-foreground">
          Paste a YouTube, Twitch or Kick link, pick your moment, and get a
          shareable clip in seconds — no need to download the whole video.
        </p>
      </div>

      <form onSubmit={submit} className="flex gap-2">
        <Input
          type="url"
          name="url"
          aria-label="Video URL"
          autoComplete="off"
          spellCheck={false}
          placeholder="https://www.youtube.com/watch?v=… or https://www.twitch.tv/videos/…"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          disabled={loading}
        />
        <Button type="submit" disabled={loading}>
          {loading ? "Loading…" : "Load Video"}
        </Button>
      </form>
      <div aria-live="polite">
        {error && <Alert variant="error">{error}</Alert>}
      </div>

      {loading && (
        // Silhouette of the editor that replaces it once the video resolves.
        <div className="flex flex-col gap-6" aria-hidden="true">
          <div className="flex flex-col gap-2">
            <div className="h-5 w-2/3 animate-pulse rounded bg-muted" />
            <div className="h-4 w-1/3 animate-pulse rounded bg-muted" />
          </div>
          <div className="aspect-video w-full animate-pulse rounded-lg bg-muted" />
        </div>
      )}

      {video && <ClipEditor key={video.id} video={video} />}
    </main>
  );
}

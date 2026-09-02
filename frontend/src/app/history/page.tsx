"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { listMyClips, type Clip } from "@/lib/api";
import { useAuthToken } from "@/lib/auth-context";
import { STATUS_LABELS, formatTime } from "@/lib/format";

export default function HistoryPage() {
  const { isSignedIn, getToken } = useAuthToken();
  const [clips, setClips] = useState<Clip[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isSignedIn) return;
    (async () => {
      try {
        const token = await getToken();
        if (!token) throw new Error("Not signed in");
        setClips(await listMyClips(token));
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to load clips");
      }
    })();
  }, [isSignedIn, getToken]);

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-12">
      <h1 className="text-2xl font-bold tracking-tight">My Clips</h1>

      {!isSignedIn && (
        <p className="text-muted-foreground">
          Sign in to see your clip history.
        </p>
      )}
      {error && <p className="text-destructive">{error}</p>}
      {isSignedIn && !clips && !error && (
        // Loading skeletons matching the clip row layout.
        <div className="flex flex-col gap-6" aria-hidden="true">
          {[0, 1, 2].map((i) => (
            <Card key={i}>
              <CardContent className="flex items-center justify-between gap-4 pt-6">
                <div className="flex min-w-0 grow flex-col gap-2">
                  <div className="h-4 w-1/2 animate-pulse rounded bg-muted" />
                  <div className="h-3.5 w-2/3 animate-pulse rounded bg-muted" />
                </div>
                <div className="h-5 w-16 shrink-0 animate-pulse rounded-full bg-muted" />
              </CardContent>
            </Card>
          ))}
        </div>
      )}
      {isSignedIn && clips && clips.length === 0 && (
        <p className="text-muted-foreground">
          No clips yet —{" "}
          <Link href="/" className="underline">
            create your first one
          </Link>
          .
        </p>
      )}

      {clips?.map((clip) => (
        <Card key={clip.id}>
          <CardContent className="flex items-center justify-between gap-4 pt-6">
            <div className="min-w-0">
              <p className="truncate font-medium">
                {clip.video.title ?? "Untitled video"}
              </p>
              <p className="text-sm text-muted-foreground tabular-nums">
                {formatTime(clip.start_seconds)} – {formatTime(clip.end_seconds)} ·{" "}
                {new Date(clip.created_at).toLocaleString()}
              </p>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Badge
                variant={
                  clip.status === "completed"
                    ? "default"
                    : clip.status === "failed"
                      ? "destructive"
                      : "secondary"
                }
              >
                {STATUS_LABELS[clip.status]}
              </Badge>
              {clip.status === "completed" && (
                <Link
                  href={`/c/${clip.share_slug}`}
                  className="text-sm underline"
                >
                  Open
                </Link>
              )}
            </div>
          </CardContent>
        </Card>
      ))}
    </main>
  );
}

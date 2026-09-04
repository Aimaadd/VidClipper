"use client";

import Image from "next/image";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
      {error && <Alert variant="error">{error}</Alert>}
      {isSignedIn && !clips && !error && (
        // Loading skeletons matching the clip row layout.
        <div className="divide-y rounded-lg border" aria-hidden="true">
          {[0, 1, 2].map((i) => (
            <div key={i} className="flex items-center gap-4 p-3">
              <div className="aspect-video w-24 shrink-0 animate-pulse rounded-md bg-muted" />
              <div className="flex min-w-0 grow flex-col gap-2">
                <div className="h-4 w-1/2 animate-pulse rounded bg-muted" />
                <div className="h-3.5 w-2/3 animate-pulse rounded bg-muted" />
              </div>
              <div className="h-5 w-16 shrink-0 animate-pulse rounded-full bg-muted" />
            </div>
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

      {clips && clips.length > 0 && (
        <div className="divide-y rounded-lg border">
          {clips.map((clip) => (
            <div key={clip.id} className="flex items-center gap-4 p-3">
              <div className="aspect-video w-24 shrink-0 overflow-hidden rounded-md bg-muted">
                {clip.thumbnail_url && (
                  <Image
                    src={clip.thumbnail_url}
                    alt=""
                    width={160}
                    height={90}
                    unoptimized
                    className="h-full w-full object-cover"
                  />
                )}
              </div>
              <div className="min-w-0 grow">
                <p className="truncate text-sm font-medium">
                  {clip.video.title ?? "Untitled video"}
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {formatTime(clip.start_seconds)} –{" "}
                  {formatTime(clip.end_seconds)} ·{" "}
                  {new Date(clip.created_at).toLocaleString()}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-3">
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
                  <Button
                    variant="outline"
                    size="sm"
                    nativeButton={false}
                    render={<Link href={`/c/${clip.share_slug}`} />}
                  >
                    Open
                  </Button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </main>
  );
}

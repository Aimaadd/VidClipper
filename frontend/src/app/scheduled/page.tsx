"use client";

import Image from "next/image";
import Link from "next/link";
import { useEffect, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  cancelPublish,
  listScheduledPublishes,
  type ScheduledPublish,
} from "@/lib/api";
import { TARGET_LABELS, formatScheduleTime } from "@/lib/share";

export default function ScheduledPage() {
  const [posts, setPosts] = useState<ScheduledPublish[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [canceling, setCanceling] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    listScheduledPublishes()
      .then((found) => {
        if (active) setPosts(found);
      })
      .catch((e: unknown) => {
        if (active) setError(e instanceof Error ? e.message : "Failed to load scheduled posts");
      });
    return () => {
      active = false;
    };
  }, []);

  const cancel = async (post: ScheduledPublish) => {
    setCanceling(post.id);
    setError(null);
    try {
      await cancelPublish(post.id);
      setPosts((prev) => prev?.filter((p) => p.id !== post.id) ?? null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not cancel the post");
    } finally {
      setCanceling(null);
    }
  };

  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-12">
      <div className="flex flex-col gap-1.5">
        <h1 className="text-2xl font-bold tracking-tight">Scheduled</h1>
        <p className="text-sm text-muted-foreground">
          Posts waiting for their time. They go out only while VidClipper is
          running; a post whose time passed while it was stopped goes out as
          soon as it starts again.
        </p>
      </div>

      <div aria-live="polite">{error && <Alert variant="error">{error}</Alert>}</div>

      {!posts && !error && (
        <div className="divide-y rounded-lg border" aria-hidden="true">
          {[0, 1].map((i) => (
            <div key={i} className="flex items-center gap-4 p-3">
              <div className="aspect-video w-24 shrink-0 animate-pulse rounded-md bg-muted" />
              <div className="flex min-w-0 grow flex-col gap-2">
                <div className="h-4 w-1/2 animate-pulse rounded bg-muted" />
                <div className="h-3.5 w-1/3 animate-pulse rounded bg-muted" />
              </div>
            </div>
          ))}
        </div>
      )}

      {posts && posts.length === 0 && (
        <p className="text-muted-foreground">
          Nothing scheduled. Choose <span className="font-medium">Later</span> when
          publishing a clip to schedule a post.
        </p>
      )}

      {posts && posts.length > 0 && (
        <div className="divide-y rounded-lg border">
          {posts.map((post) => (
            <div key={post.id} className="flex items-center gap-4 p-3">
              <div className="aspect-video w-24 shrink-0 overflow-hidden rounded-md bg-muted">
                {post.clip.thumbnail_url && (
                  <Image
                    src={post.clip.thumbnail_url}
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
                  <Link href={`/c/${post.clip.share_slug}`} className="hover:underline">
                    {post.clip.title ?? "Untitled video"}
                  </Link>
                </p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {TARGET_LABELS[post.target]} · {formatScheduleTime(post.scheduled_at!)}
                </p>
              </div>
              <Button
                variant="ghost"
                size="sm"
                disabled={canceling === post.id}
                onClick={() => void cancel(post)}
              >
                {canceling === post.id ? "Canceling…" : "Cancel"}
              </Button>
            </div>
          ))}
        </div>
      )}
    </main>
  );
}

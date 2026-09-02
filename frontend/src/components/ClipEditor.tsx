"use client";

import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { TwitchPlayer } from "@/components/players/TwitchPlayer";
import { YouTubePlayer } from "@/components/players/YouTubePlayer";
import type { PlayerHandle } from "@/components/players/types";
import { createClip, getClip, type Clip, type Video } from "@/lib/api";
import { useAuthToken } from "@/lib/auth-context";
import { formatTime, parseTime } from "@/lib/format";

const MAX_CLIP_SECONDS = 300;

interface Props {
  video: Video;
}

export function ClipEditor({ video }: Props) {
  const duration = video.duration_seconds ?? 3600;
  const playerRef = useRef<PlayerHandle>(null);

  const [range, setRange] = useState<[number, number]>([
    0,
    Math.min(15, duration),
  ]);
  const [startText, setStartText] = useState(formatTime(range[0]));
  const [endText, setEndText] = useState(formatTime(range[1]));
  const [clip, setClip] = useState<Clip | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { getToken } = useAuthToken();

  const [start, end] = range;
  const clipLength = end - start;
  const hasEmbed = video.platform === "youtube" || video.platform === "twitch";

  const applyRange = useCallback((next: [number, number]) => {
    setRange(next);
    setStartText(formatTime(next[0]));
    setEndText(formatTime(next[1]));
  }, []);

  const setFromPlayhead = (which: "start" | "end") => {
    const t = playerRef.current?.getCurrentTime() ?? 0;
    applyRange(which === "start" ? [Math.min(t, end - 1), end] : [start, Math.max(t, start + 1)]);
  };

  const commitTimeText = (which: "start" | "end", value: string) => {
    const parsed = parseTime(value);
    if (parsed === null) {
      setStartText(formatTime(start));
      setEndText(formatTime(end));
      return;
    }
    const clamped = Math.min(Math.max(parsed, 0), duration);
    if (which === "start") applyRange([Math.min(clamped, end - 1), end]);
    else applyRange([start, Math.max(clamped, start + 1)]);
  };

  const submit = async () => {
    setCreating(true);
    setError(null);
    setClip(null);
    try {
      const token = await getToken();
      const created = await createClip(video.id, start, end, token);
      setClip(created);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to create clip");
    } finally {
      setCreating(false);
    }
  };

  // Poll job status until it settles.
  useEffect(() => {
    if (!clip || clip.status === "completed" || clip.status === "failed") return;
    const interval = setInterval(async () => {
      try {
        setClip(await getClip(clip.id));
      } catch {
        // transient polling error; keep trying
      }
    }, 2000);
    return () => clearInterval(interval);
  }, [clip]);

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h2 className="text-lg font-semibold">{video.title ?? "Untitled video"}</h2>
        {video.channel && (
          <p className="text-sm text-muted-foreground">{video.channel}</p>
        )}
      </div>

      {video.platform === "youtube" && (
        <YouTubePlayer ref={playerRef} videoId={video.source_id} />
      )}
      {video.platform === "twitch" && (
        <TwitchPlayer ref={playerRef} videoId={video.source_id} />
      )}
      {video.platform === "kick" && (
        <div className="flex flex-col gap-2">
          {video.thumbnail_url && (
            <Image
              src={video.thumbnail_url}
              alt={video.title ?? "Video thumbnail"}
              width={1280}
              height={720}
              unoptimized
              className="aspect-video w-full rounded-lg object-cover"
            />
          )}
          <p className="text-sm text-muted-foreground">
            Kick does not support embedded scrubbing — set the start and end
            times below (open the VOD on Kick to find them).
          </p>
        </div>
      )}

      <Card>
        <CardContent className="flex flex-col gap-4 pt-6">
          <Slider
            min={0}
            max={Math.ceil(duration)}
            step={1}
            value={range}
            onValueChange={(v) => {
              if (Array.isArray(v)) applyRange([v[0], v[1]]);
            }}
          />
          <div className="flex flex-wrap items-end gap-4">
            <label className="flex flex-col gap-1 text-sm">
              Start
              <Input
                className="w-28 tabular-nums"
                name="start"
                autoComplete="off"
                spellCheck={false}
                value={startText}
                onChange={(e) => setStartText(e.target.value)}
                onBlur={(e) => commitTimeText("start", e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              End
              <Input
                className="w-28 tabular-nums"
                name="end"
                autoComplete="off"
                spellCheck={false}
                value={endText}
                onChange={(e) => setEndText(e.target.value)}
                onBlur={(e) => commitTimeText("end", e.target.value)}
              />
            </label>
            {hasEmbed && (
              <>
                <Button variant="outline" onClick={() => setFromPlayhead("start")}>
                  Start at Playhead
                </Button>
                <Button variant="outline" onClick={() => setFromPlayhead("end")}>
                  End at Playhead
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => playerRef.current?.seekTo(start)}
                >
                  Preview Start
                </Button>
              </>
            )}
            <div className="ml-auto text-sm text-muted-foreground tabular-nums">
              Clip length: {formatTime(clipLength)}
              {clipLength > MAX_CLIP_SECONDS && (
                <span className="ml-2 text-destructive">
                  (max {formatTime(MAX_CLIP_SECONDS)})
                </span>
              )}
            </div>
          </div>
          <Button
            onClick={submit}
            disabled={creating || clipLength <= 0 || clipLength > MAX_CLIP_SECONDS}
          >
            {creating ? "Submitting…" : `Create ${formatTime(clipLength)} Clip`}
          </Button>
          <div aria-live="polite">
            {error && <p className="text-sm text-destructive">{error}</p>}
          </div>
        </CardContent>
      </Card>

      {clip && <ClipProgress clip={clip} />}
    </div>
  );
}

function ClipProgress({ clip }: { clip: Clip }) {
  const [copied, setCopied] = useState(false);
  const shareUrl =
    typeof window !== "undefined"
      ? `${window.location.origin}/c/${clip.share_slug}`
      : `/c/${clip.share_slug}`;

  const copyShareLink = async () => {
    await navigator.clipboard.writeText(shareUrl);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <Card>
      <CardContent className="flex flex-col gap-3 pt-6">
        <div className="flex items-center gap-2" aria-live="polite">
          <Badge
            variant={
              clip.status === "completed"
                ? "default"
                : clip.status === "failed"
                  ? "destructive"
                  : "secondary"
            }
          >
            {clip.status}
          </Badge>
          {(clip.status === "queued" || clip.status === "processing") && (
            <span className="text-sm text-muted-foreground">
              Extracting your clip — this usually takes a few seconds…
            </span>
          )}
        </div>

        {clip.status === "failed" && (
          <p className="text-sm text-destructive">{clip.error ?? "Clip failed"}</p>
        )}

        {clip.status === "completed" && clip.clip_url && (
          <>
            <video
              src={clip.clip_url}
              controls
              className="aspect-video w-full rounded-lg bg-black"
            />
            <div className="flex flex-wrap gap-2">
              <Button
                nativeButton={false}
                render={<a href={clip.clip_url} download />}
              >
                Download MP4
              </Button>
              <Button variant="outline" onClick={copyShareLink}>
                <span aria-live="polite">
                  {copied ? "Copied" : "Copy Share Link"}
                </span>
              </Button>
              <Button
                variant="ghost"
                nativeButton={false}
                render={<a href={`/c/${clip.share_slug}`} target="_blank" />}
              >
                Open Share Page
              </Button>
            </div>
          </>
        )}
      </CardContent>
    </Card>
  );
}

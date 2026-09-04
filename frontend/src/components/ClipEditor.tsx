"use client";

import Image from "next/image";
import { useCallback, useEffect, useRef, useState } from "react";

import { IndeterminateProgress } from "@/components/IndeterminateProgress";
import { OutputSettings } from "@/components/OutputSettings";
import { ShareDialog } from "@/components/ShareDialog";
import { SignInDialog } from "@/components/SignInDialog";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Slider } from "@/components/ui/slider";
import { TwitchPlayer } from "@/components/players/TwitchPlayer";
import { YouTubePlayer } from "@/components/players/YouTubePlayer";
import type { PlayerHandle } from "@/components/players/types";
import {
  DEFAULT_APP_CONFIG,
  createClip,
  getAppConfig,
  getClip,
  type Clip,
  type Video,
} from "@/lib/api";
import { useAuthToken } from "@/lib/auth-context";
import { clampClipRange } from "@/lib/clip-range";
import {
  defaultOutputState,
  isOutputReady,
  renderSpecFromState,
  type OutputState,
} from "@/lib/render-spec";
import {
  STATUS_LABELS,
  formatTime,
  parseTime,
  phaseLabel,
  sliderLargeStep,
} from "@/lib/format";
import { usePollClip } from "@/lib/use-poll-clip";

interface Props {
  video: Video;
}

export function ClipEditor({ video }: Props) {
  // Null when the provider did not report a length: the timeline slider is
  // hidden and timestamps are entered manually, with no upper-bound check.
  const duration = video.duration_seconds;
  const playerRef = useRef<PlayerHandle>(null);

  // Served by the API so the limit is defined in one place; the constant
  // fallback covers offline/tests until the config resolves.
  const [maxClipSeconds, setMaxClipSeconds] = useState(
    DEFAULT_APP_CONFIG.max_clip_seconds,
  );
  useEffect(() => {
    let active = true;
    void getAppConfig().then((config) => {
      if (active) setMaxClipSeconds(config.max_clip_seconds);
    });
    return () => {
      active = false;
    };
  }, []);

  const [range, setRange] = useState<[number, number]>([
    0,
    Math.min(15, duration ?? 15),
  ]);
  const [startText, setStartText] = useState(formatTime(range[0]));
  const [endText, setEndText] = useState(formatTime(range[1]));
  const [createdClip, setCreatedClip] = useState<Clip | null>(null);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [output, setOutput] = useState<OutputState>(defaultOutputState);
  const { getToken, isSignedIn } = useAuthToken();
  // Owned clips are only readable by their owner: every poll must carry the
  // auth token, or signed-in users' status checks 404 forever.
  const pollWithToken = useCallback(
    async (id: string) => getClip(id, await getToken()),
    [getToken],
  );
  const { clip, timedOut } = usePollClip(createdClip, pollWithToken);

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
    applyRange(clampClipRange(which, t, range, duration));
  };

  const commitTimeText = (which: "start" | "end", value: string) => {
    const parsed = parseTime(value);
    if (parsed === null) {
      setStartText(formatTime(start));
      setEndText(formatTime(end));
      return;
    }
    applyRange(clampClipRange(which, parsed, range, duration));
  };

  const submit = async () => {
    setCreating(true);
    setError(null);
    setCreatedClip(null);
    try {
      const token = await getToken();
      // Null render spec = the original 16:9 stream-copy path.
      const created = await createClip(
        video.id,
        start,
        end,
        token,
        renderSpecFromState(output),
      );
      setCreatedClip(created);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to create clip");
    } finally {
      setCreating(false);
    }
  };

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
        <div className="flex flex-col gap-3">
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
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <p className="text-sm text-muted-foreground">
              Kick can&apos;t be scrubbed here — find your timestamps on Kick
              and enter them below.
            </p>
            <Button
              variant="outline"
              size="sm"
              nativeButton={false}
              render={
                <a href={video.source_url} target="_blank" rel="noopener" />
              }
            >
              Open on Kick
            </Button>
          </div>
        </div>
      )}

      <Card>
        <CardContent className="flex flex-col gap-5 pt-6">
          {duration !== null ? (
            <div className="flex flex-col gap-1.5">
              <Slider
                className="pt-10"
                min={0}
                max={Math.ceil(duration)}
                step={1}
                largeStep={sliderLargeStep(duration)}
                value={range}
                formatLabel={(v) => formatTime(v)}
                getThumbAriaLabel={(index) =>
                  index === 0 ? "Clip start time" : "Clip end time"
                }
                onValueChange={(v) => {
                  if (Array.isArray(v)) applyRange([v[0], v[1]]);
                }}
              />
              <div className="flex justify-between text-xs text-muted-foreground tabular-nums">
                <span>0:00</span>
                <span>{formatTime(duration)}</span>
              </div>
            </div>
          ) : (
            <Alert variant="info">
              Video length unknown — enter timestamps manually.
            </Alert>
          )}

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
            <div className="ml-auto text-sm text-muted-foreground tabular-nums">
              Clip length: {formatTime(clipLength)}
              {clipLength > maxClipSeconds && (
                <span className="ml-2 text-destructive">
                  (max {formatTime(maxClipSeconds)})
                </span>
              )}
            </div>
          </div>

          {hasEmbed && (
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFromPlayhead("start")}
              >
                Start at Playhead
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setFromPlayhead("end")}
              >
                End at Playhead
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => playerRef.current?.seekTo(start)}
              >
                Preview Start
              </Button>
            </div>
          )}

          <div className="border-t pt-5">
            <OutputSettings
              videoId={video.id}
              startSeconds={start}
              value={output}
              onChange={setOutput}
            />
          </div>

          <div className="flex flex-col gap-2 border-t pt-5">
            {isSignedIn ? (
              <Button
                onClick={submit}
                disabled={
                  creating ||
                  clipLength <= 0 ||
                  clipLength > maxClipSeconds ||
                  !isOutputReady(output)
                }
              >
                {creating ? "Submitting…" : `Create ${formatTime(clipLength)} Clip`}
              </Button>
            ) : (
              <SignInDialog
                triggerVariant="default"
                triggerClassName="w-full"
                triggerLabel={`Sign In to Create ${formatTime(clipLength)} Clip`}
                description="Create an account or sign in to render and publish your clip."
              />
            )}
            <p className="text-center text-xs text-muted-foreground">
              {output.mode === "vertical"
                ? "Vertical clips are re-encoded to 1080×1920 and take a little longer to process."
                : "Clips keep original quality and may include a few extra seconds around your selection."}
            </p>
            <div aria-live="polite">
              {error && <Alert variant="error">{error}</Alert>}
            </div>
          </div>

          {clip && (
            <div className="border-t pt-5">
              <ClipProgress clip={clip} timedOut={timedOut} />
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function ClipProgress({ clip, timedOut }: { clip: Clip; timedOut: boolean }) {
  const pending = clip.status === "queued" || clip.status === "processing";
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
    <div className="flex flex-col gap-3">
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
          {STATUS_LABELS[clip.status]}
        </Badge>
        {pending && !timedOut && (
          <span className="text-sm text-muted-foreground">
            Extracting your clip — this usually takes a few seconds…
          </span>
        )}
      </div>

      {pending && !timedOut && (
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

      {pending && timedOut && (
        <>
          <p className="text-sm text-muted-foreground">
            This is taking longer than expected. Your clip is still being
            processed — check back later.
          </p>
          <div className="flex flex-wrap gap-2">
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

      {clip.status === "failed" && (
        <Alert variant="error">{clip.error ?? "Clip failed"}</Alert>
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
            <ShareDialog clip={clip} />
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
    </div>
  );
}

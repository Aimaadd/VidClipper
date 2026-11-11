"use client";

import { Radio } from "@base-ui/react/radio";
import { RadioGroup } from "@base-ui/react/radio-group";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import {
  cancelPublish,
  connectUrl,
  listClipPublishes,
  listConnections,
  publishClip,
  type Clip,
  type Connection,
  type PublishJob,
  type PublishTarget,
} from "@/lib/api";
import {
  DEFAULT_TIKTOK_PRIVACY,
  PUBLISH_POLL_INTERVAL_MS,
  PUBLISH_STATUS_LABELS,
  PUBLISH_TARGETS,
  TARGET_LABELS,
  TIKTOK_PRIVACY_OPTIONS,
  buildPublishPayload,
  connectionFor,
  defaultScheduleTime,
  formatScheduleTime,
  isAwaitingSchedule,
  isPublishable,
  localInputToIso,
  shouldContinuePollingPublishes,
  toLocalInputValue,
  type TikTokPrivacy,
} from "@/lib/share";

const SEGMENT_GROUP = "flex rounded-lg bg-muted p-0.5";
const SEGMENT_ITEM =
  "rounded-md px-3 py-1 text-sm font-medium text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 data-checked:bg-background data-checked:text-foreground data-checked:shadow-sm dark:data-checked:bg-input/60";

interface RowState {
  selected: boolean;
  text: string;
  privacy: TikTokPrivacy;
}

function initialRows(): Record<PublishTarget, RowState> {
  return Object.fromEntries(
    PUBLISH_TARGETS.map((t) => [
      t,
      { selected: false, text: "", privacy: DEFAULT_TIKTOK_PRIVACY },
    ]),
  ) as Record<PublishTarget, RowState>;
}

/** Publish a completed clip to the connected platforms. */
export function ShareDialog({ clip }: { clip: Clip }) {
  const [open, setOpen] = useState(false);
  const [connections, setConnections] = useState<Connection[] | null>(null);
  const [connectionsError, setConnectionsError] = useState(false);
  const [rows, setRows] = useState(initialRows);
  const [publishing, setPublishing] = useState(false);
  const [publishError, setPublishError] = useState<string | null>(null);
  // Jobs created by the last publish; polling refreshes this same list.
  const [submitted, setSubmitted] = useState<PublishJob[] | null>(null);
  const [jobs, setJobs] = useState<PublishJob[] | null>(null);
  const [pollTimedOut, setPollTimedOut] = useState(false);
  const [when, setWhen] = useState<"now" | "later">("now");
  const [scheduleValue, setScheduleValue] = useState(() =>
    toLocalInputValue(defaultScheduleTime()),
  );
  // Refreshed from event handlers (never read the clock during render).
  const [nowMs, setNowMs] = useState(() => Date.now());
  const scheduledIso = when === "later" ? localInputToIso(scheduleValue) : null;
  const scheduleInvalid =
    when === "later" && (scheduledIso === null || new Date(scheduledIso).getTime() <= nowMs);

  const loadConnections = useCallback(async () => {
    setConnectionsError(false);
    try {
      setConnections(await listConnections());
    } catch {
      setConnections(null);
      setConnectionsError(true);
    }
  }, []);

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    setNowMs(Date.now());
    // Refresh on every open: an account may have just been connected.
    if (next) void loadConnections();
  };

  // Poll the publish jobs created by the last submit until they all settle
  // or the timeout cutoff passes (same shape as usePollClip).
  useEffect(() => {
    if (!submitted || !shouldContinuePollingPublishes(submitted, 0)) return;

    const ids = new Set(submitted.map((j) => j.id));
    const startedAt = Date.now();
    let current = submitted;

    const interval = setInterval(async () => {
      if (!shouldContinuePollingPublishes(current, Date.now() - startedAt)) {
        clearInterval(interval);
        if (shouldContinuePollingPublishes(current, 0)) setPollTimedOut(true);
        return;
      }
      try {
        const all = await listClipPublishes(clip.id);
        const mine = all.filter((j) => ids.has(j.id));
        // The list may lag right after the POST; keep the last known jobs.
        if (mine.length > 0) {
          current = mine;
          setJobs(mine);
        }
        if (!shouldContinuePollingPublishes(current, 0)) clearInterval(interval);
      } catch {
        // transient polling error; keep trying until the cutoff
      }
    }, PUBLISH_POLL_INTERVAL_MS);

    return () => clearInterval(interval);
  }, [submitted, clip.id]);

  const setRow = (target: PublishTarget, patch: Partial<RowState>) => {
    setRows((prev) => ({ ...prev, [target]: { ...prev[target], ...patch } }));
  };

  const selectedCount = PUBLISH_TARGETS.filter((t) => rows[t].selected).length;

  const submitPublish = async () => {
    setPublishing(true);
    setPublishError(null);
    setPollTimedOut(false);
    try {
      const payload = buildPublishPayload(
        PUBLISH_TARGETS.map((target) => ({ target, ...rows[target] })),
      );
      const created = await publishClip(clip.id, payload, scheduledIso);
      setSubmitted(created);
      setJobs(created);
    } catch (e) {
      setPublishError(e instanceof Error ? e.message : "Failed to publish");
    } finally {
      setPublishing(false);
    }
  };

  const cancel = async (job: PublishJob) => {
    try {
      const updated = await cancelPublish(job.id);
      setJobs((prev) => prev?.map((j) => (j.id === updated.id ? updated : j)) ?? null);
    } catch (e) {
      setPublishError(e instanceof Error ? e.message : "Could not cancel the post");
    }
  };

  const platformsLabel = `${selectedCount} ${selectedCount === 1 ? "Platform" : "Platforms"}`;
  const submitLabel = publishing
    ? when === "later"
      ? "Scheduling…"
      : "Publishing…"
    : selectedCount === 0
      ? when === "later"
        ? "Schedule"
        : "Publish"
      : when === "later"
        ? `Schedule on ${platformsLabel}`
        : `Publish to ${platformsLabel}`;

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger render={<Button variant="outline" />}>
        Publish to Platforms
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Publish Clip</DialogTitle>
          <DialogDescription>
            Publish this clip to your connected accounts now, or schedule it.
          </DialogDescription>
        </DialogHeader>

        {connections === null && !connectionsError && (
          <p className="text-sm text-muted-foreground">Loading accounts…</p>
        )}
        {connectionsError && (
          <div className="flex items-center gap-2">
            <p className="text-sm text-destructive">
              Could not load connected accounts.
            </p>
            <Button variant="ghost" size="xs" onClick={loadConnections}>
              Retry
            </Button>
          </div>
        )}

        {connections && (
          <div className="flex flex-col">
            {PUBLISH_TARGETS.map((target) => (
              <PlatformRow
                key={target}
                target={target}
                connection={connectionFor(connections, target)}
                row={rows[target]}
                onRowChange={(patch) => setRow(target, patch)}
              />
            ))}
          </div>
        )}

        {connections && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
              <RadioGroup
                aria-label="When to post"
                className={SEGMENT_GROUP}
                value={when}
                onValueChange={(next) => {
                  setWhen(next as "now" | "later");
                  setNowMs(Date.now());
                }}
              >
                <Radio.Root value="now" className={SEGMENT_ITEM}>
                  Now
                </Radio.Root>
                <Radio.Root value="later" className={SEGMENT_ITEM}>
                  Later
                </Radio.Root>
              </RadioGroup>
              {when === "later" && (
                <Input
                  type="datetime-local"
                  aria-label="Post at"
                  value={scheduleValue}
                  min={toLocalInputValue(new Date(nowMs))}
                  onChange={(e) => {
                    setScheduleValue(e.target.value);
                    setNowMs(Date.now());
                  }}
                  aria-invalid={scheduleInvalid}
                  className="w-auto"
                />
              )}
            </div>
            {when === "later" && (
              <p className="text-xs text-muted-foreground">
                {scheduleInvalid
                  ? "Pick a time in the future."
                  : "VidClipper posts at this time, so keep the app running until then."}
              </p>
            )}
            <Button
              onClick={submitPublish}
              disabled={publishing || selectedCount === 0 || scheduleInvalid}
            >
              {submitLabel}
            </Button>
            <div aria-live="polite">
              {publishError && (
                <p className="text-sm text-destructive">{publishError}</p>
              )}
            </div>
          </div>
        )}

        {jobs && jobs.length > 0 && (
          <div className="flex flex-col gap-2 border-t pt-4" aria-live="polite">
            {jobs.map((job) => (
              <div key={job.id} className="flex min-h-7 items-center gap-2 text-sm">
                <Badge
                  variant={
                    job.status === "completed"
                      ? "default"
                      : job.status === "failed"
                        ? "destructive"
                        : "secondary"
                  }
                >
                  {isAwaitingSchedule(job) ? "Scheduled" : PUBLISH_STATUS_LABELS[job.status]}
                </Badge>
                <span>{TARGET_LABELS[job.target]}</span>
                {isAwaitingSchedule(job) && (
                  <>
                    <span className="text-muted-foreground">
                      {formatScheduleTime(job.scheduled_at!)}
                    </span>
                    <Button
                      variant="ghost"
                      size="xs"
                      className="ml-auto"
                      onClick={() => void cancel(job)}
                    >
                      Cancel
                    </Button>
                  </>
                )}
                {job.status === "completed" && job.external_url && (
                  <a
                    href={job.external_url}
                    target="_blank"
                    rel="noreferrer"
                    className="text-primary underline underline-offset-4"
                  >
                    View Post
                  </a>
                )}
                {job.status === "failed" && (
                  <span className="text-destructive">
                    {job.error ?? "Failed"}
                  </span>
                )}
              </div>
            ))}
            {pollTimedOut && (
              <p className="text-sm text-muted-foreground">
                Still working — your posts will keep processing in the
                background.
              </p>
            )}
          </div>
        )}

      </DialogContent>
    </Dialog>
  );
}

function PlatformRow({
  target,
  connection,
  row,
  onRowChange,
}: {
  target: PublishTarget;
  connection: Connection;
  row: RowState;
  onRowChange: (patch: Partial<RowState>) => void;
}) {
  const publishable = isPublishable(connection);
  const connectAction = connection.configured ? (
    <Button
      variant="outline"
      size="sm"
      nativeButton={false}
      render={<a href={connectUrl(target)} />}
    >
      {connection.connected ? "Reconnect to Allow Posting" : "Connect"}
    </Button>
  ) : (
    <Button variant="outline" size="sm" nativeButton={false} render={<Link href="/accounts" />}>
      Set Up
    </Button>
  );

  return (
    <div className="flex flex-col gap-2.5 border-t py-3 first:border-t-0 first:pt-0 last:pb-0">
      <div className="flex min-h-7 items-center gap-2.5">
        {publishable ? (
          <label className="flex items-center gap-2.5 text-sm font-medium">
            <Checkbox
              checked={row.selected}
              onCheckedChange={(checked) =>
                onRowChange({ selected: checked === true })
              }
            />
            {TARGET_LABELS[target]}
          </label>
        ) : (
          <span className="text-sm font-medium">{TARGET_LABELS[target]}</span>
        )}
        {connection.username && (
          <span className="truncate text-xs text-muted-foreground">
            {connection.username}
          </span>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          {!publishable && connectAction}
        </div>
      </div>

      {publishable && row.selected && (
        <div className="flex flex-col gap-2 pl-6.5">
          <Input
            value={row.text}
            onChange={(e) => onRowChange({ text: e.target.value })}
            placeholder={target === "youtube" ? "Title (optional)" : "Caption (optional)"}
            aria-label={
              target === "youtube"
                ? `Title for ${TARGET_LABELS[target]}`
                : `Caption for ${TARGET_LABELS[target]}`
            }
            autoComplete="off"
          />
          {target === "tiktok" && (
            <div className="flex flex-col gap-1">
              <label className="flex items-center gap-2 text-sm">
                Privacy
                <select
                  value={row.privacy}
                  onChange={(e) =>
                    onRowChange({ privacy: e.target.value as TikTokPrivacy })
                  }
                  className="h-8 rounded-lg border border-input bg-background px-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 dark:bg-input/30"
                >
                  {TIKTOK_PRIVACY_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </label>
              <p className="text-xs text-muted-foreground">
                TikTok may force clips from unaudited apps to private.
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

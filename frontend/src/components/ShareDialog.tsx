"use client";

import { SignedIn, SignedOut, SignInButton, useClerk } from "@clerk/nextjs";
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
  disconnectInstagram,
  instagramConnectUrl,
  listClipPublishes,
  listConnections,
  publishClip,
  type Clip,
  type Connection,
  type PublishJob,
  type PublishTarget,
} from "@/lib/api";
import { useAuthToken } from "@/lib/auth-context";
import {
  DEFAULT_TIKTOK_PRIVACY,
  PUBLISH_POLL_INTERVAL_MS,
  PUBLISH_STATUS_LABELS,
  PUBLISH_TARGETS,
  TARGET_LABELS,
  TIKTOK_PRIVACY_OPTIONS,
  buildPublishPayload,
  connectionFor,
  isPublishSettled,
  isPublishable,
  shouldContinuePollingPublishes,
  xIntentUrl,
  type TikTokPrivacy,
} from "@/lib/share";

const clerkEnabled = !!process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY;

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

function shareUrlFor(clip: Clip): string {
  return typeof window !== "undefined"
    ? `${window.location.origin}/c/${clip.share_slug}`
    : `/c/${clip.share_slug}`;
}

/**
 * Share button for a completed clip. Signed-in users get the publish dialog;
 * signed-out users are prompted to sign in first; when Clerk is not
 * configured the dialog only offers the zero-auth copy-link and X intent.
 */
export function ShareDialog({ clip }: { clip: Clip }) {
  if (!clerkEnabled) return <LinkOnlyShareDialog clip={clip} />;
  return (
    <>
      <SignedIn>
        <PublishShareDialog clip={clip} />
      </SignedIn>
      <SignedOut>
        <SignInButton mode="modal">
          <Button variant="outline">Share to Platforms</Button>
        </SignInButton>
      </SignedOut>
    </>
  );
}

/** Copy-link and X-intent sharing, used with and without publish support. */
function ShareLinkActions({ clip }: { clip: Clip }) {
  const [copied, setCopied] = useState(false);
  const shareUrl = shareUrlFor(clip);

  const copyShareLink = async () => {
    await navigator.clipboard.writeText(shareUrl);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" onClick={copyShareLink}>
        <span aria-live="polite">{copied ? "Copied" : "Copy Link"}</span>
      </Button>
      <Button
        variant="outline"
        size="sm"
        nativeButton={false}
        render={
          <a
            href={xIntentUrl(shareUrl, clip.video.title ?? undefined)}
            target="_blank"
            rel="noreferrer"
          />
        }
      >
        Post on X
      </Button>
    </div>
  );
}

/** Fallback when Clerk is not configured: link sharing only. */
function LinkOnlyShareDialog({ clip }: { clip: Clip }) {
  return (
    <Dialog>
      <DialogTrigger render={<Button variant="outline" />}>
        Share to Platforms
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Share Clip</DialogTitle>
          <DialogDescription>
            Sign-in is not available, so publish directly with a link instead.
          </DialogDescription>
        </DialogHeader>
        <ShareLinkActions clip={clip} />
      </DialogContent>
    </Dialog>
  );
}

function PublishShareDialog({ clip }: { clip: Clip }) {
  const { getToken } = useAuthToken();
  const clerk = useClerk();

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

  const loadConnections = useCallback(async () => {
    setConnectionsError(false);
    try {
      setConnections(await listConnections(await getToken()));
    } catch {
      setConnections(null);
      setConnectionsError(true);
    }
  }, [getToken]);

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    // Refresh on every open: the user may have just linked an account.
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
        if (!current.every((j) => isPublishSettled(j.status))) {
          setPollTimedOut(true);
        }
        return;
      }
      try {
        const all = await listClipPublishes(clip.id, await getToken());
        const mine = all.filter((j) => ids.has(j.id));
        // The list may lag right after the POST; keep the last known jobs.
        if (mine.length > 0) {
          current = mine;
          setJobs(mine);
        }
        if (current.every((j) => isPublishSettled(j.status))) {
          clearInterval(interval);
        }
      } catch {
        // transient polling error; keep trying until the cutoff
      }
    }, PUBLISH_POLL_INTERVAL_MS);

    return () => clearInterval(interval);
  }, [submitted, clip.id, getToken]);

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
      const created = await publishClip(clip.id, payload, await getToken());
      setSubmitted(created);
      setJobs(created);
    } catch (e) {
      setPublishError(e instanceof Error ? e.message : "Failed to publish");
    } finally {
      setPublishing(false);
    }
  };

  const disconnectIg = async () => {
    try {
      await disconnectInstagram(await getToken());
      await loadConnections();
    } catch {
      setConnectionsError(true);
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger render={<Button variant="outline" />}>
        Share to Platforms
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Share Clip</DialogTitle>
          <DialogDescription>
            Publish this clip to your connected accounts, or share it with a
            link.
          </DialogDescription>
        </DialogHeader>

        {connections === null && !connectionsError && (
          <p className="text-sm text-muted-foreground">Loading your accounts…</p>
        )}
        {connectionsError && (
          <div className="flex items-center gap-2">
            <p className="text-sm text-destructive">
              Could not load your connected accounts.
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
                onOpenProfile={() => clerk.openUserProfile()}
                onDisconnectInstagram={disconnectIg}
              />
            ))}
          </div>
        )}

        {connections && (
          <div className="flex flex-col gap-2">
            <Button
              onClick={submitPublish}
              disabled={publishing || selectedCount === 0}
            >
              {publishing
                ? "Publishing…"
                : selectedCount > 0
                  ? `Publish to ${selectedCount} ${selectedCount === 1 ? "Platform" : "Platforms"}`
                  : "Publish"}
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
              <div key={job.id} className="flex items-center gap-2 text-sm">
                <Badge
                  variant={
                    job.status === "completed"
                      ? "default"
                      : job.status === "failed"
                        ? "destructive"
                        : "secondary"
                  }
                >
                  {PUBLISH_STATUS_LABELS[job.status]}
                </Badge>
                <span>{TARGET_LABELS[job.target]}</span>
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

        <div className="flex flex-col gap-2 border-t pt-4">
          <p className="text-sm text-muted-foreground">
            Or share without connecting anything:
          </p>
          <ShareLinkActions clip={clip} />
        </div>
      </DialogContent>
    </Dialog>
  );
}

function PlatformRow({
  target,
  connection,
  row,
  onRowChange,
  onOpenProfile,
  onDisconnectInstagram,
}: {
  target: PublishTarget;
  connection: Connection;
  row: RowState;
  onRowChange: (patch: Partial<RowState>) => void;
  onOpenProfile: () => void;
  onDisconnectInstagram: () => void;
}) {
  const publishable = isPublishable(connection);
  const isInstagram = target === "instagram";
  // Instagram connects through the API's OAuth redirect; the Clerk providers
  // (Google/TikTok/X…) are linked in Clerk's own profile modal.
  const connectAction = isInstagram ? (
    <Button
      variant="outline"
      size="sm"
      nativeButton={false}
      render={<a href={instagramConnectUrl()} />}
    >
      {connection.connected ? "Reconnect to Allow Posting" : "Connect"}
    </Button>
  ) : (
    <Button variant="outline" size="sm" onClick={onOpenProfile}>
      {connection.connected ? "Reconnect to Allow Posting" : "Connect"}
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
          {isInstagram && connection.connected && (
            <Button variant="ghost" size="xs" onClick={onDisconnectInstagram}>
              Disconnect
            </Button>
          )}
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

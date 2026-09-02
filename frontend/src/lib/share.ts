import type {
  Connection,
  PublishJob,
  PublishRequestTarget,
  PublishStatus,
  PublishTarget,
} from "@/lib/api";

/** Display order of the platform rows in the Share dialog. */
export const PUBLISH_TARGETS: readonly PublishTarget[] = [
  "youtube",
  "tiktok",
  "x",
  "instagram",
];

export const TARGET_LABELS: Record<PublishTarget, string> = {
  youtube: "YouTube Shorts",
  tiktok: "TikTok",
  x: "X",
  instagram: "Instagram Reels",
};

export type TikTokPrivacy =
  | "PUBLIC_TO_EVERYONE"
  | "MUTUAL_FOLLOW_FRIENDS"
  | "SELF_ONLY";

export const TIKTOK_PRIVACY_OPTIONS: readonly {
  value: TikTokPrivacy;
  label: string;
}[] = [
  { value: "PUBLIC_TO_EVERYONE", label: "Public" },
  { value: "MUTUAL_FOLLOW_FRIENDS", label: "Friends" },
  { value: "SELF_ONLY", label: "Private" },
];

export const DEFAULT_TIKTOK_PRIVACY: TikTokPrivacy = "PUBLIC_TO_EVERYONE";

export const PUBLISH_STATUS_LABELS: Record<PublishStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Ready",
  failed: "Failed",
};

/**
 * Connection state for a target; targets the API has never seen resolve to
 * a plain "not connected" row so the dialog can render every platform.
 */
export function connectionFor(
  connections: readonly Connection[],
  target: PublishTarget,
): Connection {
  return (
    connections.find((c) => c.target === target) ?? {
      target,
      connected: false,
      can_publish: false,
      username: null,
    }
  );
}

/** Connected with a scope that allows posting — i.e. selectable for publish. */
export function isPublishable(connection: Connection): boolean {
  return connection.connected && connection.can_publish;
}

export function publishableTargets(
  connections: readonly Connection[],
): PublishTarget[] {
  return PUBLISH_TARGETS.filter((t) =>
    isPublishable(connectionFor(connections, t)),
  );
}

/** Per-target form state the dialog collects before publishing. */
export interface TargetSelection {
  target: PublishTarget;
  selected: boolean;
  /** Title for YouTube, caption for every other platform. */
  text: string;
  /** Only meaningful for TikTok. */
  privacy: TikTokPrivacy;
}

/**
 * Builds the publish request body from the dialog form state: only selected
 * targets, text mapped to title (YouTube) or caption (others), privacy only
 * for TikTok, and blank text omitted entirely.
 */
export function buildPublishPayload(
  selections: readonly TargetSelection[],
): PublishRequestTarget[] {
  return selections
    .filter((s) => s.selected)
    .map((s) => {
      const text = s.text.trim();
      const entry: PublishRequestTarget = { target: s.target };
      if (text) {
        if (s.target === "youtube") entry.title = text;
        else entry.caption = text;
      }
      if (s.target === "tiktok") entry.privacy = s.privacy;
      return entry;
    });
}

/** X web intent — the zero-connection sharing fallback. */
export function xIntentUrl(shareUrl: string, text?: string): string {
  const url = new URL("https://x.com/intent/tweet");
  url.searchParams.set("url", shareUrl);
  const trimmed = text?.trim();
  if (trimmed) url.searchParams.set("text", trimmed);
  return url.toString();
}

export const PUBLISH_POLL_INTERVAL_MS = 2_000;
export const PUBLISH_POLL_TIMEOUT_MS = 2 * 60_000;

export function isPublishSettled(status: PublishStatus): boolean {
  return status === "completed" || status === "failed";
}

/**
 * Publish polling continues while at least one job is still pending and the
 * timeout cutoff has not been reached. An empty job list has nothing to
 * poll for.
 */
export function shouldContinuePollingPublishes(
  jobs: readonly PublishJob[],
  elapsedMs: number,
): boolean {
  if (jobs.length === 0) return false;
  if (jobs.every((j) => isPublishSettled(j.status))) return false;
  return elapsedMs < PUBLISH_POLL_TIMEOUT_MS;
}

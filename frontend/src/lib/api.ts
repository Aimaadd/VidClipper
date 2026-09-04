import type { RenderSpec } from "@/lib/render-spec";

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type { RenderSpec } from "@/lib/render-spec";

export type Platform = "youtube" | "twitch" | "kick";
export type ClipStatus = "queued" | "processing" | "completed" | "failed";
/** Coarse progress reported by the worker while a clip is processing. */
export type ClipPhase = "downloading" | "rendering" | "uploading";

export interface Video {
  id: string;
  platform: Platform;
  source_url: string;
  source_id: string;
  title: string | null;
  duration_seconds: number | null;
  thumbnail_url: string | null;
  channel: string | null;
}

export interface Clip {
  id: string;
  share_slug: string;
  status: ClipStatus;
  start_seconds: number;
  end_seconds: number;
  error: string | null;
  clip_url: string | null;
  /** Poster frame for the finished clip; null until generated/after expiry. */
  thumbnail_url?: string | null;
  /** Present while queued/processing when the worker reports progress. */
  phase?: ClipPhase | null;
  created_at: string;
  video: Video;
  /** Optional: set by the API once lifecycle expiry is tracked server-side. */
  expired?: boolean;
}

/** Public app configuration served by GET /api/config. */
export interface AppConfig {
  max_clip_seconds: number;
  clip_retention_days: number;
}

/** Used until /api/config answers, and when it is unreachable (offline/tests). */
export const DEFAULT_APP_CONFIG: AppConfig = {
  max_clip_seconds: 300,
  clip_retention_days: 30,
};

/** Social platform a clip can be published to. */
export type PublishTarget = "youtube" | "tiktok" | "x" | "instagram";
export type PublishStatus = "queued" | "processing" | "completed" | "failed";

export interface Connection {
  target: PublishTarget;
  connected: boolean;
  can_publish: boolean;
  username: string | null;
}

/** One entry of the POST /api/clips/{id}/publish request body. */
export interface PublishRequestTarget {
  target: PublishTarget;
  title?: string;
  caption?: string;
  privacy?: string;
}

export interface PublishJob {
  id: string;
  target: PublishTarget;
  status: PublishStatus;
  external_url: string | null;
  error: string | null;
  created_at: string;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  token?: string | null,
): Promise<T> {
  const headers: Record<string, string> = {
    // Only requests with a body carry Content-Type: setting it on GETs turns
    // them into non-simple CORS requests and forces a preflight per call.
    ...(init.body != null ? { "Content-Type": "application/json" } : {}),
    ...(init.headers as Record<string, string>),
  };
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const res = await fetch(`${API_URL}${path}`, { ...init, headers });
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") detail = body.detail;
    } catch {
      // non-JSON error body; keep statusText
    }
    throw new ApiError(res.status, detail);
  }
  // 204 No Content (e.g. DELETE endpoints) has no body to parse.
  if (res.status === 204) return undefined as T;
  return res.json();
}

// One config fetch per page load, shared by every caller. Failures resolve
// to the defaults but clear the cache so a later call can retry.
let appConfigPromise: Promise<AppConfig> | null = null;

export function getAppConfig(): Promise<AppConfig> {
  appConfigPromise ??= request<AppConfig>("/api/config").catch(() => {
    appConfigPromise = null;
    return DEFAULT_APP_CONFIG;
  });
  return appConfigPromise;
}

export function resolveVideo(url: string): Promise<Video> {
  return request<Video>("/api/videos/resolve", {
    method: "POST",
    body: JSON.stringify({ url }),
  });
}

export function createClip(
  videoId: string,
  startSeconds: number,
  endSeconds: number,
  token?: string | null,
  renderSpec?: RenderSpec | null,
): Promise<Clip> {
  return request<Clip>(
    "/api/clips",
    {
      method: "POST",
      body: JSON.stringify({
        video_id: videoId,
        start_seconds: startSeconds,
        end_seconds: endSeconds,
        // Omitted entirely for the original 16:9 stream-copy path.
        ...(renderSpec ? { render_spec: renderSpec } : {}),
      }),
    },
    token,
  );
}

/**
 * URL of a JPEG of the source frame at time t, used as the backdrop for
 * drawing crop regions. Whole seconds only, so scrubbing hits the cache.
 */
export function frameUrl(videoId: string, tSeconds: number): string {
  const t = Math.max(0, Math.floor(tSeconds));
  return `${API_URL}/api/videos/${videoId}/frame?t=${t}`;
}

export function getClip(clipId: string, token?: string | null): Promise<Clip> {
  // Owned clips 404 without the owner's token, so polls must send it.
  return request<Clip>(`/api/clips/${clipId}`, {}, token);
}

export function getSharedClip(slug: string): Promise<Clip> {
  return request<Clip>(`/api/clips/share/${slug}`);
}

export function listMyClips(token: string): Promise<Clip[]> {
  return request<Clip[]>("/api/clips/mine", {}, token);
}

export function listConnections(token: string | null): Promise<Connection[]> {
  return request<Connection[]>("/api/connections", {}, token);
}

export function publishClip(
  clipId: string,
  targets: PublishRequestTarget[],
  token: string | null,
): Promise<PublishJob[]> {
  return request<PublishJob[]>(
    `/api/clips/${clipId}/publish`,
    { method: "POST", body: JSON.stringify({ targets }) },
    token,
  );
}

export function listClipPublishes(
  clipId: string,
  token: string | null,
): Promise<PublishJob[]> {
  return request<PublishJob[]>(`/api/clips/${clipId}/publishes`, {}, token);
}

export function disconnectInstagram(token: string | null): Promise<void> {
  return request<void>("/api/connections/instagram", { method: "DELETE" }, token);
}

/**
 * Instagram connects via an API-side OAuth redirect, not XHR, so this is a
 * plain URL to navigate to. Auth rides on session cookies (same-site
 * deploys); an Authorization header cannot be attached to a top-level
 * navigation.
 */
export function instagramConnectUrl(): string {
  return `${API_URL}/api/connect/instagram`;
}

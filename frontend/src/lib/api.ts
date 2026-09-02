import type { RenderSpec } from "@/lib/render-spec";

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type { RenderSpec } from "@/lib/render-spec";

export type Platform = "youtube" | "twitch" | "kick";
export type ClipStatus = "queued" | "processing" | "completed" | "failed";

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
  created_at: string;
  video: Video;
  /** Optional: set by the API once lifecycle expiry is tracked server-side. */
  expired?: boolean;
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
    "Content-Type": "application/json",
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
  return res.json();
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

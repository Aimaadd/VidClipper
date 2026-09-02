import type { ClipStatus } from "@/lib/api";

/** Human-facing labels for clip statuses. Use wherever a status renders. */
export const STATUS_LABELS: Record<ClipStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Ready",
  failed: "Failed",
};

/**
 * Keyboard large-step (Shift+Arrow / PageUp/PageDown) for the timeline
 * slider: ~1% of the video, but never finer than 5 seconds.
 */
export function sliderLargeStep(durationSeconds: number): number {
  return Math.max(5, Math.round(durationSeconds / 100));
}

export function formatTime(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  const mm = h > 0 ? String(m).padStart(2, "0") : String(m);
  const ss = String(sec).padStart(2, "0");
  return h > 0 ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** Parses "1:23:45", "12:34" or plain seconds into seconds. */
export function parseTime(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parts = trimmed.split(":").map((p) => Number(p));
  if (parts.some((n) => Number.isNaN(n) || n < 0)) return null;
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  return null;
}

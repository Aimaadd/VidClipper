import type { ClipPhase, ClipStatus } from "@/lib/api";

/** Human-facing labels for clip statuses. Use wherever a status renders. */
export const STATUS_LABELS: Record<ClipStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Ready",
  failed: "Failed",
};

/** Human-facing labels for the coarse processing phase of a pending clip. */
export const PHASE_LABELS: Record<ClipPhase, string> = {
  downloading: "Downloading…",
  rendering: "Rendering…",
  uploading: "Uploading…",
};

/**
 * Label for a clip's processing phase, or null when absent/unknown so
 * unexpected server values never render raw.
 */
export function phaseLabel(phase: string | null | undefined): string | null {
  if (!phase || !(phase in PHASE_LABELS)) return null;
  return PHASE_LABELS[phase as ClipPhase];
}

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

/**
 * Parses "1:23:45", "12:34" or plain seconds into seconds.
 *
 * Strict: every component must be finite and non-negative ("Infinity" and
 * "1e999" are rejected), and in m:ss / h:mm:ss forms the trailing minute and
 * second components must be < 60 ("1:99" is rejected). The leading component
 * is unbounded, so "90:00" is 90 minutes and plain "90" is 90 seconds.
 */
export function parseTime(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) return null;
  const parts = trimmed.split(":").map((p) => Number(p));
  if (parts.length > 3) return null;
  if (parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
  if (parts.slice(1).some((n) => n >= 60)) return null;
  if (parts.length === 1) return parts[0];
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  return parts[0] * 3600 + parts[1] * 60 + parts[2];
}

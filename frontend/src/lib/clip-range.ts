/**
 * Pure clamping rules for the clip editor's start/end range. Kept out of the
 * component so the edge cases (sub-second ranges, unknown duration) are unit
 * testable.
 */

/** A clip can never be shorter than this; keeps start strictly before end. */
export const MIN_CLIP_GAP_SECONDS = 0.5;

/**
 * Applies a new start or end value to the current range.
 *
 * Guarantees, in priority order:
 * - start is never negative (even for sub-second ranges near zero);
 * - end stays at least MIN_CLIP_GAP_SECONDS after start;
 * - values are clamped to [0, duration] when the duration is known.
 *   Pass null when the video length is unknown to skip the upper bound.
 */
export function clampClipRange(
  which: "start" | "end",
  value: number,
  current: readonly [number, number],
  durationSeconds: number | null,
): [number, number] {
  const [start, end] = current;
  const upper = durationSeconds ?? Number.POSITIVE_INFINITY;
  const v = Math.min(Math.max(value, 0), upper);

  if (which === "start") {
    const nextStart = Math.max(0, Math.min(v, end - MIN_CLIP_GAP_SECONDS));
    return [nextStart, Math.max(end, nextStart + MIN_CLIP_GAP_SECONDS)];
  }
  return [start, Math.max(v, start + MIN_CLIP_GAP_SECONDS)];
}

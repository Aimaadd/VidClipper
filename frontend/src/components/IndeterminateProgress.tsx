/**
 * Thin indeterminate progress bar: an accent segment sweeping a muted track.
 * The animation lives in globals.css (`.progress-indeterminate`) and is
 * replaced by a static bar under prefers-reduced-motion.
 */
export function IndeterminateProgress({ label }: { label: string }) {
  return (
    <div
      role="progressbar"
      aria-label={label}
      className="h-1 w-full overflow-hidden rounded-full bg-muted"
    >
      <div className="progress-indeterminate h-full w-1/3 rounded-full bg-primary" />
    </div>
  );
}

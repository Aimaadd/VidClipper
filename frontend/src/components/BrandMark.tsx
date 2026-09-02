import { cn } from "@/lib/utils";

/**
 * The VidClipper mark: a play triangle inside selection brackets — the
 * clipping motif. Brackets follow the text color; the triangle takes the
 * brand accent. Kept in sync with app/icon.svg and app/apple-icon.tsx.
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <svg
      viewBox="0 0 32 32"
      aria-hidden="true"
      className={cn("size-5 shrink-0", className)}
    >
      <g fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="square">
        <path d="M10 4.5H5.5V27.5H10" />
        <path d="M22 4.5H26.5V27.5H22" />
      </g>
      <path className="fill-primary" d="M13 10.5L23 16L13 21.5Z" />
    </svg>
  );
}

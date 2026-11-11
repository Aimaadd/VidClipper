import {
  TITLE_BOX_PADDING_RATIO,
  TITLE_FONT_SIZE_RATIO,
  TITLE_SIDE_MARGIN_RATIO,
  TITLE_VERTICAL_MARGIN_RATIO,
  type TitlePosition,
} from "@/lib/render-spec";
import { cn } from "@/lib/utils";

interface Props {
  text: string;
  position: TitlePosition;
  /** Rendered size of the preview frame in CSS pixels. */
  width: number;
  height: number;
}

/**
 * Preview of the burned-in title, sized by the same frame fractions as
 * backend/worker/title.py: white bold text on a translucent black box.
 */
export function TitleOverlay({ text, position, width, height }: Props) {
  const fontSize = Math.min(width, height) * TITLE_FONT_SIZE_RATIO;
  const margin = height * TITLE_VERTICAL_MARGIN_RATIO;
  const padding = Math.max(1, fontSize * TITLE_BOX_PADDING_RATIO);
  return (
    <div
      aria-hidden="true"
      className={cn(
        "pointer-events-none absolute inset-x-0 flex justify-center",
        position === "top" && "top-0",
        position === "center" && "inset-y-0 items-center",
        position === "bottom" && "bottom-0",
      )}
      style={{
        paddingTop: position === "top" ? margin : undefined,
        paddingBottom: position === "bottom" ? margin : undefined,
        paddingInline: width * TITLE_SIDE_MARGIN_RATIO,
      }}
    >
      <span
        className="bg-black/60 text-center leading-tight font-bold whitespace-pre-line text-white [box-decoration-break:clone]"
        style={{ fontSize, padding: `${padding * 0.4}px ${padding}px` }}
      >
        {text}
      </span>
    </div>
  );
}

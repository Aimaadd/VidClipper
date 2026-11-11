"use client";

import Image from "next/image";
import { useEffect, useState } from "react";

import { TitleOverlay } from "@/components/TitleOverlay";
import { frameUrl } from "@/lib/api";
import {
  previewSlots,
  regionImagePlacement,
  type PreviewSlot,
} from "@/lib/preview-geom";
import {
  OUTPUT_HEIGHT,
  OUTPUT_WIDTH,
  type CaptionPreset,
  type Region,
  type Regions,
  type TitlePosition,
  type VerticalLayout,
} from "@/lib/render-spec";
import { cn } from "@/lib/utils";

interface Props {
  videoId: string;
  /** Source time (seconds) of the preview frame — the clip start. */
  time: number;
  layout: VerticalLayout;
  regions: Regions;
  captionsEnabled: boolean;
  captionPreset: CaptionPreset;
  /** Normalized title text; null when there is no title. */
  title: string | null;
  titlePosition: TitlePosition;
}

const PREVIEW_HEIGHT = 260;
const PREVIEW_WIDTH = PREVIEW_HEIGHT * (OUTPUT_WIDTH / OUTPUT_HEIGHT);

/**
 * Live 9:16 composite of the chosen layout, built from the same still frame
 * the region editor shows. Pure CSS: each slot is an overflow-hidden box and
 * the full frame image is scaled/offset inside it so exactly the chosen
 * region shows (geometry mirrors backend/worker/render.py via preview-geom).
 */
export function LayoutPreview({
  videoId,
  time,
  layout,
  regions,
  captionsEnabled,
  captionPreset,
  title,
  titlePosition,
}: Props) {
  // Same debounce as RegionEditor: no frame request per slider tick, and a
  // failed load retries whenever the URL changes.
  const [frameSrc, setFrameSrc] = useState(() => frameUrl(videoId, time));
  const [frameFailed, setFrameFailed] = useState(false);
  useEffect(() => {
    const next = frameUrl(videoId, time);
    const id = setTimeout(() => {
      setFrameSrc(next);
      setFrameFailed(false);
    }, 400);
    return () => clearTimeout(id);
  }, [videoId, time]);

  return (
    <div className="flex flex-col gap-1.5">
      <p className="text-sm font-medium">
        Preview{" "}
        <span className="font-normal text-muted-foreground">— still frame</span>
      </p>
      <div
        role="img"
        aria-label="Preview of the vertical layout, composed from a still frame"
        className="relative shrink-0 overflow-hidden rounded-lg border bg-muted select-none"
        style={{ width: PREVIEW_WIDTH, height: PREVIEW_HEIGHT }}
      >
        {previewSlots(layout, regions).map((slot) => (
          <SlotView
            key={slot.id}
            slot={slot}
            region={regions[slot.key]}
            frameSrc={frameSrc}
            frameFailed={frameFailed}
            onFrameError={() => setFrameFailed(true)}
          />
        ))}
        {captionsEnabled && <CaptionSample preset={captionPreset} />}
        {title && (
          <TitleOverlay
            text={title}
            position={titlePosition}
            width={PREVIEW_WIDTH}
            height={PREVIEW_HEIGHT}
          />
        )}
      </div>
    </div>
  );
}

interface SlotViewProps {
  slot: PreviewSlot;
  region: Region | undefined;
  frameSrc: string;
  frameFailed: boolean;
  onFrameError: () => void;
}

function SlotView({ slot, region, frameSrc, frameFailed, onFrameError }: SlotViewProps) {
  const { rect } = slot;
  const slotStyle = {
    left: `${(rect.left / OUTPUT_WIDTH) * 100}%`,
    top: `${(rect.top / OUTPUT_HEIGHT) * 100}%`,
    width: `${(rect.width / OUTPUT_WIDTH) * 100}%`,
    height: `${(rect.height / OUTPUT_HEIGHT) * 100}%`,
  };

  if (frameFailed || !region) {
    // Neutral placeholder that still communicates the layout's structure.
    return (
      <div
        aria-hidden="true"
        className={cn(
          "absolute",
          slot.key === "camera"
            ? "bg-muted-foreground/40"
            : "bg-muted-foreground/20",
          slot.id === "foreground" && "bg-muted-foreground/30",
        )}
        style={slotStyle}
      />
    );
  }

  const img = regionImagePlacement(region, rect.width, rect.height, slot.fit);
  return (
    <div className="absolute overflow-hidden" style={slotStyle}>
      <Image
        src={frameSrc}
        alt=""
        width={1280}
        height={720}
        unoptimized
        draggable={false}
        onError={onFrameError}
        className={cn(
          "pointer-events-none absolute max-w-none object-fill",
          // Slight scale hides the transparent fringe blur() leaves at edges.
          slot.blur && "scale-105 blur-[6px]",
        )}
        style={{
          left: `${(img.left / rect.width) * 100}%`,
          top: `${(img.top / rect.height) * 100}%`,
          width: `${(img.width / rect.width) * 100}%`,
          height: `${(img.height / rect.height) * 100}%`,
        }}
      />
    </div>
  );
}

/** Rough visual stand-in for the burned-in caption presets. */
function CaptionSample({ preset }: { preset: CaptionPreset }) {
  if (preset === "bold_center") {
    return (
      <div className="pointer-events-none absolute inset-0 flex items-center justify-center px-3">
        <span className="text-center text-sm leading-tight font-extrabold text-white uppercase [text-shadow:0_1px_3px_rgb(0_0_0/0.85)]">
          Sample captions
        </span>
      </div>
    );
  }
  return (
    <div className="pointer-events-none absolute inset-x-0 bottom-[9%] flex justify-center px-2">
      <span
        className={cn(
          "text-center text-[11px] leading-tight text-white [text-shadow:0_1px_2px_rgb(0_0_0/0.85)]",
          preset === "karaoke_bottom" ? "font-bold" : "font-medium",
        )}
      >
        {preset === "karaoke_bottom" ? (
          <>
            <span className="text-primary">Sample</span> captions
          </>
        ) : (
          "Sample captions"
        )}
      </span>
    </div>
  );
}

"use client";

import Image from "next/image";
import { useEffect, useRef, useState } from "react";

import { frameUrl } from "@/lib/api";
import {
  REQUIRED_REGIONS,
  moveRegion,
  regionAspect,
  resizeRegion,
  type Region,
  type RegionKey,
  type Regions,
  type ResizeCorner,
  type VerticalLayout,
} from "@/lib/render-spec";
import { cn } from "@/lib/utils";

const REGION_LABELS: Record<RegionKey, string> = {
  screen: "Screen",
  camera: "Camera",
};

/** Normalized distance one arrow-key press moves or resizes a region. */
const KEYBOARD_STEP = 0.01;

interface Props {
  videoId: string;
  /** Source time (seconds) of the preview frame — the clip start. */
  time: number;
  layout: VerticalLayout;
  regions: Regions;
  onRegionChange: (key: RegionKey, region: Region) => void;
}

/**
 * Preview frame with draggable/resizable crop regions. The box is fixed at
 * 16:9 and the frame is stretched to fill it, so normalized [0,1] coordinates
 * always map linearly onto the source frame.
 */
export function RegionEditor({ videoId, time, layout, regions, onRegionChange }: Props) {
  const frameRef = useRef<HTMLDivElement>(null);

  // Debounce scrubbing so we do not request a frame per slider tick, and
  // retry a previously failed load whenever the URL changes.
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

  const keys = REQUIRED_REGIONS[layout];
  // Dimming outside the box only reads clearly with a single region.
  const dimOutside = keys.length === 1;

  return (
    <div className="flex flex-col gap-1.5">
      <div
        ref={frameRef}
        className="relative aspect-video w-full touch-none overflow-hidden rounded-lg border bg-muted select-none"
      >
        {frameFailed ? (
          <div className="absolute inset-0 flex items-center justify-center">
            <span className="text-xs text-muted-foreground">
              Frame preview unavailable
            </span>
          </div>
        ) : (
          <Image
            src={frameSrc}
            alt=""
            width={1280}
            height={720}
            unoptimized
            draggable={false}
            onError={() => setFrameFailed(true)}
            className="pointer-events-none absolute inset-0 h-full w-full object-fill"
          />
        )}
        {keys.map(
          (key) =>
            regions[key] && (
              <RegionBox
                key={key}
                label={REGION_LABELS[key]}
                region={regions[key]}
                aspect={regionAspect(layout, key)}
                dimOutside={dimOutside}
                frameRef={frameRef}
                onChange={(r) => onRegionChange(key, r)}
              />
            ),
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        Drag a box to reposition it; drag a corner to resize. With a box
        focused, arrow keys move it and Shift+arrows resize it.
        {keys.some((key) => regionAspect(layout, key) !== null) &&
          " Boxes keep their output shape while resizing."}
      </p>
    </div>
  );
}

const CORNERS: readonly { corner: ResizeCorner; className: string }[] = [
  { corner: "nw", className: "top-0 left-0 cursor-nwse-resize" },
  { corner: "ne", className: "top-0 right-0 cursor-nesw-resize" },
  { corner: "sw", className: "bottom-0 left-0 cursor-nesw-resize" },
  { corner: "se", className: "bottom-0 right-0 cursor-nwse-resize" },
];

interface RegionBoxProps {
  label: string;
  region: Region;
  /** Locked normalized w/h from regionAspect, or null for free resizing. */
  aspect: number | null;
  dimOutside: boolean;
  frameRef: React.RefObject<HTMLDivElement | null>;
  onChange: (region: Region) => void;
}

function RegionBox({
  label,
  region,
  aspect,
  dimOutside,
  frameRef,
  onChange,
}: RegionBoxProps) {
  // Pointer gestures apply normalized deltas to the region captured at
  // pointer-down; the pure helpers do all clamping.
  const dragRef = useRef<{
    startX: number;
    startY: number;
    origin: Region;
    corner: ResizeCorner | null;
  } | null>(null);

  const beginGesture = (e: React.PointerEvent, corner: ResizeCorner | null) => {
    e.preventDefault();
    e.stopPropagation();
    e.currentTarget.setPointerCapture(e.pointerId);
    dragRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      origin: region,
      corner,
    };
  };

  const onPointerMove = (e: React.PointerEvent) => {
    const drag = dragRef.current;
    const frame = frameRef.current;
    if (!drag || !frame) return;
    const rect = frame.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const dx = (e.clientX - drag.startX) / rect.width;
    const dy = (e.clientY - drag.startY) / rect.height;
    onChange(
      drag.corner
        ? resizeRegion(drag.origin, drag.corner, dx, dy, aspect)
        : moveRegion(drag.origin, dx, dy),
    );
  };

  const endGesture = () => {
    dragRef.current = null;
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    let dx = 0;
    let dy = 0;
    if (e.key === "ArrowLeft") dx = -KEYBOARD_STEP;
    else if (e.key === "ArrowRight") dx = KEYBOARD_STEP;
    else if (e.key === "ArrowUp") dy = -KEYBOARD_STEP;
    else if (e.key === "ArrowDown") dy = KEYBOARD_STEP;
    else return;
    e.preventDefault();
    onChange(
      e.shiftKey
        ? resizeRegion(region, "se", dx, dy, aspect)
        : moveRegion(region, dx, dy),
    );
  };

  return (
    <div
      role="button"
      tabIndex={0}
      aria-label={`${label} region — arrow keys move, Shift plus arrow keys resize${
        aspect !== null ? "; aspect ratio locked to match the output slot" : ""
      }`}
      onPointerDown={(e) => beginGesture(e, null)}
      onPointerMove={onPointerMove}
      onPointerUp={endGesture}
      onPointerCancel={endGesture}
      onKeyDown={onKeyDown}
      className={cn(
        "absolute cursor-move rounded-sm border-2 border-primary outline-none focus-visible:ring-3 focus-visible:ring-ring/60",
        dimOutside
          ? "shadow-[0_0_0_9999px_rgb(0_0_0/0.55)]"
          : "bg-primary/10",
      )}
      style={{
        left: `${region.x * 100}%`,
        top: `${region.y * 100}%`,
        width: `${region.w * 100}%`,
        height: `${region.h * 100}%`,
      }}
    >
      <span className="pointer-events-none absolute top-0 left-0 rounded-br-sm bg-primary px-1 py-px text-[10px] leading-4 font-medium text-primary-foreground">
        {label}
      </span>
      {CORNERS.map(({ corner, className }) => (
        // Pointer-only affordance; keyboard resize is Shift+arrows on the box.
        <span
          key={corner}
          aria-hidden="true"
          onPointerDown={(e) => beginGesture(e, corner)}
          onPointerMove={onPointerMove}
          onPointerUp={endGesture}
          onPointerCancel={endGesture}
          className={cn(
            "absolute size-3 rounded-full border-2 border-primary bg-background",
            className,
          )}
          style={{
            // Center each handle exactly on its corner.
            transform: `translate(${corner.includes("e") ? "50%" : "-50%"}, ${corner.includes("s") ? "50%" : "-50%"})`,
          }}
        />
      ))}
    </div>
  );
}

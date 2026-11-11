"use client";

import { Radio } from "@base-ui/react/radio";
import { RadioGroup } from "@base-ui/react/radio-group";

import Image from "next/image";

import { LayoutPreview } from "@/components/LayoutPreview";
import { RegionEditor } from "@/components/RegionEditor";
import { TitleOverlay } from "@/components/TitleOverlay";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { frameUrl } from "@/lib/api";
import {
  CAPTION_PRESET_OPTIONS,
  LAYOUT_OPTIONS,
  TITLE_MAX_CHARS,
  TITLE_MAX_LINES,
  TITLE_POSITION_OPTIONS,
  isTitleValid,
  missingRegions,
  normalizeTitle,
  regionsForLayout,
  type CaptionPreset,
  type OutputState,
  type TitlePosition,
  type VerticalLayout,
} from "@/lib/render-spec";

/** Original-format title preview size (16:9), in CSS pixels. */
const ORIGINAL_PREVIEW_WIDTH = 320;
const ORIGINAL_PREVIEW_HEIGHT = 180;

/** Shared item style for the segmented (single-choice pill) controls. */
const SEGMENT_ITEM =
  "rounded-md px-3 py-1 text-sm font-medium whitespace-nowrap text-muted-foreground transition-colors outline-none hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring/50 data-checked:bg-background data-checked:text-foreground data-checked:shadow-sm dark:data-checked:bg-input/60";

const SEGMENT_GROUP = "flex rounded-lg bg-muted p-0.5";

interface Props {
  videoId: string;
  /** Clip start time — used for the region editor's preview frame. */
  startSeconds: number;
  value: OutputState;
  onChange: (next: OutputState) => void;
}

export function OutputSettings({ videoId, startSeconds, value, onChange }: Props) {
  const missing =
    value.mode === "vertical" ? missingRegions(value.layout, value.regions) : [];
  const title = normalizeTitle(value.titleText);
  const titleValid = isTitleValid(value.titleText);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <span className="text-sm font-medium">Output</span>
        <RadioGroup
          aria-label="Output format"
          className={SEGMENT_GROUP}
          value={value.mode}
          onValueChange={(mode) =>
            onChange({ ...value, mode: mode as OutputState["mode"] })
          }
        >
          <Radio.Root value="original" className={SEGMENT_ITEM}>
            Original (16:9)
          </Radio.Root>
          <Radio.Root value="vertical" className={SEGMENT_ITEM}>
            Vertical (9:16)
          </Radio.Root>
        </RadioGroup>
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <label htmlFor="clip-title" className="text-sm font-medium">
            Title{" "}
            <span className="font-normal text-muted-foreground">— optional, shown over the whole clip</span>
          </label>
          {title && (
            <RadioGroup
              aria-label="Title position"
              className={SEGMENT_GROUP}
              value={value.titlePosition}
              onValueChange={(position) =>
                onChange({ ...value, titlePosition: position as TitlePosition })
              }
            >
              {TITLE_POSITION_OPTIONS.map((opt) => (
                <Radio.Root key={opt.value} value={opt.value} className={SEGMENT_ITEM}>
                  {opt.label}
                </Radio.Root>
              ))}
            </RadioGroup>
          )}
        </div>
        <Textarea
          id="clip-title"
          rows={2}
          maxLength={TITLE_MAX_CHARS}
          value={value.titleText}
          onChange={(e) => onChange({ ...value, titleText: e.target.value })}
          placeholder="e.g. He did NOT see that coming"
          aria-invalid={!titleValid}
          aria-describedby="clip-title-hint"
        />
        <p
          id="clip-title-hint"
          aria-live="polite"
          className={titleValid ? "text-xs text-muted-foreground" : "text-xs text-destructive"}
        >
          {!titleValid
            ? `Keep the title to ${TITLE_MAX_LINES} lines.`
            : value.mode === "original" && title
              ? "Adding a title re-encodes the clip instead of copying it."
              : `Up to ${TITLE_MAX_LINES} lines.`}
        </p>
        {value.mode === "original" && title && (
          <OriginalTitlePreview
            videoId={videoId}
            time={startSeconds}
            title={title}
            position={value.titlePosition}
          />
        )}
      </div>

      {value.mode === "vertical" && (
        <>
          <RadioGroup
            aria-label="Vertical layout"
            className="grid grid-cols-2 gap-2 sm:grid-cols-4"
            value={value.layout}
            onValueChange={(next) => {
              const layout = next as VerticalLayout;
              onChange({
                ...value,
                layout,
                regions: regionsForLayout(layout, value.regions),
              });
            }}
          >
            {LAYOUT_OPTIONS.map((opt) => (
              <Radio.Root
                key={opt.value}
                value={opt.value}
                className="flex flex-col items-center gap-1 rounded-lg border bg-background p-2.5 text-center transition-colors outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50 data-checked:border-primary data-checked:bg-primary/5"
              >
                <LayoutGlyph layout={opt.value} />
                <span className="text-xs font-medium">{opt.label}</span>
                <span className="text-[11px] leading-tight text-muted-foreground">
                  {opt.description}
                </span>
              </Radio.Root>
            ))}
          </RadioGroup>

          <div className="flex min-h-7 flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <label className="flex items-center gap-2 text-sm">
              <Switch
                checked={value.captionsEnabled}
                onCheckedChange={(captionsEnabled) =>
                  onChange({ ...value, captionsEnabled })
                }
              />
              Captions
            </label>
            {value.captionsEnabled && (
              <RadioGroup
                aria-label="Caption style"
                className={SEGMENT_GROUP}
                value={value.captionPreset}
                onValueChange={(preset) =>
                  onChange({ ...value, captionPreset: preset as CaptionPreset })
                }
              >
                {CAPTION_PRESET_OPTIONS.map((opt) => (
                  <Radio.Root
                    key={opt.value}
                    value={opt.value}
                    className={SEGMENT_ITEM}
                  >
                    {opt.label}
                  </Radio.Root>
                ))}
              </RadioGroup>
            )}
          </div>

          <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
            <div className="min-w-0 flex-1">
              <RegionEditor
                videoId={videoId}
                time={startSeconds}
                layout={value.layout}
                regions={value.regions}
                onRegionChange={(key, region) =>
                  onChange({
                    ...value,
                    regions: { ...value.regions, [key]: region },
                  })
                }
              />
            </div>
            <LayoutPreview
              videoId={videoId}
              time={startSeconds}
              layout={value.layout}
              regions={value.regions}
              captionsEnabled={value.captionsEnabled}
              captionPreset={value.captionPreset}
              title={title}
              titlePosition={value.titlePosition}
            />
          </div>

          <div aria-live="polite">
            {missing.length > 0 && (
              <p className="text-xs text-destructive">
                Position the {missing.join(" and ")} region
                {missing.length > 1 ? "s" : ""} to continue.
              </p>
            )}
          </div>
        </>
      )}
    </div>
  );
}

/** The clip's first frame at 16:9 with the title drawn over it. */
function OriginalTitlePreview({
  videoId,
  time,
  title,
  position,
}: {
  videoId: string;
  time: number;
  title: string;
  position: TitlePosition;
}) {
  return (
    <div
      role="img"
      aria-label="Preview of the title over the clip's first frame"
      className="relative overflow-hidden rounded-lg border bg-muted select-none"
      style={{ width: ORIGINAL_PREVIEW_WIDTH, height: ORIGINAL_PREVIEW_HEIGHT }}
    >
      <Image
        src={frameUrl(videoId, time)}
        alt=""
        width={ORIGINAL_PREVIEW_WIDTH}
        height={ORIGINAL_PREVIEW_HEIGHT}
        unoptimized
        draggable={false}
        className="pointer-events-none h-full w-full object-cover"
      />
      <TitleOverlay
        text={title}
        position={position}
        width={ORIGINAL_PREVIEW_WIDTH}
        height={ORIGINAL_PREVIEW_HEIGHT}
      />
    </div>
  );
}

/** Tiny 9:16 schematic of each layout. Accent block = facecam. */
function LayoutGlyph({ layout }: { layout: VerticalLayout }) {
  const frame =
    "relative flex h-9 w-5 flex-col overflow-hidden rounded-[3px] border border-muted-foreground/50";

  if (layout === "split") {
    return (
      <div className={frame} aria-hidden="true">
        <div className="h-2/5 bg-primary/70" />
        <div className="flex-1 bg-muted-foreground/35" />
      </div>
    );
  }
  if (layout === "pip") {
    return (
      <div className={frame} aria-hidden="true">
        <div className="absolute inset-0 bg-muted-foreground/35" />
        {/* Backend anchors the pip overlay top-left. */}
        <div className="absolute top-0.5 left-0.5 size-2 rounded-[1px] bg-primary/70" />
      </div>
    );
  }
  if (layout === "fill") {
    return (
      <div className={frame} aria-hidden="true">
        <div className="h-1/4 bg-muted-foreground/15" />
        <div className="flex-1 bg-muted-foreground/35" />
        <div className="h-1/4 bg-muted-foreground/15" />
      </div>
    );
  }
  return (
    <div className={frame} aria-hidden="true">
      <div className="absolute inset-0 bg-muted-foreground/35" />
    </div>
  );
}

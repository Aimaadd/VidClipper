import { ShareDialog } from "@/components/ShareDialog";
import { Button } from "@/components/ui/button";
import type { Clip } from "@/lib/api";

/** The ready-state media block of the clip page: player + actions. */
export function SharedClipPlayer({ clip }: { clip: Clip }) {
  if (!clip.clip_url) return null;

  return (
    <>
      {/* muted is required for autoplay to work under browser policies */}
      <video
        src={clip.clip_url}
        controls
        autoPlay
        muted
        playsInline
        className="aspect-video w-full rounded-lg bg-black"
      />
      <div className="flex flex-wrap gap-2">
        <Button
          nativeButton={false}
          render={<a href={clip.download_url ?? clip.clip_url} />}
        >
          Download MP4
        </Button>
        <Button
          variant="outline"
          nativeButton={false}
          render={
            <a href={clip.video.source_url} target="_blank" rel="noopener" />
          }
        >
          Watch the Full Video
        </Button>
        <ShareDialog clip={clip} />
      </div>
    </>
  );
}

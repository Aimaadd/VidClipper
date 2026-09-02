import Link from "next/link";

import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/button";

export default function NotFound() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col items-center gap-6 px-4 py-24 text-center">
      <BrandMark className="size-10" />
      <div className="flex flex-col gap-2">
        <h1 className="text-2xl font-bold tracking-tight">
          This Page Doesn&rsquo;t Exist
        </h1>
        <p className="text-muted-foreground">
          The link may be mistyped, or the clip it pointed to is gone.
        </p>
      </div>
      <Button nativeButton={false} render={<Link href="/" />}>
        Clip Your Own Moment
      </Button>
    </main>
  );
}

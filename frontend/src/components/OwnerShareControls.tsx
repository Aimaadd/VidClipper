"use client";

import { useEffect, useState } from "react";

import { ShareDialog } from "@/components/ShareDialog";
import { getClip, type Clip } from "@/lib/api";
import { useAuthToken } from "@/lib/auth-context";

/**
 * Publish controls on the public share page, visible only to the clip's
 * owner. Ownership is detected with the existing access rule: GET
 * /api/clips/{id} answers 200 only with the owner's token (404 for everyone
 * else), so a successful probe means this viewer owns the clip. Anonymous
 * viewers and non-owners get nothing.
 */
export function OwnerShareControls({ clip }: { clip: Clip }) {
  const { isSignedIn, getToken } = useAuthToken();
  const [isOwner, setIsOwner] = useState(false);

  useEffect(() => {
    if (!isSignedIn) return;
    let active = true;
    void (async () => {
      let owns = false;
      try {
        const token = await getToken();
        if (token) {
          await getClip(clip.id, token);
          owns = true;
        }
      } catch {
        // 404 (not the owner) or network trouble: render nothing.
      }
      if (active) setIsOwner(owns);
    })();
    return () => {
      active = false;
    };
  }, [isSignedIn, getToken, clip.id]);

  if (!isSignedIn || !isOwner) return null;
  return <ShareDialog clip={clip} />;
}

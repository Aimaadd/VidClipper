import type { PublishTarget } from "@/lib/api";

/**
 * Social providers users can link for publishing (Google covers YouTube).
 * Google doubles as a login method; the rest are link-only.
 */
export const LINK_PROVIDERS = [
  "google",
  "tiktok",
  "twitter",
  "twitch",
  "kick",
] as const;

export type LinkProvider = (typeof LINK_PROVIDERS)[number];

export const PROVIDER_LABELS: Record<LinkProvider, string> = {
  google: "Google (YouTube)",
  tiktok: "TikTok",
  twitter: "X",
  twitch: "Twitch",
  kick: "Kick",
};

/**
 * OAuth scopes requested when linking each provider — these must cover what
 * the publishing backend needs (upload/write), not just identity.
 */
export const PROVIDER_SCOPES: Record<LinkProvider, string[]> = {
  google: [
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/youtube.upload",
  ],
  tiktok: ["user.info.basic", "video.publish"],
  twitter: [
    "tweet.read",
    "tweet.write",
    "users.read",
    "offline.access",
    "media.write",
  ],
  twitch: ["user:read:email"],
  kick: ["user:read"],
};

/**
 * Better Auth provider that grants publish access for a share target.
 * Instagram connects through the backend's own OAuth redirect, so it has
 * no Better Auth provider.
 */
export function providerForTarget(target: PublishTarget): LinkProvider | null {
  switch (target) {
    case "youtube":
      return "google";
    case "tiktok":
      return "tiktok";
    case "x":
      return "twitter";
    case "instagram":
      return null;
  }
}

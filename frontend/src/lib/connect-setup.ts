import type { PublishTarget } from "@/lib/api";

/**
 * What you register per platform before Connect can open the
 * platform's consent screen. Env var names must match backend/app/config.py.
 */
export interface ConnectSetup {
  consoleLabel: string;
  consoleUrl: string;
  idVar: string;
  secretVar: string;
  steps: string[];
  /** The platform rejects plain-http callback URLs (localhost included). */
  requiresHttps: boolean;
}

export const CONNECT_SETUP: Record<PublishTarget, ConnectSetup> = {
  youtube: {
    consoleLabel: "Google Cloud Console",
    consoleUrl: "https://console.cloud.google.com/apis/credentials",
    idVar: "GOOGLE_CLIENT_ID",
    secretVar: "GOOGLE_CLIENT_SECRET",
    steps: [
      "Enable the YouTube Data API v3 and configure the OAuth consent screen. Add your Google account as a test user.",
      "Create an OAuth client ID of type Web application and add the callback URL below as an authorized redirect URI.",
    ],
    requiresHttps: false,
  },
  instagram: {
    consoleLabel: "Meta for Developers",
    consoleUrl: "https://developers.facebook.com/apps/",
    idVar: "INSTAGRAM_APP_ID",
    secretVar: "INSTAGRAM_APP_SECRET",
    steps: [
      "Create an app and add the Instagram product with “API setup with Instagram login”.",
      "Under Business login settings, add the callback URL below as an OAuth redirect URI. Your Instagram account must be a Business or Creator account.",
    ],
    requiresHttps: true,
  },
  tiktok: {
    consoleLabel: "TikTok for Developers",
    consoleUrl: "https://developers.tiktok.com/apps/",
    idVar: "TIKTOK_CLIENT_KEY",
    secretVar: "TIKTOK_CLIENT_SECRET",
    steps: [
      "Create an app and add Login Kit and the Content Posting API (scopes user.info.basic and video.publish).",
      "In Login Kit, add the callback URL below as a redirect URI. Until TikTok audits the app, posts are private.",
    ],
    requiresHttps: true,
  },
  x: {
    consoleLabel: "X Developer Portal",
    consoleUrl: "https://developer.x.com/en/portal/dashboard",
    idVar: "X_CLIENT_ID",
    secretVar: "X_CLIENT_SECRET",
    steps: [
      "In your app, set up user authentication with OAuth 2.0: type Web App, permissions Read and write.",
      "Add the callback URL below and copy the OAuth 2.0 client ID and secret.",
    ],
    requiresHttps: false,
  },
};

export function envSnippet(setup: ConnectSetup): string {
  return `${setup.idVar}=\n${setup.secretVar}=`;
}

"use client";

import { jwtClient } from "better-auth/client/plugins";
import { createAuthClient } from "better-auth/react";

import { PROVIDER_SCOPES, type LinkProvider } from "@/lib/auth-providers";

/**
 * Better Auth browser client. Same-origin (/api/auth), so no baseURL needed.
 * The jwt client plugin types the /token endpoint used by useAuthToken.
 */
export const authClient = createAuthClient({
  plugins: [jwtClient()],
});

export const { signIn, signUp, signOut, useSession } = authClient;

/**
 * Links (or re-links, to refresh scopes) a social provider with the scopes
 * publishing needs. Redirects to the provider; on success the browser comes
 * back to the current page.
 */
export async function linkProvider(provider: LinkProvider): Promise<void> {
  await authClient.linkSocial({
    provider,
    scopes: PROVIDER_SCOPES[provider],
    callbackURL: window.location.href,
  });
}

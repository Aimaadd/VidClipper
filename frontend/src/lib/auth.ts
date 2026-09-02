import { betterAuth } from "better-auth";
import { nextCookies } from "better-auth/next-js";
import { jwt } from "better-auth/plugins/jwt";
import { Pool } from "pg";

// Relative import (not "@/…") so the Better Auth CLI can load this file
// without knowing the tsconfig path alias.
import { LINK_PROVIDERS, PROVIDER_SCOPES } from "./auth-providers";

const baseURL = process.env.BETTER_AUTH_URL ?? "http://localhost:3000";

/**
 * Provider OAuth credentials, read from the SAME env vars the backend/worker
 * and Terraform use (so one credential has one name across all services).
 * Both id and secret must be set for a provider to be enabled.
 */
function providerCredentials(
  idVar: string,
  secretVar: string,
): { clientId: string; clientSecret: string } | null {
  const clientId = process.env[idVar];
  const clientSecret = process.env[secretVar];
  if (!clientId || !clientSecret) return null;
  return { clientId, clientSecret };
}

const google = providerCredentials("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET");
const twitch = providerCredentials("TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET");
const tiktok = providerCredentials("TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET");
const twitter = providerCredentials("X_CLIENT_ID", "X_CLIENT_SECRET");
const kick = providerCredentials("KICK_CLIENT_ID", "KICK_CLIENT_SECRET");

export const auth = betterAuth({
  baseURL,
  secret: process.env.BETTER_AUTH_SECRET,
  database: new Pool({ connectionString: process.env.DATABASE_URL }),
  emailAndPassword: {
    enabled: true,
  },
  // Each provider is only registered when its credentials are set, so local
  // dev without any OAuth apps still boots and email/password works.
  socialProviders: {
    ...(google && {
      google: {
        ...google,
        scope: PROVIDER_SCOPES.google,
        // Offline access + consent so Google returns a refresh token the
        // publishing backend can use for YouTube uploads.
        accessType: "offline" as const,
        prompt: "consent" as const,
      },
    }),
    ...(twitch && {
      twitch: { ...twitch, scope: PROVIDER_SCOPES.twitch },
    }),
    ...(tiktok && {
      // TikTok uses clientKey in place of clientId.
      tiktok: {
        clientKey: tiktok.clientId,
        clientSecret: tiktok.clientSecret,
        scope: PROVIDER_SCOPES.tiktok,
      },
    }),
    ...(twitter && {
      twitter: { ...twitter, scope: PROVIDER_SCOPES.twitter },
    }),
    ...(kick && {
      kick: { ...kick, scope: PROVIDER_SCOPES.kick },
    }),
  },
  account: {
    // OAuth tokens stay plaintext (encryptOAuthTokens defaults to false):
    // the Python publishing backend reads them straight from the account
    // table to call the platform APIs.
    accountLinking: {
      enabled: true,
      // Publishing accounts routinely use different emails than the login
      // email; linking is an explicit, authenticated action here.
      allowDifferentEmails: true,
      trustedProviders: [...LINK_PROVIDERS],
    },
  },
  plugins: [
    jwt({
      jwks: {
        // RS256 so the FastAPI backend can verify tokens via the public
        // JWKS at /api/auth/jwks with a standard RSA validator.
        keyPairConfig: { alg: "RS256" },
      },
      jwt: {
        issuer: baseURL,
        audience: baseURL,
        // sub defaults to the Better Auth user id — the backend contract.
      },
    }),
    // Must stay last so cookies set inside server actions are applied.
    nextCookies(),
  ],
});

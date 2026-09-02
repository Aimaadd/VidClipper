/**
 * Minimal JWT payload inspection for client-side token caching. No
 * verification — the API verifies signatures; we only need `exp` to know
 * when to fetch a fresh token.
 */

/** Decodes the payload of a JWT without verifying it. Null if malformed. */
export function decodeJwtPayload(token: string): Record<string, unknown> | null {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  try {
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const parsed: unknown = JSON.parse(atob(base64));
    if (typeof parsed !== "object" || parsed === null) return null;
    return parsed as Record<string, unknown>;
  } catch {
    return null;
  }
}

/** Safety margin so a token is never sent moments before it expires. */
export const JWT_EXPIRY_SKEW_MS = 30_000;

/**
 * Whether a cached JWT is still usable at `nowMs`. Tokens without a valid
 * numeric `exp` claim are treated as stale so callers re-fetch.
 */
export function isJwtFresh(
  token: string,
  nowMs: number,
  skewMs: number = JWT_EXPIRY_SKEW_MS,
): boolean {
  const payload = decodeJwtPayload(token);
  const exp = payload?.exp;
  if (typeof exp !== "number") return false;
  return exp * 1000 - skewMs > nowMs;
}

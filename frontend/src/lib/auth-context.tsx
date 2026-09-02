"use client";

import { useCallback, useMemo } from "react";

import { authClient } from "@/lib/auth-client";
import { isJwtFresh } from "@/lib/jwt";

interface AuthTokenValue {
  isSignedIn: boolean;
  getToken: () => Promise<string | null>;
}

// One JWT cache per tab, keyed by user so a sign-out/sign-in as someone else
// never reuses the previous user's token. Re-fetched once near expiry.
let cachedJwt: string | null = null;
let cachedJwtUserId: string | null = null;

async function fetchSessionJwt(userId: string): Promise<string | null> {
  if (
    cachedJwt &&
    cachedJwtUserId === userId &&
    isJwtFresh(cachedJwt, Date.now())
  ) {
    return cachedJwt;
  }
  const { data, error } = await authClient.token();
  if (error || !data?.token) {
    cachedJwt = null;
    cachedJwtUserId = null;
    return null;
  }
  cachedJwt = data.token;
  cachedJwtUserId = userId;
  return cachedJwt;
}

/**
 * Auth facade the rest of the app consumes: signed-in state plus a bearer
 * token (Better Auth session JWT) for API requests.
 */
export function useAuthToken(): AuthTokenValue {
  const { data: session } = authClient.useSession();
  const userId = session?.user.id ?? null;

  const getToken = useCallback(
    () => (userId ? fetchSessionJwt(userId) : Promise.resolve(null)),
    [userId],
  );

  return useMemo(
    () => ({ isSignedIn: !!userId, getToken }),
    [userId, getToken],
  );
}

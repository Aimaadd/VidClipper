"use client";

import { useAuth } from "@clerk/nextjs";
import { createContext, useContext, useMemo, type ReactNode } from "react";

interface AuthTokenValue {
  isSignedIn: boolean;
  getToken: () => Promise<string | null>;
}

const AuthTokenContext = createContext<AuthTokenValue>({
  isSignedIn: false,
  getToken: async () => null,
});

export function useAuthToken(): AuthTokenValue {
  return useContext(AuthTokenContext);
}

/** Bridges Clerk's useAuth into a context that also works when Clerk is disabled. */
export function ClerkTokenBridge({ children }: { children: ReactNode }) {
  const { isSignedIn, getToken } = useAuth();
  const value = useMemo(
    () => ({ isSignedIn: !!isSignedIn, getToken: () => getToken() }),
    [isSignedIn, getToken],
  );
  return (
    <AuthTokenContext.Provider value={value}>{children}</AuthTokenContext.Provider>
  );
}

import { describe, expect, it } from "vitest";

import { JWT_EXPIRY_SKEW_MS, decodeJwtPayload, isJwtFresh } from "@/lib/jwt";
import {
  LINK_PROVIDERS,
  PROVIDER_LABELS,
  PROVIDER_SCOPES,
  providerForTarget,
} from "@/lib/auth-providers";

/** Builds an unsigned JWT with the given payload (header/signature are fake). */
function fakeJwt(payload: Record<string, unknown>): string {
  const b64 = (obj: Record<string, unknown>) =>
    btoa(JSON.stringify(obj))
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
  return `${b64({ alg: "RS256", typ: "JWT" })}.${b64(payload)}.sig`;
}

describe("decodeJwtPayload", () => {
  it("decodes the payload of a well-formed token", () => {
    const token = fakeJwt({ sub: "user-1", exp: 1234 });
    expect(decodeJwtPayload(token)).toEqual({ sub: "user-1", exp: 1234 });
  });

  it("returns null for malformed tokens", () => {
    expect(decodeJwtPayload("not-a-jwt")).toBeNull();
    expect(decodeJwtPayload("a.b")).toBeNull();
    expect(decodeJwtPayload("a.%%%.c")).toBeNull();
  });
});

describe("isJwtFresh", () => {
  const now = 1_700_000_000_000;

  it("is fresh while exp is beyond the skew window", () => {
    const token = fakeJwt({ exp: (now + JWT_EXPIRY_SKEW_MS + 1000) / 1000 });
    expect(isJwtFresh(token, now)).toBe(true);
  });

  it("is stale inside the skew window and after expiry", () => {
    const soon = fakeJwt({ exp: (now + JWT_EXPIRY_SKEW_MS - 1000) / 1000 });
    const past = fakeJwt({ exp: (now - 1000) / 1000 });
    expect(isJwtFresh(soon, now)).toBe(false);
    expect(isJwtFresh(past, now)).toBe(false);
  });

  it("treats tokens without a numeric exp as stale", () => {
    expect(isJwtFresh(fakeJwt({ sub: "u" }), now)).toBe(false);
    expect(isJwtFresh(fakeJwt({ exp: "later" }), now)).toBe(false);
    expect(isJwtFresh("garbage", now)).toBe(false);
  });
});

describe("auth provider metadata", () => {
  it("has scopes and a label for every linkable provider", () => {
    for (const provider of LINK_PROVIDERS) {
      expect(PROVIDER_SCOPES[provider].length).toBeGreaterThan(0);
      expect(PROVIDER_LABELS[provider]).toBeTruthy();
    }
  });

  it("maps publish targets to their Better Auth provider", () => {
    expect(providerForTarget("youtube")).toBe("google");
    expect(providerForTarget("tiktok")).toBe("tiktok");
    expect(providerForTarget("x")).toBe("twitter");
    expect(providerForTarget("instagram")).toBeNull();
  });
});

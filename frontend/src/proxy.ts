import { NextResponse } from "next/server";

/**
 * No edge-side auth gating: routes are enforced by the API (bearer JWT) and
 * Better Auth handles its own /api/auth/* endpoints. Pages render their own
 * signed-out states.
 */
export default function proxy() {
  return NextResponse.next();
}

export const config = {
  // Skip static assets; everything else (including /api/auth) passes through.
  matcher: [
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
  ],
};

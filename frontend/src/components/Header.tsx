"use client";

import {
  SignedIn,
  SignedOut,
  SignInButton,
  UserButton,
  useClerk,
} from "@clerk/nextjs";
import Link from "next/link";

import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/button";

const clerkEnabled = !!process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY;

/**
 * Opens Clerk's user profile modal on its "Connected accounts" section —
 * where users link additional sign-in providers. Only mounted inside
 * <SignedIn>, so useClerk always has a provider.
 */
function ConnectedAccountsButton() {
  const clerk = useClerk();
  return (
    <Button variant="ghost" onClick={() => clerk.openUserProfile()}>
      Connected Accounts
    </Button>
  );
}

export function Header() {
  return (
    <header className="border-b">
      <div className="mx-auto flex w-full max-w-5xl items-center justify-between px-4 py-3">
        <Link
          href="/"
          className="flex items-center gap-2 text-lg font-bold tracking-tight"
        >
          <BrandMark />
          VidClipper
        </Link>
        <nav className="flex items-center gap-3">
          {clerkEnabled ? (
            <>
              <SignedIn>
                <Button
                  variant="ghost"
                  nativeButton={false}
                  render={<Link href="/history" />}
                >
                  My Clips
                </Button>
                <ConnectedAccountsButton />
                <UserButton />
              </SignedIn>
              <SignedOut>
                <SignInButton mode="modal">
                  <Button variant="outline">Sign In</Button>
                </SignInButton>
              </SignedOut>
            </>
          ) : null}
        </nav>
      </div>
    </header>
  );
}

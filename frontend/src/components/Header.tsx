"use client";

import {
  SignedIn,
  SignedOut,
  SignInButton,
  UserButton,
} from "@clerk/nextjs";
import Link from "next/link";

import { Button } from "@/components/ui/button";

const clerkEnabled = !!process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY;

export function Header() {
  return (
    <header className="border-b">
      <div className="mx-auto flex w-full max-w-5xl items-center justify-between px-4 py-3">
        <Link href="/" className="text-lg font-bold tracking-tight">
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

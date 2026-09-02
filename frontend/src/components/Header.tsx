"use client";

import Link from "next/link";

import { BrandMark } from "@/components/BrandMark";
import { ConnectedAccountsDialog } from "@/components/ConnectedAccounts";
import { SignInDialog } from "@/components/SignInDialog";
import { Button } from "@/components/ui/button";
import { signOut, useSession } from "@/lib/auth-client";

export function Header() {
  const { data: session, isPending } = useSession();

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
          {session ? (
            <>
              <Button
                variant="ghost"
                nativeButton={false}
                render={<Link href="/history" />}
              >
                My Clips
              </Button>
              <ConnectedAccountsDialog />
              <span
                className="hidden max-w-48 truncate text-sm text-muted-foreground sm:inline"
                title={session.user.email}
              >
                {session.user.name || session.user.email}
              </span>
              <Button variant="outline" onClick={() => void signOut()}>
                Sign Out
              </Button>
            </>
          ) : (
            // Reserve nothing while the session loads to avoid a Sign In flash.
            !isPending && <SignInDialog />
          )}
        </nav>
      </div>
    </header>
  );
}

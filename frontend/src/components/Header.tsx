"use client";

import Link from "next/link";

import { BrandMark } from "@/components/BrandMark";
import { Button } from "@/components/ui/button";

const NAV = [
  { href: "/history", label: "My Clips" },
  { href: "/scheduled", label: "Scheduled" },
  { href: "/accounts", label: "Accounts" },
] as const;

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
        <nav className="flex items-center gap-1 sm:gap-3">
          {NAV.map(({ href, label }) => (
            <Button
              key={href}
              variant="ghost"
              nativeButton={false}
              render={<Link href={href} />}
            >
              {label}
            </Button>
          ))}
        </nav>
      </div>
    </header>
  );
}

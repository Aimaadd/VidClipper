"use client";

import { useSearchParams } from "next/navigation";
import { Suspense } from "react";

import { ConnectedAccounts } from "@/components/ConnectedAccounts";
import { Alert } from "@/components/ui/alert";
import type { PublishTarget } from "@/lib/api";
import { PUBLISH_TARGETS, TARGET_LABELS } from "@/lib/share";

function labelFor(value: string | null): string | null {
  return value && PUBLISH_TARGETS.includes(value as PublishTarget)
    ? TARGET_LABELS[value as PublishTarget]
    : null;
}

/** Outcome of the OAuth round trip; the API redirects back here with it. */
function ConnectResult() {
  const params = useSearchParams();
  const connected = labelFor(params.get("connected"));
  const failed = labelFor(params.get("connect_error"));
  if (failed) {
    return (
      <Alert variant="error">
        Could not connect {failed}. Try again, and approve every permission
        on the consent screen.
      </Alert>
    );
  }
  if (connected) {
    return <p className="text-sm text-muted-foreground">{connected} is connected.</p>;
  }
  return null;
}

export default function AccountsPage() {
  return (
    <main className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 py-12">
      <div className="flex flex-col gap-1.5">
        <h1 className="text-2xl font-bold tracking-tight">Accounts</h1>
        <p className="text-sm text-muted-foreground">
          Connect the accounts VidClipper publishes to. Each
          platform asks you to sign in and allow posting on your behalf. The
          first time, Connect walks you through creating the platform&rsquo;s
          OAuth app.
        </p>
      </div>
      <div aria-live="polite">
        <Suspense fallback={null}>
          <ConnectResult />
        </Suspense>
      </div>
      <div className="rounded-lg border px-4 py-2">
        <ConnectedAccounts />
      </div>
    </main>
  );
}

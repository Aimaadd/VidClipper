"use client";

import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { authClient, linkProvider } from "@/lib/auth-client";
import {
  LINK_PROVIDERS,
  PROVIDER_LABELS,
  type LinkProvider,
} from "@/lib/auth-providers";

interface LinkedAccount {
  /** Better Auth account row id — what unlinkAccount expects. */
  id: string;
  providerId: string;
  accountId: string;
}

/**
 * Social accounts linked for publishing: list, link and unlink. Email/
 * password stays the login credential and is not shown here.
 */
export function ConnectedAccounts() {
  const [accounts, setAccounts] = useState<LinkedAccount[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyProvider, setBusyProvider] = useState<LinkProvider | null>(null);

  const load = useCallback(async () => {
    const { data, error: listError } = await authClient.listAccounts();
    if (listError || !data) {
      setAccounts(null);
      setError("Could not load your accounts.");
      return;
    }
    setAccounts(data);
  }, []);

  const link = async (provider: LinkProvider) => {
    setBusyProvider(provider);
    setError(null);
    try {
      // Redirects away on success; reaching the code below means it failed.
      await linkProvider(provider);
    } finally {
      setBusyProvider(null);
    }
  };

  const unlink = async (provider: LinkProvider, account: LinkedAccount) => {
    setBusyProvider(provider);
    setError(null);
    const { error: unlinkError } = await authClient.unlinkAccount({
      accountId: account.id,
    });
    setBusyProvider(null);
    if (unlinkError) {
      setError(unlinkError.message ?? "Could not unlink this account.");
      return;
    }
    await load();
  };

  useEffect(() => {
    (async () => {
      await load();
    })();
  }, [load]);

  return (
    <div className="flex flex-col">
      {accounts === null && !error && (
        <p className="text-sm text-muted-foreground">Loading your accounts…</p>
      )}
      <div aria-live="polite">
        {error && (
          <div className="flex items-center gap-2 pb-2">
            <p className="text-sm text-destructive">{error}</p>
            <Button
              variant="ghost"
              size="xs"
              onClick={() => {
                setError(null);
                void load();
              }}
            >
              Retry
            </Button>
          </div>
        )}
      </div>

      {accounts &&
        LINK_PROVIDERS.map((provider) => {
          const linked = accounts.find((a) => a.providerId === provider);
          const busy = busyProvider === provider;
          return (
            <div
              key={provider}
              className="flex min-h-11 items-center gap-2.5 border-t py-2 first:border-t-0"
            >
              <span className="text-sm font-medium">
                {PROVIDER_LABELS[provider]}
              </span>
              {linked && <Badge variant="secondary">Linked</Badge>}
              <div className="ml-auto flex items-center gap-1.5">
                {linked ? (
                  <>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => link(provider)}
                    >
                      Relink
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={busy}
                      onClick={() => unlink(provider, linked)}
                    >
                      Unlink
                    </Button>
                  </>
                ) : (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => link(provider)}
                  >
                    {busy ? "Opening…" : "Link"}
                  </Button>
                )}
              </div>
            </div>
          );
        })}
    </div>
  );
}

/** Header entry point: the connected-accounts manager in a dialog. */
export function ConnectedAccountsDialog() {
  return (
    <Dialog>
      <DialogTrigger render={<Button variant="ghost" />}>
        Connected Accounts
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Connected Accounts</DialogTitle>
          <DialogDescription>
            Link the platforms you publish to. Linking asks each platform for
            the permissions VidClipper needs to post on your behalf.
          </DialogDescription>
        </DialogHeader>
        <ConnectedAccounts />
      </DialogContent>
    </Dialog>
  );
}

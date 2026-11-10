"use client";

import { useCallback, useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  connectUrl,
  disconnect,
  listConnections,
  type Connection,
  type PublishTarget,
} from "@/lib/api";
import { CONNECT_SETUP, envSnippet } from "@/lib/connect-setup";
import { PUBLISH_TARGETS, TARGET_LABELS, connectionFor } from "@/lib/share";

/**
 * Your publish targets. Connect opens the platform's
 * consent screen (via the API's OAuth redirect); until the platform's OAuth
 * app credentials are set on the server, it opens the setup steps instead.
 */
export function ConnectedAccounts() {
  const [connections, setConnections] = useState<Connection[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<PublishTarget | null>(null);
  const [setupOpen, setSetupOpen] = useState<PublishTarget | null>(null);

  const load = useCallback(async () => {
    try {
      setConnections(await listConnections());
      setError(null);
    } catch {
      setConnections(null);
      setError("Could not load connected accounts.");
    }
  }, []);

  useEffect(() => {
    let active = true;
    listConnections()
      .then((found) => {
        if (active) setConnections(found);
      })
      .catch(() => {
        if (active) setError("Could not load connected accounts.");
      });
    return () => {
      active = false;
    };
  }, []);

  const remove = async (target: PublishTarget) => {
    setBusy(target);
    try {
      await disconnect(target);
      await load();
    } catch {
      setError(`Could not disconnect ${TARGET_LABELS[target]}.`);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col">
      {connections === null && !error && (
        <p className="py-2 text-sm text-muted-foreground">Loading accounts…</p>
      )}
      <div aria-live="polite">
        {error && (
          <div className="flex items-center gap-2 py-2">
            <p className="text-sm text-destructive">{error}</p>
            <Button variant="ghost" size="xs" onClick={() => void load()}>
              Retry
            </Button>
          </div>
        )}
      </div>

      {connections && (
        <div>
          {PUBLISH_TARGETS.map((target) => {
            const conn = connectionFor(connections, target);
            const panelId = `connect-setup-${target}`;
            const showSetup = !conn.configured && setupOpen === target;
            return (
              <div key={target} className="border-t py-2.5 first:border-t-0">
                <div className="flex min-h-9 items-center gap-2.5">
                  <span className="text-sm font-medium">
                    {TARGET_LABELS[target]}
                  </span>
                  {conn.connected && (
                    <Badge variant={conn.can_publish ? "secondary" : "outline"}>
                      {conn.can_publish
                        ? "Connected"
                        : "Needs Posting Permission"}
                    </Badge>
                  )}
                  {conn.username && (
                    <span className="truncate text-xs text-muted-foreground">
                      {conn.username}
                    </span>
                  )}
                  <div className="ml-auto flex items-center gap-1.5">
                    {conn.connected && (
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={busy === target}
                        onClick={() => void remove(target)}
                      >
                        Disconnect
                      </Button>
                    )}
                    {conn.configured ? (
                      <Button
                        variant={conn.connected ? "ghost" : "default"}
                        size="sm"
                        nativeButton={false}
                        render={<a href={connectUrl(target)} />}
                      >
                        {conn.connected ? "Reconnect" : "Connect"}
                      </Button>
                    ) : (
                      <Button
                        variant="default"
                        size="sm"
                        aria-expanded={showSetup}
                        aria-controls={panelId}
                        onClick={() => setSetupOpen(showSetup ? null : target)}
                      >
                        Connect
                      </Button>
                    )}
                  </div>
                </div>
                {showSetup && (
                  <SetupPanel
                    id={panelId}
                    target={target}
                    redirectUri={conn.redirect_uri}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function SetupPanel({
  id,
  target,
  redirectUri,
}: {
  id: string;
  target: PublishTarget;
  redirectUri: string;
}) {
  const setup = CONNECT_SETUP[target];
  const needsTunnel = setup.requiresHttps && redirectUri.startsWith("http://");
  return (
    <div
      id={id}
      className="mt-2 flex flex-col gap-3 rounded-md bg-muted/50 p-3 text-sm"
    >
      <p>
        {TARGET_LABELS[target]} needs an OAuth app before VidClipper can send
        you to its sign-in page. One-time setup:
      </p>
      <ol className="flex list-decimal flex-col gap-1.5 pl-5">
        <li>
          Open{" "}
          <a
            href={setup.consoleUrl}
            target="_blank"
            rel="noreferrer"
            className="text-primary underline underline-offset-4"
          >
            {setup.consoleLabel}
          </a>
          .
        </li>
        {setup.steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
        <li>
          Add the app&rsquo;s credentials to{" "}
          <code className="font-mono">.env</code> in the project root, then
          restart the backend with{" "}
          <code className="font-mono">docker compose up -d api worker</code>.
        </li>
      </ol>
      <CopyField label="Callback URL" value={redirectUri} />
      {needsTunnel && (
        <p className="text-xs text-muted-foreground">
          {TARGET_LABELS[target]} only accepts https callback URLs. Expose the
          API through an HTTPS tunnel (for example{" "}
          <code className="font-mono">
            cloudflared tunnel --url http://localhost:8000
          </code>
          ), set <code className="font-mono">API_PUBLIC_URL</code> in{" "}
          <code className="font-mono">.env</code> to the tunnel address, and
          register that callback URL instead.
        </p>
      )}
      <CopyField label=".env" value={envSnippet(setup)} multiline />
    </div>
  );
}

function CopyField({
  label,
  value,
  multiline = false,
}: {
  label: string;
  value: string;
  multiline?: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard unavailable (insecure context); the value stays selectable.
    }
  };
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-medium text-muted-foreground">{label}</span>
      <div className="flex items-start gap-2">
        <pre
          className={`min-w-0 grow overflow-x-auto rounded border bg-background px-2 py-1.5 font-mono text-xs ${
            multiline ? "" : "whitespace-nowrap"
          }`}
        >
          {value}
        </pre>
        <Button
          variant="outline"
          size="xs"
          className="w-16 shrink-0"
          onClick={() => void copy()}
        >
          <span aria-live="polite">{copied ? "Copied" : "Copy"}</span>
        </Button>
      </div>
    </div>
  );
}

"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { signIn, signUp } from "@/lib/auth-client";

type Mode = "signin" | "signup";

/**
 * Email/password sign-in and sign-up plus "Continue with Google", in a
 * dialog. On success the session store updates and the dialog closes.
 */
export function SignInDialog({
  triggerLabel = "Sign In",
  description = "Sign in to create clips, keep your history and publish to your platforms.",
  triggerVariant = "outline",
  triggerClassName,
}: {
  triggerLabel?: string;
  description?: string;
  triggerVariant?: "default" | "outline";
  triggerClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<Mode>("signin");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const handleOpenChange = (next: boolean) => {
    setOpen(next);
    if (!next) {
      setError(null);
      setBusy(false);
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const result =
      mode === "signin"
        ? await signIn.email({ email, password })
        : await signUp.email({ name: name.trim() || email, email, password });
    setBusy(false);
    if (result.error) {
      setError(result.error.message ?? "Something went wrong. Try again.");
      return;
    }
    setOpen(false);
  };

  const continueWithGoogle = async () => {
    setBusy(true);
    setError(null);
    // Redirects to Google; on return the callbackURL restores this page.
    const { error: socialError } = await signIn.social({
      provider: "google",
      callbackURL: window.location.href,
    });
    if (socialError) {
      setBusy(false);
      setError(socialError.message ?? "Google sign-in is unavailable.");
    }
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger render={<Button variant={triggerVariant} className={triggerClassName} />}>
        {triggerLabel}
      </DialogTrigger>
      <DialogContent className="max-w-sm">
        <DialogHeader>
          <DialogTitle>
            {mode === "signin" ? "Sign in to VidClipper" : "Create your account"}
          </DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>

        <form onSubmit={submit} className="flex flex-col gap-3">
          {mode === "signup" && (
            <label className="flex flex-col gap-1.5 text-sm font-medium">
              Name
              <Input
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoComplete="name"
                placeholder="Your name"
              />
            </label>
          )}
          <label className="flex flex-col gap-1.5 text-sm font-medium">
            Email
            <Input
              type="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              autoComplete="email"
              placeholder="you@example.com"
            />
          </label>
          <label className="flex flex-col gap-1.5 text-sm font-medium">
            Password
            <Input
              type="password"
              required
              minLength={8}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete={mode === "signin" ? "current-password" : "new-password"}
              placeholder={mode === "signup" ? "At least 8 characters" : "Your password"}
            />
          </label>

          <div aria-live="polite">
            {error && <p className="text-sm text-destructive">{error}</p>}
          </div>

          <Button type="submit" disabled={busy}>
            {busy
              ? "Please wait…"
              : mode === "signin"
                ? "Sign In"
                : "Create Account"}
          </Button>
        </form>

        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <span className="h-px grow bg-border" />
          or
          <span className="h-px grow bg-border" />
        </div>

        <Button variant="outline" onClick={continueWithGoogle} disabled={busy}>
          Continue with Google
        </Button>

        <p className="text-sm text-muted-foreground">
          {mode === "signin" ? (
            <>
              New here?{" "}
              <button
                type="button"
                className="text-primary underline underline-offset-4"
                onClick={() => setMode("signup")}
              >
                Create an account
              </button>
            </>
          ) : (
            <>
              Already have an account?{" "}
              <button
                type="button"
                className="text-primary underline underline-offset-4"
                onClick={() => setMode("signin")}
              >
                Sign in
              </button>
            </>
          )}
        </p>
      </DialogContent>
    </Dialog>
  );
}

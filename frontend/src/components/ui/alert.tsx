import { cn } from "@/lib/utils";

const alertVariants = {
  error: "border-destructive/30 bg-destructive/5 text-destructive",
  info: "border-border bg-muted/50 text-muted-foreground",
} as const;

/**
 * Quiet inline alert: a bordered, tinted container for error and info
 * messages. Deliberately icon-free and compact. It carries no live-region
 * role of its own — wrap it in `aria-live` where announcements are needed
 * (every current call site already does).
 */
export function Alert({
  variant,
  className,
  children,
}: {
  variant: keyof typeof alertVariants;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "rounded-lg border px-3 py-2 text-sm",
        alertVariants[variant],
        className,
      )}
    >
      {children}
    </div>
  );
}

/**
 * Clip history kept in this browser (localStorage): there are no accounts,
 * so "my clips" means clips created from this device. Stores ids only; the
 * clips themselves are fetched from the API, which skips expired/unknown ids.
 */

const STORAGE_KEY = "vidclipper:history";
/** Matches the API's batch-read limit (GET /api/clips?ids=). */
export const MAX_HISTORY = 100;

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    // Disabled storage (privacy modes) must not break clip creation.
    return null;
  }
}

/** Clip ids, newest first. */
export function getHistoryIds(): string[] {
  const raw = storage()?.getItem(STORAGE_KEY);
  if (!raw) return [];
  try {
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed)
      ? parsed.filter((id): id is string => typeof id === "string").slice(0, MAX_HISTORY)
      : [];
  } catch {
    return [];
  }
}

export function addToHistory(clipId: string): void {
  const ids = [clipId, ...getHistoryIds().filter((id) => id !== clipId)];
  try {
    storage()?.setItem(STORAGE_KEY, JSON.stringify(ids.slice(0, MAX_HISTORY)));
  } catch {
    // Quota exceeded: history is a convenience, never fatal.
  }
}

export function removeFromHistory(clipId: string): void {
  const ids = getHistoryIds().filter((id) => id !== clipId);
  storage()?.setItem(STORAGE_KEY, JSON.stringify(ids));
}

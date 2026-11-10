import { expect, test } from "@playwright/test";

/**
 * Fake-media happy path (no account needed): resolve a YouTube URL (the backend runs
 * with FAKE_MEDIA=1 so extraction is deterministic and offline), create a
 * short clip, wait for it to be Ready, then open the public share page.
 *
 * Requires the full stack (frontend + API + worker). Outside CI, when the
 * API does not answer on /healthz, every test here skips gracefully.
 */

const API_URL = process.env.E2E_API_URL ?? "http://localhost:8000";

let stackUp = false;

test.beforeAll(async () => {
  try {
    const res = await fetch(`${API_URL}/healthz`, {
      signal: AbortSignal.timeout(3_000),
    });
    stackUp = res.ok;
  } catch {
    stackUp = false;
  }
});

test.beforeEach(() => {
  test.skip(
    !stackUp,
    `API not reachable at ${API_URL}/healthz — start the stack (FAKE_MEDIA=1) to run E2E`,
  );
});

test("create a clip, find it in My Clips and open its clip page", async ({ page }) => {
  await page.goto("/");

  // Resolve a video; FAKE_MEDIA makes any valid watch URL deterministic.
  await page
    .getByLabel("Video URL")
    .fill("https://www.youtube.com/watch?v=dQw4w9WgXcQ");
  await page.getByRole("button", { name: "Load Video" }).click();

  // The editor appears once the video resolves.
  const startInput = page.getByLabel("Start", { exact: true });
  await expect(startInput).toBeVisible({ timeout: 30_000 });

  // Set a short range through the timestamp inputs (committed on blur).
  await startInput.fill("0:00");
  await startInput.blur();
  const endInput = page.getByLabel("End", { exact: true });
  await endInput.fill("0:04");
  await endInput.blur();

  await page.getByRole("button", { name: /^Create .+ Clip$/ }).click();

  // Wait for the poller to flip the status badge to Ready.
  await expect(page.getByText("Ready", { exact: true })).toBeVisible({
    timeout: 120_000,
  });

  // Ready state: player and download served from local storage.
  await expect(page.locator("video")).toBeVisible();
  const download = page.getByRole("button", { name: "Download MP4" });
  await expect(download).toHaveAttribute("href", /\/media\/clips\/.+\.mp4\?download=1$/);

  const clipHref = await page
    .getByRole("button", { name: "Open Clip Page" })
    .getAttribute("href");
  expect(clipHref).toMatch(/^\/c\//);

  // The clip is remembered in this browser's history.
  await page.goto("/history");
  await expect(
    page.getByRole("button", { name: "Open", exact: true }).first(),
  ).toHaveAttribute("href", clipHref!);

  await page.goto(clipHref!);
  await expect(page.locator("video")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Download MP4" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Publish to Platforms" }),
  ).toBeVisible();
});

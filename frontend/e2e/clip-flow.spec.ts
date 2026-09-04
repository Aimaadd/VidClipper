import { expect, test } from "@playwright/test";

/**
 * Fake-media happy path: sign up, resolve a YouTube URL (the backend runs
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

test("sign up, create a clip and view its share page", async ({ page }) => {
  const email = `e2e-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;

  await page.goto("/");

  // Sign up through the header dialog with a unique email.
  await page.getByRole("button", { name: "Sign In" }).click();
  await page.getByRole("button", { name: "Create an account" }).click();
  await page.getByLabel("Name").fill("E2E Tester");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill("e2e-password-123");
  await page.getByRole("button", { name: "Create Account" }).click();
  // Signed-in header state confirms the session is live.
  await expect(page.getByRole("button", { name: "Sign Out" })).toBeVisible();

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

  // Ready state: player, download and share-link actions.
  await expect(page.locator("video")).toBeVisible();
  await expect(page.getByRole("button", { name: "Download MP4" })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Copy Share Link" }),
  ).toBeVisible();

  // Follow the share slug and assert the public page renders the player.
  const shareHref = await page
    .getByRole("button", { name: "Open Share Page" })
    .getAttribute("href");
  expect(shareHref).toMatch(/^\/c\//);

  await page.goto(shareHref!);
  await expect(page.locator("video")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByRole("button", { name: "Download MP4" })).toBeVisible();
});

import { expect, test } from "@playwright/test";
import demo from "../lib/demo-data.json";

test("the sample player works on every page without a backend", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const apiCalls: string[] = [];
  page.on("request", (request) => {
    if (/get-stats|timelines?|generate-recap/.test(new URL(request.url()).pathname) &&
        !request.url().startsWith("http://localhost")) {
      apiCalls.push(request.url());
    }
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Try the sample player" }).click();

  await expect(page).toHaveURL(/\/stats$/);
  await expect(page.getByRole("heading", { name: "Sample Player#DEMO" })).toBeVisible();
  await expect(page.getByText(`${demo.stats.profile.total_matches} games`)).toBeVisible();
  await expect(page.getByRole("note")).toContainText("made up");

  await page.getByRole("link", { name: "Timeline" }).click();
  await expect(page.getByText(`${demo.timeline.total_matches} matches analyzed`)).toBeVisible();
  await expect(page.getByText(demo.timeline.playstyle_identity.consistency)).toBeVisible();
  await expect(page.getByRole("note")).toBeVisible();

  await page.getByRole("link", { name: "Recap" }).click();
  await page.getByRole("button", { name: "Generate AI Recap" }).click();
  await expect(page.getByText(demo.recap.recap.fun_highlight)).toBeVisible();
  await expect(page.getByRole("note")).toContainText("not AI output");

  expect(errors).toEqual([]);
  expect(apiCalls).toEqual([]);
});

test("a real search loads stats, then timelines, and says when data is partial", async ({ page }) => {
  const calls: string[] = [];
  const answers: Record<string, unknown> = {
    "/get-stats": {
      ...demo.stats,
      profile: { ...demo.stats.profile, gameName: "Someone", tagLine: "NA1" },
      sync: { complete: false, new_matches: 0, failed_matches: 3 },
    },
    "/process-timelines": { processed: 0, skipped: 0, failed: 0 },
    "/get-timeline-stats": demo.timeline,
  };
  for (const [path, json] of Object.entries(answers)) {
    await page.route(`**${path}?*`, (route) => {
      calls.push(path);
      return route.fulfill({ json, headers: { "access-control-allow-origin": "*" } });
    });
  }

  await page.goto("/");
  await page.getByLabel("Riot ID").fill("Someone#NA1");
  await page.getByLabel("Riot ID").press("Enter");

  await expect(page.getByRole("heading", { name: "Someone#NA1" })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "already saved" })).toBeVisible();
  await expect(page.getByRole("note")).toHaveCount(0);
  expect(calls).toEqual(Object.keys(answers));
});

test("a failed search shows the backend's message and stays on the page", async ({ page }) => {
  await page.route("**/get-stats?*", (route) =>
    route.fulfill({
      status: 404,
      json: { error: "Riot ID not found. Check the name and tag." },
      headers: { "access-control-allow-origin": "*" },
    })
  );
  await page.goto("/");
  await page.getByLabel("Riot ID").fill("Nobody#NA1");
  await page.getByRole("button", { name: "Search" }).click();
  await expect(page.getByText("Riot ID not found. Check the name and tag.")).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
});

for (const path of ["/stats", "/timeline", "/recap"]) {
  test(`${path} sends visitors with nothing loaded to the home page`, async ({ page }) => {
    await page.goto(path);
    await expect(page).toHaveURL(/\/$/);
  });
}

test("pages fit a phone screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);

  await page.goto("/");
  expect(await overflow()).toBeLessThanOrEqual(0);
  await page.getByRole("button", { name: "Try the sample player" }).click();
  await expect(page).toHaveURL(/\/stats$/);
  expect(await overflow()).toBeLessThanOrEqual(0);
  await page.getByRole("link", { name: "Timeline" }).click();
  await expect(page.getByRole("heading", { name: "Timeline Analytics" })).toBeVisible();
  expect(await overflow()).toBeLessThanOrEqual(0);
});

import { expect, test } from "@playwright/test";
import { mountConsole } from "./console.mjs";

test("PWA manifest, icons, and offline page are packaged and valid", async ({ page }) => {
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  await mountConsole(page);

  const manifestLink = page.locator('link[rel="manifest"]');
  await expect(manifestLink).toHaveAttribute("href", "/manifest.webmanifest");
  await expect(page.locator('meta[name="apple-mobile-web-app-capable"]')).toHaveAttribute("content", "yes");

  const manifest = await page.evaluate(async () => {
    const res = await fetch("/manifest.webmanifest");
    return { status: res.status, contentType: res.headers.get("content-type"), json: await res.json() };
  });
  expect(manifest.status).toBe(200);
  expect(manifest.contentType).toContain("application/manifest+json");
  expect(manifest.json.display).toBe("standalone");
  expect(manifest.json.start_url).toBe("/");
  expect(manifest.json.background_color).toBe("#0f1513");
  expect(manifest.json.theme_color).toBe("#0f1513");
  expect(manifest.json.icons.some(i => i.purpose === "maskable" && i.sizes === "512x512")).toBe(true);

  for (const icon of manifest.json.icons) {
    const [w, h] = icon.sizes.split("x").map(Number);
    const dims = await page.evaluate(async src => {
      const img = new Image();
      img.src = src;
      await img.decode();
      return [img.naturalWidth, img.naturalHeight];
    }, icon.src);
    expect(dims).toEqual([w, h]);
  }

  await page.goto("https://console.test/offline.html");
  await expect(page.getByRole("heading", { name: "Offline" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Try again" })).toHaveAttribute("href", "/");
  expect(errors).toEqual([]);
});

test("Install app button appears on beforeinstallprompt and calls prompt()", async ({ page }) => {
  await mountConsole(page);
  await expect(page.getByRole("button", { name: "Install Muxceus app" })).toHaveCount(0);

  await page.evaluate(() => {
    window.__promptCalls = 0;
    const ev = new Event("beforeinstallprompt", { cancelable: true });
    ev.prompt = async () => { window.__promptCalls += 1; };
    ev.userChoice = Promise.resolve({ outcome: "accepted" });
    window.dispatchEvent(ev);
  });

  const btn = page.getByRole("button", { name: "Install Muxceus app" });
  await expect(btn).toBeVisible();
  await btn.click();
  expect(await page.evaluate(() => window.__promptCalls)).toBe(1);
  await expect(btn).toHaveCount(0);

  // Mobile drawer touch target check when install prompt is available.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => {
    const ev = new Event("beforeinstallprompt", { cancelable: true });
    ev.prompt = async () => {};
    ev.userChoice = Promise.resolve({ outcome: "dismissed" });
    window.dispatchEvent(ev);
  });
  await page.getByRole("button", { name: "Menu", exact: true }).click();
  const mobileBtn = page.getByRole("dialog").getByRole("button", { name: "Install Muxceus app" });
  await expect(mobileBtn).toBeVisible();
  const box = await mobileBtn.boundingBox();
  expect(box.height).toBeGreaterThanOrEqual(44);
});

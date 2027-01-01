import { expect, test } from "@playwright/test";
import { mountConsole } from "./console.mjs";

const logo = page => page.getByRole("img", { name: "Muxceus", exact: true });

test("Crosshair branding and the packaged favicon work on desktop and mobile", async ({ page }) => {
  await mountConsole(page);
  await expect(page.locator("h1")).toHaveText("Overview");
  await expect(page.locator(":root")).toHaveCSS("--accent", /^#b4ff55$/i);
  for (const [path, size] of [["/favicon.svg", 256], ["/favicon-32.png", 32], ["/apple-touch-icon.png", 180]]) {
    const icon = page.locator(`link[rel$="icon"][href="${path}"]`);
    await expect(icon).toHaveCount(1);
    expect(await icon.evaluate(async link => {
      const image = new Image();
      image.src = link.href;
      await image.decode();
      return [image.naturalWidth, image.naturalHeight];
    })).toEqual([size, size]);
  }

  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(logo(page)).toBeInViewport();
    if (width === 1440) {
      await page.getByRole("button", { name: "Collapse navigation" }).click();
      await expect(logo(page)).toHaveAttribute("viewBox", "0 0 191 178");
    } else {
      await page.getByRole("button", { name: "Menu", exact: true }).click();
      await expect(page.getByRole("dialog").getByRole("img", { name: "Muxceus" })).toHaveAttribute("viewBox", "0 0 1210 178");
    }
  }
});

test("the palette persists through sign-in and reload and can be switched in the mobile drawer", async ({ page }) => {
  await mountConsole(page, { loggedIn: false });
  const root = page.locator("html");
  const themeColor = page.locator('meta[name="theme-color"]');
  const password = page.getByLabel("Password", { exact: true });
  await password.fill("test-value");
  await page.getByRole("button", { name: "Switch to light mode" }).click();
  await expect(root).toHaveCSS("--accent", /^#347a16$/i);
  await expect(themeColor).toHaveAttribute("content", "#eef2e9");
  await expect(password).toHaveValue("test-value");
  await page.getByLabel("Authenticator code").fill("123456");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview", level: 1, exact: true })).toBeVisible();
  await expect(root).toHaveAttribute("data-theme", "light");
  await page.reload();
  await expect(root).toHaveAttribute("data-theme", "light");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Menu", exact: true }).click();
  await page.getByRole("button", { name: "Switch to dark mode" }).click();
  await expect(root).toHaveAttribute("data-theme", "dark");
  await expect(themeColor).toHaveAttribute("content", "#0f1513");
  await page.reload();
  await expect(page.locator("h1")).toHaveText("Overview");
  await expect(root).toHaveAttribute("data-theme", "dark");
});

for (const reducedMotion of ["no-preference", "reduce"]) {
  test(`sign-in motion respects prefers-reduced-motion: ${reducedMotion}`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion });
    // Capture short animations on mount, even if they finish before Playwright checks the logo.
    await page.addInitScript(() => {
      const observer = new MutationObserver(() => {
        const identity = document.querySelector(".login-identity");
        if (!identity) return;
        window.loginMotion = identity.getAnimations({ subtree: true })
          .map(animation => animation.effect.getComputedTiming().endTime);
        observer.disconnect();
      });
      observer.observe(document, { subtree: true, childList: true });
    });
    await mountConsole(page, { loggedIn: false });
    await expect(page.locator(".login-identity")).toBeVisible();
    await expect(logo(page)).toBeInViewport();
    const durations = await page.evaluate(() => window.loginMotion);
    if (reducedMotion === "reduce") {
      expect(durations).toEqual([]);
    } else {
      expect(durations.some(ms => ms > 0)).toBe(true);
      expect(durations.every(Number.isFinite)).toBe(true);
    }
  });
}

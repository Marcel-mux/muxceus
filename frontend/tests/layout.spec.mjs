import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { mountConsole } from "./console.mjs";

const routes = ["overview", "live", "agents", "projects", "gateways", "devices", "files", "controls", "settings"];

const cases = [
  ...[320, 390, 768, 820, 1024, 1440].map(width => ({width, theme: "dark"})),
  ...[390, 1440].map(width => ({width, theme: "light"})),
];
for (const {width, theme} of cases) {
  test(`${theme} console layout at ${width}px`, async ({ page }) => {
    const errors = [];
    page.on("pageerror", err => errors.push(err.message));
    await page.setViewportSize({width, height: 900});
    await mountConsole(page, {loggedIn: false});
    if (theme === "light") await page.getByRole("button", { name: "Switch to light mode" }).click();
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    for (const route of ["login", ...routes]) {
      if (route === "overview") {
        await page.getByLabel("Password", {exact:true}).fill("test-value");
        await page.getByLabel("Authenticator code").fill("012 345");
        await page.getByRole("button", {name: "Sign in"}).click();
      } else if (route !== "login") {
        const menu = page.getByRole("button", {name: "Menu", exact: true});
        if (await menu.isVisible()) await menu.click();
        await page.locator(`nav a[href="#${route}"]:visible`).click();
      }
      await expect(page.locator(route === "login" ? ".login-form" : "main .card").first()).toBeVisible();
      await expect(page.locator(".loading-state")).toHaveCount(0);
      await page.evaluate(() => document.fonts.ready);
      expect.soft(await page.evaluate(() =>
        [...document.querySelectorAll("html, .table-wrap, .card, .modal-card, .btn, .metrics button, .event-row")]
          .filter(el => el.scrollWidth > el.clientWidth + 1)
          .map(el => [el.className, el.scrollWidth, el.clientWidth])
      ), route).toEqual([]);
      if (width <= 1024) {
        const undersized = await page.evaluate(() => Array.from(document.querySelectorAll(
          'button, a:not(.skip), summary, select, input:not([type="checkbox"]), textarea, label.check'
        )).filter(el => el.getClientRects().length && (el.offsetWidth < 44 || el.offsetHeight < 44))
          .map(el => [el.outerHTML.slice(0, 75), el.offsetWidth, el.offsetHeight]));
        expect.soft(undersized, route).toEqual([]);
      }
      if (width === 390 || width === 1440) {
        const {violations} = await new AxeBuilder({page}).withTags(["wcag2a","wcag2aa","wcag21a","wcag21aa"]).analyze();
        expect.soft(violations.map(v => [v.id, v.nodes.map(n => n.target)]), route).toEqual([]);
      }
      if (process.env.UI_SCREENSHOTS) {
        await page.screenshot({path: `${process.env.UI_SCREENSHOTS}/${theme}-${route}-${width}.png`, fullPage: true});
      }
    }
    expect(errors).toEqual([]);
  });
}

import { expect, test } from "@playwright/test";
import { mountConsole } from "./console.mjs";

test.use({
  launchOptions: {
    executablePath: process.env.CHROMIUM_PATH,
    ignoreDefaultArgs: ["--hide-scrollbars"],
    args: ["--disable-blink-features=OverlayScrollbars"],
  },
});

const thumbByTheme = {
  dark: {
    rest: "rgba(240, 241, 238, 0.24)",
    hover: "rgba(240, 241, 238, 0.38)",
    active: "rgba(240, 241, 238, 0.5)",
  },
  light: {
    rest: "rgba(24, 26, 23, 0.24)",
    hover: "rgba(24, 26, 23, 0.38)",
    active: "rgba(24, 26, 23, 0.5)",
  },
};

function readScrollbarStyles(selector) {
  const el = document.querySelector(selector);
  if (!el) return null;
  const base = getComputedStyle(el);
  const bar = getComputedStyle(el, "::-webkit-scrollbar");
  const track = getComputedStyle(el, "::-webkit-scrollbar-track");
  const corner = getComputedStyle(el, "::-webkit-scrollbar-corner");
  const button = getComputedStyle(el, "::-webkit-scrollbar-button");
  const thumb = getComputedStyle(el, "::-webkit-scrollbar-thumb");
  const root = getComputedStyle(document.documentElement);
  return {
    scrollbarWidth: base.scrollbarWidth,
    scrollbarColor: base.scrollbarColor,
    barWidth: bar.width,
    barHeight: bar.height,
    trackBg: track.backgroundColor,
    cornerBg: corner.backgroundColor,
    buttonDisplay: button.display,
    thumbBg: thumb.backgroundColor,
    thumbBorderWidth: thumb.borderTopWidth,
    thumbBorderColor: thumb.borderTopColor,
    thumbRadius: thumb.borderTopLeftRadius,
    thumbClip: thumb.backgroundClip,
    tokens: {
      rest: root.getPropertyValue("--scrollbar-thumb").trim(),
      hover: root.getPropertyValue("--scrollbar-thumb-hover").trim(),
      active: root.getPropertyValue("--scrollbar-thumb-active").trim(),
    },
    gutterY: el === document.documentElement
      ? window.innerWidth - el.clientWidth
      : el.offsetWidth - el.clientWidth - parseFloat(base.borderLeftWidth) - parseFloat(base.borderRightWidth),
    gutterX: el === document.documentElement
      ? window.innerHeight - el.clientHeight
      : el.offsetHeight - el.clientHeight - parseFloat(base.borderTopWidth) - parseFloat(base.borderBottomWidth),
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
    scrollWidth: el.scrollWidth,
    clientWidth: el.clientWidth,
  };
}

async function expectStyledScroller(page, selector, theme, { checkGutterY = false, checkGutterX = false } = {}) {
  const s = await page.evaluate(readScrollbarStyles, selector);
  expect(s, selector).not.toBeNull();
  expect(s.scrollbarWidth, `${selector} scrollbarWidth`).toBe("auto");
  expect(s.barWidth, `${selector} barWidth`).toBe("10px");
  expect(s.barHeight, `${selector} barHeight`).toBe("10px");
  expect(s.trackBg, `${selector} trackBg`).toBe("rgba(0, 0, 0, 0)");
  expect(s.cornerBg, `${selector} cornerBg`).toBe("rgba(0, 0, 0, 0)");
  expect(s.buttonDisplay, `${selector} buttonDisplay`).toBe("none");
  expect(s.thumbBg, `${selector} thumbBg`).toBe(thumbByTheme[theme].rest);
  expect(s.thumbBorderWidth, `${selector} thumbBorderWidth`).toBe("2px");
  expect(s.thumbBorderColor, `${selector} thumbBorderColor`).toBe("rgba(0, 0, 0, 0)");
  expect(s.thumbRadius, `${selector} thumbRadius`).toBe("999px");
  expect(s.thumbClip, `${selector} thumbClip`).toBe("content-box");
  if (checkGutterY) expect(s.gutterY, `${selector} gutterY`).toBe(10);
  if (checkGutterX) expect(s.gutterX, `${selector} gutterX`).toBe(10);
  return s;
}

async function expectNativeScroller(page, selector) {
  const s = await page.evaluate(readScrollbarStyles, selector);
  expect(s, selector).not.toBeNull();
  expect(s.scrollbarWidth, `${selector} scrollbarWidth`).toBe("auto");
  expect(s.barWidth, `${selector} barWidth`).toBe("auto");
  expect(s.barHeight, `${selector} barHeight`).toBe("auto");
  return s;
}

function makeLongDiff() {
  return Array.from({ length: 45 }, (_, i) => {
    const prefix = i % 3 === 0 ? "+" : i % 3 === 1 ? "-" : " ";
    return `${prefix}line_${String(i + 1).padStart(2, "0")} = "abcdefghijklmnopqrstuvwxyz_0123456789_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789";`;
  }).join("\n");
}

function makeManyEvents(count) {
  const now = Date.now();
  return Array.from({ length: count }, (_, i) => ({
    id: 200 - i,
    source: i % 2 === 0 ? "codex" : "hermes",
    ts: new Date(now - 60000 * i).toISOString(),
    ts_ms: now - 60000 * i,
    action: "session_activity",
    category: "agent",
    severity: "info",
    actor: "operator",
    project: "muxceus",
    confidence: "exact",
    model: "example-model",
    details_json: JSON.stringify({ index: i, note: "x".repeat(120) }),
    summary: `Scrollbar verification event #${i + 1}`,
  }));
}

for (const theme of ["dark", "light"]) {
  test(`desktop ${theme} theme applies slim scrollbars across root and nested scrollers`, async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 620 });
    const diff = makeLongDiff();
    if (theme === "light") {
      await page.addInitScript(() => localStorage.setItem("muxceus.theme", "light"));
    }
    await mountConsole(page, {
      override({ key, result }) {
        if (key === "overview") {
          result.overview.recent_events = makeManyEvents(18);
        } else if (key === "events") {
          result.events.events = makeManyEvents(8);
        } else if (key === "files") {
          result.files.changes[0].diff_summary = diff;
        } else if (key.endsWith("/rollback-preview")) {
          return {
            json: {
              can_rollback: true,
              reason: "Restore saved snapshot.",
              strategy: "snapshot_restore",
              file_change: result.files.changes[0],
              diff,
            },
          };
        }
      },
    });
    await expect(page.locator(".latest-events .event-timeline")).toBeVisible();
    await expect(page.locator(".loading-state")).toHaveCount(0);
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);

    // Root, sidebar, and Latest events all overflow at 1440x620 with 18 events.
    const rootStyle = await expectStyledScroller(page, ":root", theme, { checkGutterY: true });
    expect(rootStyle.tokens.hover).not.toBe(rootStyle.tokens.rest);
    expect(rootStyle.tokens.active).not.toBe(rootStyle.tokens.hover);
    await expectStyledScroller(page, ".app-shell > .sidebar", theme, { checkGutterY: true });
    await expectStyledScroller(page, ".latest-events .event-timeline", theme, { checkGutterY: true });

    // Confirm real CSS fallback rule for browsers without ::-webkit-scrollbar exists.
    const hasFallbackAndStates = await page.evaluate(() => {
      let hasFallback = false;
      let hasHover = false;
      let hasActive = false;
      const walk = rules => {
        for (const r of rules) {
          if (r.selectorText?.includes("::-webkit-scrollbar-thumb:hover")) hasHover = true;
          if (r.selectorText?.includes("::-webkit-scrollbar-thumb:active")) hasActive = true;
          if (r.conditionText?.includes("not selector(::-webkit-scrollbar)")) {
            if (r.cssText.includes("scrollbar-width: thin") && r.cssText.includes("scrollbar-color:")) {
              hasFallback = true;
            }
          }
          if (r.cssRules) walk(r.cssRules);
        }
      };
      for (const sheet of document.styleSheets) walk(sheet.cssRules);
      return { hasFallback, hasHover, hasActive };
    });
    expect(hasFallbackAndStates).toEqual({ hasFallback: true, hasHover: true, hasActive: true });

    // Verify native scrolling still advances on root, sidebar, and Latest events.
    const scrolled = await page.evaluate(() => {
      const root = document.documentElement;
      const sidebar = document.querySelector(".app-shell > .sidebar");
      const timeline = document.querySelector(".latest-events .event-timeline");
      root.scrollTop = 180;
      sidebar.scrollTop = 80;
      timeline.scrollTop = 120;
      return {
        root: root.scrollTop,
        sidebar: sidebar.scrollTop,
        timeline: timeline.scrollTop,
      };
    });
    expect(scrolled.root).toBeGreaterThan(0);
    expect(scrolled.sidebar).toBeGreaterThan(0);
    expect(scrolled.timeline).toBeGreaterThan(0);

    // Table wrap horizontal scrolling.
    const tableWrap = page.locator(".table-wrap").first();
    await expectStyledScroller(page, ".table-wrap", theme);
    await tableWrap.evaluate(el => {
      el.firstElementChild.style.minWidth = `${el.clientWidth + 240}px`;
    });
    const tableCheck = await expectStyledScroller(page, ".table-wrap", theme, { checkGutterX: true });
    expect(tableCheck.scrollWidth).toBeGreaterThan(tableCheck.clientWidth);
    const tableScrollLeft = await tableWrap.evaluate(el => {
      el.scrollLeft = 90;
      return el.scrollLeft;
    });
    expect(tableScrollLeft).toBeGreaterThan(0);

    // Event JSON modal (.modal-body + .event-json).
    await page.locator('nav a[href="#live"]:visible').click();
    await page.locator(".event-row").first().focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await page.locator(".event-raw summary").focus();
    await page.keyboard.press("Enter");
    await expectStyledScroller(page, ".modal-body", theme, { checkGutterY: true });
    await expectStyledScroller(page, ".event-json", theme);
    const modalScroll = await page.evaluate(() => {
      const body = document.querySelector(".modal-body");
      body.scrollTop = 80;
      return body.scrollTop;
    });
    expect(modalScroll).toBeGreaterThan(0);
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);

    // Diff modal (.modal-body + .diff-box).
    await page.locator('nav a[href="#files"]:visible').click();
    await page.getByRole("button", { name: /^View diff for / }).first().focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("dialog")).toBeVisible();
    await expectStyledScroller(page, ".modal-body", theme);
    const diffStyle = await expectStyledScroller(page, ".diff-box", theme, { checkGutterY: true });
    expect(diffStyle.scrollHeight).toBeGreaterThan(diffStyle.clientHeight);
    const diffScrolled = await page.evaluate(() => {
      const box = document.querySelector(".diff-box");
      box.scrollTop = 100;
      return box.scrollTop;
    });
    expect(diffScrolled).toBeGreaterThan(0);
  });
}

test("mobile viewport and breakpoint boundary keep native scrollbars", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mountConsole(page);
  await expect(page.locator(".latest-events .event-timeline")).toBeVisible();
  await expect(page.locator(".loading-state")).toHaveCount(0);

  await expectNativeScroller(page, ":root");
  await expectNativeScroller(page, ".latest-events .event-timeline");
  await expectNativeScroller(page, ".table-wrap");

  await page.getByRole("button", { name: "Menu", exact: true }).click();
  await expect(page.locator(".drawer .sidebar")).toBeVisible();
  await expectNativeScroller(page, ".drawer .sidebar");
  await page.keyboard.press("Escape");

  // Just below the 1081px desktop breakpoint must also stay native.
  await page.setViewportSize({ width: 1080, height: 720 });
  await expectNativeScroller(page, ":root");
  await expectNativeScroller(page, ".latest-events .event-timeline");
  await expectNativeScroller(page, ".table-wrap");
});

test("forced-colors mode keeps native scrollbars on desktop", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 620 });
  await page.emulateMedia({ forcedColors: "active" });
  await mountConsole(page);
  await expect(page.locator(".latest-events .event-timeline")).toBeVisible();
  await expect(page.locator(".loading-state")).toHaveCount(0);

  const root = await expectNativeScroller(page, ":root");
  expect(root.gutterY).toBe(15);
  await expectNativeScroller(page, ".app-shell > .sidebar");
  await expectNativeScroller(page, ".latest-events .event-timeline");
  await expectNativeScroller(page, ".table-wrap");
});

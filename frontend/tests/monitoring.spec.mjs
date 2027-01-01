import { expect, test } from "@playwright/test";
import { heatmapFor, mountConsole } from "./console.mjs";

const button = (page, name) => page.getByRole("button", { name, exact: true });
const nav = (page, name) => page.getByRole("navigation").getByRole("link", { name });

test("sign-in validates the code, recovers from rejection and clears the session", async ({ page }) => {
  let attempts = 0;
  await mountConsole(page, {
    loggedIn: false,
    override: ({ key, req }) => {
      if (key !== "auth/login") return;
      expect(req.postDataJSON().totp_code).toBe("012345");
      if (++attempts === 1) return { status: 401, json: { detail: "Invalid credentials or 2FA code" } };
    },
  });
  const password = page.getByLabel("Password", { exact: true });
  const code = page.getByLabel("Authenticator code");
  await password.fill("test-only");
  await button(page, "Show password").click();
  await expect(password).toHaveAttribute("type", "text");
  await button(page, "Hide password").click();
  await expect(password).toHaveAttribute("type", "password");
  await code.fill("123");
  await button(page, "Sign in").click();
  await expect(code).toBeFocused();
  expect(attempts).toBe(0);
  await code.fill("012 345");
  await button(page, "Sign in").click();
  await expect(page.getByRole("alert")).toContainText("Invalid credentials");
  await expect(code).toHaveValue("");
  await code.fill("012345");
  await code.press("Enter");
  await expect(page.getByRole("heading", {name: "Overview", level: 1, exact: true})).toBeVisible();
  await button(page, "Sign out").click();
  await expect(password).toHaveValue("");
});

test("keyboard navigation and dialog focus survive a route change", async ({ page }) => {
  await mountConsole(page);
  await expect(page.locator(".event-row").first()).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", {name:"Skip to content"})).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  await button(page, "Collapse navigation").click();
  await nav(page, "Live feed").click();
  await button(page, "Expand navigation").click();
  const first = page.locator(".event-row").first();
  await first.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toContainText('"details": "invalid"');
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(first).toBeFocused();
  await page.goBack();
  await expect(page.locator("h1")).toHaveText("Overview");
  await page.setViewportSize({ width: 390, height: 844 });
  const menu = button(page, "Menu");
  await menu.click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toBeFocused();
  await menu.click();
  await nav(page, "Gateways").click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator("h1")).toHaveText("Gateways");
  await page.reload();
  await expect(page.locator("h1")).toHaveText("Gateways");
});

test("mobile menu slides in and out and returns keyboard focus", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await mountConsole(page);
  const menu = button(page, "Menu");
  const drawer = page.locator(".drawer");
  await drawer.evaluate(el => {
    el.dataset.slides = "";
    el.addEventListener("transitionend", event => {
      if (event.target !== el || event.pseudoElement || event.propertyName !== "transform") return;
      el.dataset.slides += el.open ? "open " : "closed";
    });
  });
  await menu.click();
  await expect(drawer).toHaveAttribute("data-slides", "open ");
  await expect(drawer.locator(".sidebar")).toHaveCSS("backdrop-filter", /blur\(/);
  await expect(drawer).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
  await page.keyboard.press("Escape");
  await expect(drawer).toHaveAttribute("data-slides", "open closed");
  await expect(drawer).toBeHidden();
  await expect(menu).toBeFocused();
});

test("cards stagger, blur, and roll numbers while honoring reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.addInitScript(() => {
    window.__metricSnapshots = [];
    const observer = new MutationObserver(() => {
      const value = document.querySelector(".metrics button strong")?.textContent?.trim();
      if (value && window.__metricSnapshots.at(-1) !== value) window.__metricSnapshots.push(value);
      const cards = document.querySelectorAll(".metrics > .card");
      if (cards.length === 4 && !window.__cardMotion) {
        window.__cardMotion = [...cards].map(card => ({
          delay: getComputedStyle(card).animationDelay,
          blur: getComputedStyle(card).backdropFilter,
          animations: card.getAnimations().map(a => a.effect.getComputedTiming().endTime),
        }));
      }
    });
    observer.observe(document, { subtree: true, childList: true, characterData: true });
  });
  await mountConsole(page, {
    override: ({ key, url, result }) => {
      if (key !== "overview") return;
      const days = Number(url.searchParams.get("days"));
      if (days === 7) {
        return { json: { ...result.overview, days: 7, bucket_hours: 24, period_totals: { ...result.overview.period_totals, events: 2400 } } };
      }
    },
  });
  const eventsMetric = page.locator(".metrics button strong").first();
  await expect(eventsMetric).toHaveText("1,727");
  await expect(page.locator(".health-value strong")).toHaveText("90%");
  await expect(page.locator(".app-shell > .sidebar")).toHaveCSS("backdrop-filter", /blur\(/);
  const motion = await page.evaluate(() => ({
    cardMotion: window.__cardMotion,
    snapshots: window.__metricSnapshots,
  }));
  expect(motion.cardMotion).toHaveLength(4);
  expect(motion.cardMotion.map(item => item.delay)).toEqual(["0s", "0.04s", "0.08s", "0.12s"]);
  expect(motion.cardMotion.every(item => /blur\(/.test(item.blur))).toBe(true);
  expect(motion.cardMotion.every(item => item.animations.some(ms => ms > 0) && item.animations.every(Number.isFinite))).toBe(true);
  expect(motion.snapshots.length).toBeGreaterThan(1);
  expect(motion.snapshots.every(value => !value.startsWith("-"))).toBe(true);
  expect(motion.snapshots.at(-1)).toBe("1,727");

  await page.evaluate(() => { window.__metricSnapshots = []; });
  await page.getByRole("group", { name: "Reporting period" }).getByRole("button", { name: "7d" }).click();
  await expect(eventsMetric).toHaveText("2,400");
  expect(await page.evaluate(() => window.__metricSnapshots.length)).toBeGreaterThan(1);

  await page.emulateMedia({ reducedMotion: "reduce" });
  await page.reload();
  await expect(eventsMetric).toHaveText("1,727");
  expect(await page.evaluate(() => window.__metricSnapshots)).toEqual(["1,727"]);
  const reducedAnimations = await page.locator(".metrics > .card").evaluateAll(
    cards => cards.flatMap(card => card.getAnimations().map(a => a.effect.getComputedTiming().endTime))
  );
  expect(reducedAnimations).toEqual([]);
  await expect(page.locator(".metrics > .card").first()).toHaveCSS("backdrop-filter", /blur\(/);
});

test("overview shortcuts open the corresponding reports and settings", async ({ page }) => {
  const requests = await mountConsole(page);
  for (const [name, title] of [
    ["Agent activity", "Agents & models"], ["View usage", "Agents & models"],
    ["View all", "Gateways"], [/Discord ·/, "Settings"],
  ]) {
    await page.getByRole("main").getByRole("link", { name }).click();
    await expect(page.locator("h1")).toHaveText(title);
    if (title === "Settings") {
      await page.getByText("Connection details").click();
      await expect(page.locator("details dl")).toBeVisible();
      await page.getByLabel("Restrict access to the IP allowlist").uncheck();
      await button(page, "Save settings").click();
      await expect(page.getByRole("dialog")).toContainText("Turn off the IP allowlist?");
      await button(page, "Cancel").click();
      await button(page, "Discard changes").click();
    }
    await page.goBack();
    await expect(page.locator("h1")).toHaveText("Overview");
  }
  await nav(page, "Devices & SSH").click();
  await expect(page.locator("h1")).toHaveText("Devices & SSH");
  await page.getByLabel("Hide SSH health checks").uncheck();
  await expect.poll(() => requests.filter(r => r.key === "devices").at(-1).url.searchParams.get("hide_noise")).toBe("false");
  expect(requests.every(r => r.method === "GET")).toBe(true);
});

test("overview metrics, recovery from errors and expiry", async ({ page }) => {
  let status = 503;
  await mountConsole(page, {
    override: ({ key }) => key === "overview" && status !== 200
      ? { status, json: { detail: "Service unavailable" } } : null,
  });
  await expect(page.getByRole("alert")).toContainText("Could not load");
  status = 200;
  await button(page, "Try again").click();
  await expect(page.locator(".area-plot svg g")).toHaveCount(2);
  await expect(page.locator(".heat-grid i")).toHaveCount(144);
  await expect(page.locator(".service-list li").first()).toContainText("failed");
  const matrix = page.getByRole("slider", { name: "Agent activity heatmap" });
  const levels = () => matrix.locator("i").evaluateAll(cells => cells.map(cell => cell.dataset.level));
  const agentLevels = await levels();
  for (const [metric, first] of [["Agent events", 6], ["Alerts", 2], ["File changes", 7], ["Events", 31]]) {
    await page.getByRole("button", { name: new RegExp("^" + metric) }).click();
    const chart = page.getByRole("slider", { name: metric + " by hour" });
    await expect(chart).toHaveAttribute("max", "23");
    await chart.press("Home");
    await expect(chart).toHaveValue("0");
    await expect(chart).toHaveAttribute("aria-valuetext", new RegExp("· " + first + " " + metric.toLowerCase() + " ·"));
    await chart.press("ArrowRight");
    await expect(chart).toHaveValue("1");
    await chart.press("Escape");
    await expect(page.locator(".plot-tooltip")).toHaveCount(0);
    await expect(page.locator("#activity-chart .area-plot svg g")).toHaveCount(2);
    expect(await levels()).toEqual(agentLevels);
  }
  status = 503;
  await button(page, "Refresh").click();
  await expect(page.getByRole("alert")).toContainText("Service unavailable");
  await expect(page.locator(".area-plot svg g")).toHaveCount(2);
  status = 401;
  await button(page, "Try again").click();
  await expect(page.getByText("Your session ended.", { exact: false })).toBeVisible();
  await expect(page.locator(".event-list")).toHaveCount(0);
});

test("high event counts and long service names fit a narrow phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 680 });
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      result.overview.period_totals.events = 12345678;
      result.overview.activity_series[0].total = 12344672;
      result.overview.units_summary.units[2].unit = "averylongserviceidentifierforobservability.service";
      return { json: result.overview };
    },
  });
  const metric = page.getByRole("button", { name: /^Events / });
  await expect(metric).toBeVisible();
  await expect(metric).toHaveAccessibleName("Events 12.3M");
  await expect(metric).toHaveAccessibleDescription("12,345,678");
  await page.evaluate(() => document.fonts.ready);
  await page.evaluate(() => window.testStream.onerror());
  await expect(page.locator(".mobile-bar")).toContainText("Connecting");
  const count = metric.locator("strong:visible");
  expect(await count.evaluate(el => el.offsetHeight <= parseFloat(getComputedStyle(el).lineHeight) + 1)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
});

test("overview inspects agent cells, compares event hours and opens timeline details", async ({ page }) => {
  await mountConsole(page);
  await expect(page.locator(".health-value strong")).toHaveText("90%");
  const telemetry = page.getByRole("region", {name: "Host telemetry"});
  await expect(telemetry.locator(".telemetry-value")).toHaveText(["12.5%", "37.5%", "50%"]);
  await expect(telemetry.locator(".telemetry-capacity")).toHaveText(["6.0 GB / 16.0 GB", "128.0 GB / 256.0 GB"]);
  await expect(telemetry.locator(".telemetry-bar span").last()).toHaveAttribute("style", "width: 50%;");
  await expect(page.getByRole("button", { name: /^Events / })).toContainText("+69%");
  const hourly = page.getByRole("slider", { name: "Events by hour" });
  await hourly.press("Home");
  await expect(hourly).toHaveAttribute("aria-valuetext", /31 events · 93 previous/);
  await hourly.press("End");
  await expect(hourly).toHaveValue("23");
  const matrix = page.getByRole("slider", { name: "Agent activity heatmap" });
  await expect(matrix).toHaveAttribute("aria-valuemax", "143");
  await matrix.locator("i").first().hover();
  await expect(matrix).toHaveAttribute("aria-valuetext", /1 event$/);
  await expect(page.locator(".heat-detail")).toContainText("1 event");
  await matrix.locator("i").nth(6).click();
  await expect(matrix).toHaveAttribute("aria-valuenow", "6");
  await expect(page.locator(".heat-detail")).toContainText("2 events");
  await matrix.press("Home");
  await matrix.press("ArrowRight");
  await matrix.press("ArrowDown");
  await expect(matrix).toHaveAttribute("aria-valuenow", "7");
  await matrix.press("Escape");
  await expect(matrix.locator(".inspected")).toHaveCount(0);
  const first = page.locator(".event-timeline button").first();
  await first.press("Enter");
  await expect(page.getByRole("dialog")).toContainText("Event #37 · codex");
  await page.keyboard.press("Escape");
  await expect(first).toBeFocused();
});

test("missing baselines and empty inventories never produce fictitious percentages", async ({ page }) => {
  await mountConsole(page, {
    empty: true,
    override: ({ key, result }) => {
      if (key !== "overview") return;
      result.overview.activity_series[0].total = 10;
      result.overview.heatmap.total[0] = 10;
      result.overview.period_totals.events = 10;
      result.overview.activity_series[0].agents = 4;
      result.overview.heatmap.agents[0] = 4;
      result.overview.period_totals.agent_events = 4;
      return { json: result.overview };
    },
  });
  await expect(page.locator(".health-value strong")).toHaveText("–");
  const telemetry = page.getByRole("region", {name: "Host telemetry"});
  await expect(telemetry.locator(".telemetry-value")).toHaveText(["Unavailable", "Unavailable", "Unavailable"]);
  await expect(telemetry.locator(".telemetry-bar span")).toHaveCount(0);
  await expect(page.locator(".metrics")).not.toContainText("%");
  await expect(page.locator(".metrics")).not.toContainText(/Infinity|NaN/);
  await expect(page.locator(".gauge-progress")).toHaveCount(0);
  await expect(page.getByRole("slider", { name: "Agent activity heatmap" })).toBeVisible();
  await expect(page.locator(".heat-detail")).toContainText("Peak · 4 events");
  await expect(page.locator('.heat-grid [data-level="5"]')).toHaveCount(1);
  await expect(page.locator('.heat-grid [data-level="0"]')).toHaveCount(143);
});

test("a phone tap reveals the selected chart with readable token labels", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 680 });
  await mountConsole(page);
  await page.getByRole("button", { name: /^File changes / }).click();
  await expect(page.getByRole("heading", { name: "File changes overview" })).toBeInViewport();
  const heights = await page.locator(".agent-figures dt").evaluateAll(labels => labels.map(label => label.offsetHeight));
  expect(new Set(heights).size).toBe(1);
});

test("one-day retention keeps the current chart and omits comparisons", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key === "overview") return { json: { ...result.overview, retention_days: 1, previous_activity_series: [] } };
    },
  });
  const hourly = page.getByRole("slider", { name: "Events by hour" });
  await hourly.press("Home");
  await expect(hourly).toHaveAttribute("aria-valuetext", /31 events$/);
  await expect(page.locator(".area-plot svg g")).toHaveCount(1);
  await expect(page.locator(".chart-legend")).not.toContainText("Previous");
  await expect(page.locator(".metrics")).not.toContainText("%");
});

test("overview switches the whole report between hourly and daily ranges", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 840 });
  const requests = await mountConsole(page, {
    override: ({ key, url, result }) => {
      if (key !== "overview") return;
      const days = Number(url.searchParams.get("days"));
      if (days !== 7 && days !== 30) return;
      const makeSeries = offset => Array.from({ length: days }, (_, i) => ({
        bucket_ms: Date.UTC(2026, 0, 31 - days - offset + i, 10), total: 123, files: 10, alerts: 0, agents: 45,
      }));
      return { json: {
        ...result.overview, days, bucket_hours: 24,
        activity_series: makeSeries(0),
        heatmap: heatmapFor(makeSeries(0), days === 7 ? 24 : 8),
        previous_activity_series: days === 7 ? makeSeries(days) : [],
        period_totals: { ...result.overview.period_totals, events: days * 123, agent_events: days * 45, cost_usd: days },
        top_projects: [{ project: days === 7 ? "weekly project" : "monthly project", events: 123 }],
      } };
    },
  });
  const selector = page.getByRole("group", { name: "Reporting period" });
  await expect(selector.getByRole("button", { name: "24h" })).toHaveAttribute("aria-pressed", "true");
  const daily = page.getByRole("slider", { name: "Events by day" });
  await selector.getByRole("button", { name: "7d" }).click();
  await expect(daily).toHaveAttribute("max", "6");
  const matrix = page.getByRole("slider", { name: "Agent activity heatmap" });
  await expect(matrix.locator("i")).toHaveCount(168);
  await matrix.press("Home");
  await matrix.press("ArrowDown");
  await expect(matrix).toHaveAttribute("aria-valuenow", "24");
  await matrix.press("ArrowRight");
  await expect(matrix).toHaveAttribute("aria-valuenow", "25");
  await expect(page.locator(".chart-legend")).toContainText("Previous 7 days");
  await expect(page.getByRole("button", { name: /^Events 861/ })).toBeVisible();
  await expect(page.getByText("weekly project")).toBeVisible();
  await expect(page.locator(".agent-figures")).toContainText("$7.00");
  await selector.getByRole("button", { name: "30d" }).click();
  await expect(daily).toHaveAttribute("max", "29");
  await expect(page.locator(".chart-legend")).toHaveText("Last 30 days");
  await expect(page.getByText("monthly project")).toBeVisible();
  await expect(matrix.locator("i")).toHaveCount(240);
  await matrix.press("Home");
  await matrix.press("ArrowRight");
  await expect(matrix).toHaveAttribute("aria-valuenow", "8");
  await matrix.press("End");
  await expect(matrix).toHaveAttribute("aria-valuenow", "239");
  const calls = () => requests.filter(r => r.key === "overview" && r.url.searchParams.get("days") === "30").length;
  const beforeRefresh = calls();
  await button(page, "Refresh").click();
  await expect.poll(calls).toBeGreaterThan(beforeRefresh);
  await selector.getByRole("button", { name: "24h" }).click();
  await expect(page.getByRole("slider", { name: "Events by hour" })).toHaveAttribute("max", "23");
});

test("SSE updates merge without duplicates and respect the applied filters", async ({ page }) => {
  const requests = await mountConsole(page, {
    override: ({key, url, result}) => {
      if (key !== "events") return;
      const q = url.searchParams;
      return { json: { events: result.events.events.filter(ev =>
        (!q.get("q") || ev.summary.includes(q.get("q"))) &&
        ["source", "severity", "category"].every(k => !q.get(k) || ev[k] === q.get(k))
      ) } };
    }
  });
  await page.getByRole("link", { name: "Open live feed" }).click();
  const rows = page.locator(".event-row");
  await expect(rows).toHaveCount(5);
  const emit = (id, source, action = "thread_activity") => page.evaluate(({ id, source, action }) => {
    const sample = { id, ts_ms: Date.now() + id, ts: new Date().toISOString(), source, action,
      category: "agent", severity: "info", summary: "Event " + id };
    window.testStream.onmessage({ data: JSON.stringify(sample) });
  }, {id, source, action});
  await emit(38, "codex");
  await emit(38, "codex");
  await emit(39, "ssh", "ssh_healthcheck");
  await expect(rows).toHaveCount(6);
  await page.getByLabel("Source", {exact:true}).selectOption("codex");
  await expect(rows).toHaveCount(2);
  await emit(40, "hermes");
  await expect(rows).toHaveCount(2);
  await page.getByLabel("Search events").fill("console");
  await button(page, "Search").click();
  await expect(rows).toHaveCount(1);
  await emit(41, "codex");
  await expect(rows).toHaveCount(1);
  await button(page, "Clear filters").click();
  await expect(rows).toHaveCount(8);
  await page.getByLabel("Hide SSH health checks").uncheck();
  await expect(rows).toHaveCount(9);
  expect(requests.filter(r => r.key === "events").at(-1).url.searchParams.get("hide_noise")).toBe("false");
});

test("empty datasets stay distinct from errors, including period changes", async ({ page }) => {
  await mountConsole(page, {empty: true});
  await expect(page.getByText("No events in the last 24 hours")).toBeVisible();
  await expect(page.locator('.heat-grid [data-level="0"]')).toHaveCount(144);
  await expect(page.getByText("No agent events in the last 24 hours")).toBeVisible();
  await nav(page, "Agents & models").click();
  for (const [name, period] of [["24h", "24 hours"], ["30d", "30 days"], ["7d", "7 days"]]) {
    await button(page, name).click();
    await expect(page.getByText("Last " + period)).toBeVisible();
    await expect(page.getByText("No activity in this period")).toHaveCount(2);
  }
  await nav(page, "Files & rollback").click();
  await expect(page.getByText("No file changes recorded")).toBeVisible();
  await nav(page, "Devices & SSH").click();
  await expect(page.getByText("No devices recorded")).toBeVisible();
  await nav(page, "Control panel").click();
  await expect(page.getByText("No services configured")).toBeVisible();
});

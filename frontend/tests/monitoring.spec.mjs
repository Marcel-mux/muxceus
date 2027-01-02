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
  await nav(page, "Services").click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.locator("h1")).toHaveText("Services");
  await page.reload();
  await expect(page.locator("h1")).toHaveText("Services");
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
  await expect(page.getByRole("region", { name: "Host telemetry" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Model activity" })).toBeVisible();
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
  for (const [scope, name, title] of [
    ["main", "Agent activity", "Agents & models"],
    [".gateway-activity", "View all", "Agents & models"],
    ["main", "View projects", "Projects"],
    [".services-card", "View all", "Services"],
    ["main", /Discord ·/, "Settings"],
  ]) {
    const target = scope === "main" ? page.getByRole("main") : page.locator(scope);
    await target.getByRole("link", { name }).click();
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
    await page.getByRole("group", { name: "Chart metric" }).getByRole("button", { name: new RegExp("^" + metric) }).click();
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
  const healthRow = page.locator(".health-row > *");
  await expect(healthRow.nth(1)).toHaveAttribute("aria-labelledby", "host-telemetry-title");
  await expect(healthRow.nth(2)).toHaveAttribute("aria-labelledby", "model-activity-title");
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
  await expect(page.getByRole("region", { name: "Model activity" })).toContainText("No model activity");
  const telemetry = page.getByRole("region", {name: "Host telemetry"});
  await expect(telemetry.locator(".telemetry-value")).toHaveText(["Unavailable", "Unavailable", "Unavailable"]);
  await expect(telemetry.locator(".telemetry-bar span")).toHaveCount(0);
  await expect(page.locator(".metrics")).not.toContainText("%");
  await expect(page.locator(".metrics")).not.toContainText(/Infinity|NaN/);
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
    await expect(page.getByText("Last " + period, { exact: true })).toBeVisible();
    await expect(page.getByText("No activity in this period")).toHaveCount(2);
  }
  await nav(page, "Files & rollback").click();
  await expect(page.getByText("No file changes recorded")).toBeVisible();
  await nav(page, "Devices & SSH").click();
  await expect(page.getByText("No devices recorded")).toBeVisible();
  await nav(page, "Control panel").click();
  await expect(page.getByText("No services configured")).toBeVisible();
  await nav(page, "Projects").click();
  await expect(page.getByText("No projects discovered")).toBeVisible();
});

test("projects page lists active and idle projects across folders and deep-links filters", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  const requests = await mountConsole(page);
  await nav(page, "Projects").click();
  await expect(page.locator("h1")).toHaveText("Projects");
  const kpiDelays = await page.locator(".projects-kpis > .card").evaluateAll(els => els.map(el => getComputedStyle(el).animationDelay));
  expect(kpiDelays).toEqual(["0s", "0.04s", "0.08s", "0.12s"]);
  const spacing = await page.evaluate(() => ({
    kpiGap: parseFloat(getComputedStyle(document.querySelector(".projects-kpis")).columnGap),
    gridGap: parseFloat(getComputedStyle(document.querySelector(".projects-grid")).columnGap),
    filterPad: parseFloat(getComputedStyle(document.querySelector(".project-filters")).paddingTop),
  }));
  expect(spacing.kpiGap).toBeGreaterThanOrEqual(12);
  expect(spacing.gridGap).toBeGreaterThanOrEqual(12);
  expect(spacing.filterPad).toBeGreaterThanOrEqual(16);
  const cards = page.locator(".project-card");
  await expect(cards).toHaveCount(3);
  const cardDelays = await cards.evaluateAll(els => els.map(el => getComputedStyle(el).animationDelay));
  expect(cardDelays).toEqual(["0.16s", "0.195s", "0.23s"]);
  await expect(page.getByRole("heading", { name: "demo-web" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "docs-site" })).toBeVisible();

  await page.getByRole("group", { name: "Project location" }).getByRole("button", { name: "T3 Code" }).click();
  await expect(cards).toHaveCount(3);
  await page.getByLabel("Status").selectOption("dirty");
  await expect(cards).toHaveCount(1);
  await expect(cards.first()).toContainText("demo-api");

  await cards.first().getByRole("link", { name: "View events for demo-api" }).click();
  await expect(page.locator("h1")).toHaveText("Live feed");
  await expect(page.getByText("Project: demo-api")).toBeVisible();
  await expect.poll(() => requests.filter(r => r.key === "events").at(-1)?.url.searchParams.get("project")).toBe("demo-api");
});

test("overview Model activity ring selects the top 3 models and Others by token share", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          model_share_summary: {
            top: [
              { model: "gemini-4-helium", provider: "google", calls: 400, tokens: 96000000 },
              { model: "gpt-6.3-astra", provider: "openai", calls: 600, tokens: 70000000 },
              { model: "gpt-6.2-sol", provider: "openai", calls: 60, tokens: 12000000 },
            ],
            others: { count: 4, calls: 55, tokens: 22000000 },
            total_tokens: 200000000,
            total_calls: 1115,
          },
        },
      };
    },
  });
  const card = page.getByRole("region", { name: "Model activity" });
  const arcs = card.locator(".model-arc");
  await expect(arcs).toHaveCount(4);
  await expect(card.locator(".ring-total")).toHaveText("200M");
  await expect(card.locator(".model-ring")).toContainText("7 models");
  const focus = card.locator(".model-focus");
  await expect(focus).toContainText("gemini-4-helium");
  await expect(focus).toContainText("96,000,000 tokens");
  const items = card.locator(".model-share-item");
  await expect(items).toHaveCount(4);
  await expect(items.nth(0)).toContainText("gemini-4-helium");
  await expect(items.nth(0)).toContainText("48%");
  await expect(items.nth(3)).toContainText("Others (4)");
  await expect(items.nth(3)).toContainText("11%");

  // Hit the midpoint of each arc on screen. Model 2 has more events, but fewer tokens.
  const ring = card.locator(".model-ring svg");
  await ring.scrollIntoViewIfNeeded();
  const bounds = await ring.boundingBox();
  for (const [index, fraction, tokens, pct] of [
    [1, .655, "70,000,000", "35%"], [2, .86, "12,000,000", "6%"],
    [3, .945, "22,000,000", "11%"], [0, .24, "96,000,000", "48%"],
  ]) {
    const angle = 2 * Math.PI * fraction;
    await page.mouse.click(bounds.x + bounds.width * (.5 + .415 * Math.sin(angle)),
                           bounds.y + bounds.height * (.5 - .415 * Math.cos(angle)));
    await expect(arcs.nth(index)).toHaveAttribute("data-selected", "true");
    await expect(items.nth(index).getByRole("button")).toHaveAttribute("aria-pressed", "true");
    await expect(focus.locator("strong")).toHaveText(await items.nth(index).locator(".model-share-name").innerText());
    await expect(focus).toContainText(tokens + " tokens");
    await expect(focus.locator("b")).toHaveText(pct);
  }
  await items.last().getByRole("button").press("Enter");
  await expect(focus).toContainText("Others (4)");
  await expect(arcs.last()).toHaveAttribute("data-selected", "true");
  await expect(card.locator(".ring-total")).toHaveText("200M");
  await card.getByRole("link", { name: "Leaderboard" }).click();
  await expect(page.locator("h1")).toHaveText("Agents & models");
});

test("overview Model activity donut uses green and sage tones matching legend swatches in dark and light mode", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          model_share_summary: {
            top: [
              { model: "gemini-4-helium", provider: "google", calls: 400, tokens: 96000000 },
              { model: "gpt-6.3-astra", provider: "openai", calls: 600, tokens: 70000000 },
              { model: "gpt-6.2-sol", provider: "openai", calls: 60, tokens: 12000000 },
            ],
            others: { count: 4, calls: 55, tokens: 22000000 },
            total_tokens: 200000000,
            total_calls: 1115,
          },
        },
      };
    },
  });
  const card = page.getByRole("region", { name: "Model activity" });
  const ringSvg = card.locator(".model-ring svg");
  await expect(ringSvg.locator(":scope > circle")).toHaveCount(0);
  await expect(ringSvg.locator(":scope > path")).toHaveCount(0);
  await expect(card.locator(".model-trace")).toHaveCount(0);

  const readPalette = () => card.evaluate(el => ({
    strokes: [...el.querySelectorAll(".model-segment")].map(n => getComputedStyle(n).stroke),
    swatches: [...el.querySelectorAll(".model-key")].map(n => getComputedStyle(n).backgroundColor),
    caps: [...el.querySelectorAll(".model-segment")].map(n => getComputedStyle(n).strokeLinecap),
    widths: [...el.querySelectorAll(".model-segment")].map(n => getComputedStyle(n).strokeWidth),
    filters: [...el.querySelectorAll(".model-segment")].map(n => getComputedStyle(n).filter),
  }));

  const dark = await readPalette();
  expect(dark.strokes).toEqual(["rgb(180, 255, 85)", "rgb(200, 211, 203)", "rgb(134, 156, 143)", "rgb(90, 106, 98)"]);
  expect(dark.swatches).toEqual(dark.strokes);
  expect(new Set(dark.strokes).size).toBe(4);
  expect(dark.caps).toEqual(["butt", "butt", "butt", "butt"]);
  expect(dark.widths).toEqual(["20px", "20px", "20px", "20px"]);
  expect(dark.filters).toEqual(["none", "none", "none", "none"]);

  await card.locator(".model-share-item").nth(1).getByRole("button").click();
  const darkReselected = await readPalette();
  expect(darkReselected.strokes).toEqual(["rgb(200, 211, 203)", "rgb(180, 255, 85)", "rgb(134, 156, 143)", "rgb(90, 106, 98)"]);
  expect(darkReselected.swatches).toEqual(darkReselected.strokes);

  await page.getByRole("button", { name: "Switch to light mode" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  const light = await readPalette();
  expect(light.strokes).toEqual(["rgb(134, 151, 139)", "rgb(52, 122, 22)", "rgb(97, 116, 105)", "rgb(62, 75, 68)"]);
  expect(light.swatches).toEqual(light.strokes);
  expect(new Set(light.strokes).size).toBe(4);
});

test("overview Model activity handles 100% single model and zero-token states cleanly", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          model_share_summary: {
            top: [{ model: "solo-model", provider: "local", calls: 12, tokens: 5000 }],
            others: null,
            total_tokens: 5000,
            total_calls: 12,
          },
        },
      };
    },
  });
  const card = page.getByRole("region", { name: "Model activity" });
  const segment = card.locator(".model-segment");
  await expect(segment).toHaveCount(1);
  await expect(segment).not.toHaveAttribute("stroke-dasharray");
  await expect(segment).toHaveCSS("stroke", "rgb(180, 255, 85)");
  await expect(card.locator(".model-focus b")).toHaveText("100%");
  await expect(card.locator(".model-ring")).toContainText("1 model");

  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          model_share_summary: {
            top: [{ model: "idle-model", provider: "local", calls: 0, tokens: 0 }],
            others: null,
            total_tokens: 0,
            total_calls: 0,
          },
        },
      };
    },
  });
  await expect(card.locator(".model-arc")).toHaveCount(0);
  await expect(card.locator(".model-ring svg > circle")).toHaveCount(1);
  await expect(card.locator(".model-ring svg > circle")).toHaveAttribute("stroke-width", "20");
  await expect(card.locator(".ring-total")).toHaveText("0");
  await expect(card.locator(".model-focus")).toContainText("No tokens");
});

test.describe("mobile model activity", () => {
  test.use({ hasTouch: true, viewport: { width: 320, height: 780 } });
  test("a tap selects an arc and tiny shares remain selectable in the list", async ({ page }) => {
    await mountConsole(page, {
      override: ({ key, result }) => {
        if (key !== "overview") return;
        return { json: { ...result.overview, model_share_summary: {
          top: [
            { model: "alpha", provider: "local", tokens: 700, calls: 3 },
            { model: "beta", provider: "local", tokens: 299, calls: 10 },
            { model: "tiny", provider: "local", tokens: 1, calls: 1 },
          ],
          total_tokens: 1000, total_calls: 14, others: null,
        } } };
      },
    });
    const ring = page.locator(".model-ring svg");
    await ring.scrollIntoViewIfNeeded();
    const bounds = await ring.boundingBox();
    await page.touchscreen.tap(bounds.x + bounds.width * .085, bounds.y + bounds.height / 2);
    await expect(page.locator(".model-focus strong")).toHaveText("beta");
    await page.getByRole("button", { name: /tiny/ }).tap();
    await expect(page.locator(".model-focus strong")).toHaveText("tiny");
    await expect(page.locator(".model-focus b")).toHaveText("<1%");
    await expect(page.locator(".model-arc").last()).toHaveAttribute("data-selected", "true");
  });
});

test("agents & models leaderboard switches dimensions and ranks by share of tokens, events, or cost", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "agents-models") return;
      return {
        json: {
          ...result["agents-models"],
          by_agent: [
            { agent: "antigravity", runs: 50, errors: 0, input_tokens: 1000, cached_input_tokens: 9000, output_tokens: 500, cost_usd: 1.5 },
            { agent: "codex", runs: 120, errors: 1, input_tokens: 500, cached_input_tokens: 2000, output_tokens: 100, cost_usd: 0.8 },
          ],
          by_gateway: [
            { gateway: "antigravity-t3", runs: 30, errors: 0, input_tokens: 700, cached_input_tokens: 6000, output_tokens: 300, cost_usd: 1.0 },
            { gateway: "codex-t3", runs: 120, errors: 1, input_tokens: 500, cached_input_tokens: 2000, output_tokens: 100, cost_usd: 0.8 },
          ],
          by_model: [
            { provider: "google", model: "gemini-4-helium", gateway: "antigravity-t3", calls: 20, input_tokens: 500, cached_input_tokens: 5000, output_tokens: 200, cost_usd: 0.9, last_used: "2027-01-01T00:00:00Z" },
            { provider: "google", model: "gemini-4-helium", gateway: "antigravity-cli", calls: 10, input_tokens: 200, cached_input_tokens: 1000, output_tokens: 100, cost_usd: 0.3, last_used: "2027-01-01T00:00:00Z" },
            { provider: "", model: "mystery", gateway: "9router", calls: 80, input_tokens: 100, cached_input_tokens: 0, output_tokens: 50, cost_usd: 2.8, last_used: "2027-01-01T00:00:00Z" },
          ],
        },
      };
    },
  });
  await nav(page, "Agents & models").click();
  const board = page.getByRole("region", { name: "Usage leaderboard" });
  const rows = board.locator(".leaderboard-row");
  const barWidth = async idx => parseFloat(await rows.nth(idx).locator(".leaderboard-bar span").evaluate(el => el.style.width));
  await expect(board).toContainText("Share of total tokens");
  await expect(rows.nth(0)).toContainText("gemini-4-helium");
  await expect(rows.nth(0)).toContainText("2 gateways");
  await expect(rows.nth(0).locator(".leaderboard-stat")).toHaveCount(1);
  await expect(rows.nth(0)).toContainText("7,000");
  await expect(rows.nth(0)).toContainText("98%");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("events");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("cost");
  expect(await barWidth(0)).toBeCloseTo(100 * 7000 / 7150, 2);

  await board.getByRole("group", { name: "Rank metric" }).getByRole("button", { name: "Events" }).click();
  await expect(board).toContainText("Share of events");
  await expect(rows.nth(0).locator(".leaderboard-stat")).toHaveCount(1);
  await expect(rows.nth(0)).toContainText("mystery");
  await expect(rows.nth(0)).toContainText("73%");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("tokens");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("cost");
  expect(await barWidth(0)).toBeCloseTo(100 * 80 / 110, 2);

  await board.getByRole("group", { name: "Rank metric" }).getByRole("button", { name: "Cost" }).click();
  await expect(board).toContainText("Share of estimated cost");
  await expect(rows.nth(0).locator(".leaderboard-stat")).toHaveCount(1);
  await expect(rows.nth(0)).toContainText("mystery");
  await expect(rows.nth(0)).toContainText("$2.80");
  await expect(rows.nth(0)).toContainText("70%");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("tokens");
  await expect(rows.nth(0).locator(".leaderboard-stat")).not.toContainText("events");
  expect(await barWidth(0)).toBeCloseTo(70, 2);

  const grouping = board.getByRole("group", { name: "Leaderboard grouping" });
  await grouping.getByRole("button", { name: "Provider" }).click();
  await expect(rows.nth(0)).toContainText("unknown");
  await grouping.getByRole("button", { name: "Agent" }).click();
  await expect(rows.nth(0)).toContainText("antigravity");
  await grouping.getByRole("button", { name: "Gateway" }).click();
  await expect(rows.nth(0)).toContainText("antigravity-t3");
});

test("switching period keeps cards mounted and preserves Agents & models controls", async ({ page }) => {
  let releaseDelayed;
  const delayed = new Promise(resolve => { releaseDelayed = resolve; });
  await mountConsole(page, {
    override: async ({ key, url, result }) => {
      const days = Number(url.searchParams.get("days"));
      if (key === "overview" && days === 7) {
        await delayed;
        return { json: { ...result.overview, days: 7, bucket_hours: 24, period_totals: { ...result.overview.period_totals, events: 2400 } } };
      }
      if (key === "agents-models" && days === 30) {
        await new Promise(resolve => setTimeout(resolve, 180));
        return { json: { ...result["agents-models"], days: 30 } };
      }
    },
  });

  await expect(page.locator(".metrics > .card")).toHaveCount(4);
  await page.getByRole("group", { name: "Reporting period" }).getByRole("button", { name: "7d" }).click();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  await expect(page.locator(".metrics > .card")).toHaveCount(4);
  await expect(page.locator(".metrics button strong").first()).toHaveText("1,727");
  const refresh = page.locator(".period-refresh");
  await expect(refresh).toHaveAttribute("aria-busy", "true");
  await expect(refresh).toHaveAccessibleName("Refresh");
  await expect(refresh).toHaveText("Refresh");
  const position = await refresh.boundingBox();
  releaseDelayed();
  await expect(refresh).toHaveAttribute("aria-busy", "false");
  expect(await refresh.boundingBox()).toEqual(position);
  await expect(page.locator(".metrics button strong").first()).toHaveText("2,400");

  await nav(page, "Agents & models").click();
  const board = page.getByRole("region", { name: "Usage leaderboard" });
  await board.getByRole("group", { name: "Leaderboard grouping" }).getByRole("button", { name: "Provider" }).click();
  await board.getByRole("group", { name: "Rank metric" }).getByRole("button", { name: "Events" }).click();
  await page.getByRole("group", { name: "Reporting period" }).getByRole("button", { name: "30d" }).click();
  await expect(page.locator(".loading-state")).toHaveCount(0);
  await expect(board).toBeVisible();
  await expect(board).toContainText("Share of events · last 30 days");
  await expect(board.getByRole("group", { name: "Leaderboard grouping" }).getByRole("button", { name: "Provider" })).toHaveAttribute("aria-pressed", "true");
});

test("feed separates agent, channel, model selection and inferred file attribution", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 870 });
  const requests = await mountConsole(page, {
    override: ({ key, url, result }) => {
      if (key !== "events") return;
      const events = result.events.events;
      Object.assign(events[0], { source: "t3code", action: "run_completed", agent: "codex", gateway: "codex-t3",
        provider: "codex_instance_id", model: null, selected_model: "sample-selected",
        details_json: JSON.stringify({ title: "Update the feed" }) });
      Object.assign(events[2], { gateway: "9router", provider: "nous" });
      Object.assign(events[4], { agent: "antigravity" });
      return { json: { events: url.searchParams.get("category") === "agent_model" ? events.slice(0, 3) : events } };
    },
  });
  await page.getByRole("link", { name: "Open live feed" }).click();
  const rows = page.locator(".event-row");
  await expect(rows.first()).toContainText("Update the feed");
  await expect(rows.first()).toContainText("Agent Codex");
  await expect(rows.first()).toContainText("Gateway T3 Code");
  await expect(rows.first()).toContainText("Selected model sample-selected");
  await expect(rows.first()).not.toContainText("codex_instance_id");
  await expect(rows.nth(2)).toContainText("Agent Not recorded");
  await expect(rows.nth(2)).toContainText("Provider nous");
  await expect(rows.last()).toContainText("Possible agent Antigravity");
  await rows.first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("codex-t3");
  await expect(dialog).toContainText("T3 instance");
  await expect(dialog.locator("pre")).toBeHidden();
  await dialog.getByText("Raw event data").click();
  await expect(dialog.locator("pre")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByLabel("Source", {exact:true})).toBeHidden();
  await button(page, "Filters").click();
  await expect(page.getByLabel("Source", {exact:true})).toBeVisible();
  await button(page, "Agents & models only").click();
  await expect(rows).toHaveCount(3);
  expect(requests.filter(r => r.key === "events").at(-1).url.searchParams.get("category")).toBe("agent_model");
  await page.evaluate(() => {
    const sample = { ts_ms: Date.now() + 1, ts: new Date().toISOString(), severity: "info", summary: "sample" };
    for (const event of [
      { id: 100, category: "file", source: "fs-watcher", action: "modify" },
      { id: 101, category: "agent", source: "t3code", action: "run_running", agent: "antigravity",
        gateway: "antigravity-t3", details: { title: "Live run", selected_model: "second-model" } },
    ]) window.testStream.onmessage({ data: JSON.stringify({ ...sample, ...event }) });
  });
  await expect(rows).toHaveCount(4);
  await expect(rows.first()).toContainText("Live run");
  await expect(rows.first()).toContainText("Selected model second-model");
  await page.evaluate(() => {
    for (let id = 102; id < 230; id++) window.testStream.onmessage({ data: JSON.stringify({
      id, ts_ms: Date.now(), ts: new Date().toISOString(), source: "fs-watcher",
      category: "file", severity: "info", action: "modify", summary: "unrelated change",
    }) });
  });
  await expect(rows.first()).toContainText("Live run");
});

test("overview Gateway activity ranks top 6 of all gateways, switches metrics and preserves top donut", async ({ page }) => {
  const gateways = [
    { gateway: "antigravity-t3", runs: 15, errors: 0, input_tokens: 50000, cached_input_tokens: 40000, output_tokens: 10000, cost_usd: 0.0024 },
    { gateway: "codex-t3", runs: 10, errors: 0, input_tokens: 20000, cached_input_tokens: 15000, output_tokens: 5000, cost_usd: 0.00004 },
    { gateway: "codex-cli", runs: 25, errors: 0, input_tokens: 10000, cached_input_tokens: 8000, output_tokens: 2000, cost_usd: 1.5 },
    { gateway: "codex-gateway", runs: 25, errors: 0, input_tokens: 8000, cached_input_tokens: 6000, output_tokens: 1000, cost_usd: 0.9 },
    { gateway: "agy-gateway", runs: 8, errors: 0, input_tokens: 6000, cached_input_tokens: 3000, output_tokens: 1000, cost_usd: 0.4 },
    { gateway: "hermes-cron", runs: 5, errors: 0, input_tokens: 4000, cached_input_tokens: 3000, output_tokens: 1000, cost_usd: 0.2 },
    { gateway: "custom-edge-gw", runs: 40, errors: 0, input_tokens: 3000, cached_input_tokens: 1000, output_tokens: 1000, cost_usd: 0.05 },
    { gateway: "second-tail-gw", runs: 2, errors: 0, input_tokens: 1500, cached_input_tokens: 500, output_tokens: 0, cost_usd: 0.01 },
  ];
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key === "overview") return { json: { ...result.overview, by_gateway: gateways } };
    },
  });

  // Top donut stays intact; no duplicate lower Model activity region or totals footer.
  await expect(page.getByRole("region", { name: "Model activity" })).toHaveCount(1);
  await expect(page.locator(".reports .model-activity")).toHaveCount(0);
  const card = page.getByRole("region", { name: "Gateway activity" });
  await expect(card).toBeVisible();
  await expect(card.locator(".resource-note")).toHaveCount(0);
  await expect(card).toContainText("Top 6 of 8 · share of tokens");

  const tabs = card.getByRole("group", { name: "Gateway metric" });
  await expect(tabs.getByRole("button", { name: "Tokens" })).toHaveAttribute("aria-pressed", "true");

  const rows = card.locator(".gateway-row");
  await expect(rows).toHaveCount(6);
  // Sum across ALL 8 gateways = 100k+40k+20k+15k+10k+8k+5k+2k = 200,000.
  await expect(rows.nth(0).locator(".gateway-row-name")).toHaveText("Antigravity T3");
  await expect(rows.nth(1).locator(".gateway-row-name")).toHaveText("Codex T3");
  await expect(rows.nth(2).locator(".gateway-row-name")).toHaveText("Codex CLI");
  await expect(rows.nth(3).locator(".gateway-row-name")).toHaveText("Codex Discord");
  await expect(rows.nth(4).locator(".gateway-row-name")).toHaveText("Antigravity Discord");
  await expect(rows.nth(5).locator(".gateway-row-name")).toHaveText("Hermes Cron");

  // Only selected compact value shown visually at right; exact value + share accessible.
  await expect(rows.nth(0).locator(".gateway-row-val")).toHaveCount(1);
  await expect(rows.nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("100K");
  await expect(rows.nth(0).locator(".gateway-row-val .sr-only")).toHaveText("100,000 tokens · 50% share");
  const widthOf = async idx => parseFloat(await rows.nth(idx).locator(".gateway-track span").evaluate(el => el.style.width));
  expect(await widthOf(0)).toBeCloseTo(50, 2); // 100,000 / 200,000, NOT 100% relative to first!
  expect(await widthOf(1)).toBeCloseTo(20, 2); // 40,000 / 200,000

  // Switch to Events: total across all 8 = 130; raw unknown gateway rises to #1; ties stay stable.
  await tabs.getByRole("button", { name: "Events" }).click();
  await expect(rows.nth(0).locator(".gateway-row-name")).toHaveText("custom-edge-gw");
  await expect(rows.nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("40");
  await expect(rows.nth(0).locator(".gateway-row-val .sr-only")).toContainText("40 events · 31% share");
  expect(await widthOf(0)).toBeCloseTo((100 * 40) / 130, 2);
  await expect(rows.nth(1).locator(".gateway-row-name")).toHaveText("Codex CLI");
  await expect(rows.nth(2).locator(".gateway-row-name")).toHaveText("Codex Discord");

  // Switch to Cost: total across all 8 = 3.06244; small USD costs format cleanly.
  await tabs.getByRole("button", { name: "Cost" }).click();
  await expect(rows.nth(0).locator(".gateway-row-name")).toHaveText("Codex CLI");
  await expect(rows.nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$1.50");
  expect(await widthOf(0)).toBeCloseTo((100 * 1.5) / 3.06244, 2);
  const tailNames = await rows.locator(".gateway-row-name").allInnerTexts();
  expect(tailNames).not.toContain("Codex T3"); // 0.00004 excluded from top 6

  // Put tiny and small costs into top 6 to verify precision formatting.
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key === "overview") return { json: { ...result.overview, by_gateway: gateways.slice(0, 3) } };
    },
  });
  const cardSmall = page.getByRole("region", { name: "Gateway activity" });
  await cardSmall.getByRole("group", { name: "Gateway metric" }).getByRole("button", { name: "Cost" }).click();
  const smallRows = cardSmall.locator(".gateway-row");
  await expect(smallRows.nth(1).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$0.0024");
  await expect(smallRows.nth(1).locator(".gateway-row-val .sr-only")).toContainText("$0.0024");
  await expect(smallRows.nth(2).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("<$0.0001");
  await expect(smallRows.nth(2).locator(".gateway-row-val .sr-only")).toContainText("$0.00004");
});

test("overview Gateway activity distinguishes null unavailable from zero and empty states", async ({ page }) => {
  // All-empty
  await mountConsole(page, { empty: true });
  const card = page.getByRole("region", { name: "Gateway activity" });
  await expect(card).toContainText("No gateway activity in the last 24 hours");
  await expect(card.locator(".gateway-row")).toHaveCount(0);

  // Mixed: positive, zero, and null unavailable
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          by_gateway: [
            { gateway: "codex-t3", runs: 5, errors: 0, input_tokens: null, cached_input_tokens: null, output_tokens: null, cost_usd: null },
            { gateway: "antigravity-t3", runs: 2, errors: 0, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0, cost_usd: 0 },
            { gateway: "9router", runs: 1, errors: 0, input_tokens: 1000, cached_input_tokens: 0, output_tokens: 0, cost_usd: 0.5 },
          ],
        },
      };
    },
  });
  const rows = card.locator(".gateway-row");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0).locator(".gateway-row-name")).toHaveText("9Router");
  await expect(rows.nth(1).locator(".gateway-row-name")).toHaveText("Antigravity T3");
  await expect(rows.nth(1).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("0");
  await expect(rows.nth(2).locator(".gateway-row-name")).toHaveText("Codex T3");
  await expect(rows.nth(2).locator(".gateway-row-val")).toHaveText("Unavailable");
  await expect(rows.nth(2).locator(".gateway-track span")).toHaveCount(0);

  await card.getByRole("group", { name: "Gateway metric" }).getByRole("button", { name: "Cost" }).click();
  await expect(rows.nth(1).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$0.00");
  await expect(rows.nth(2).locator(".gateway-row-val")).toHaveText("Unavailable");

  // All-unavailable for tokens/cost, real counts for events
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          by_gateway: [
            { gateway: "codex-t3", runs: 7, errors: 0, input_tokens: null, cached_input_tokens: null, output_tokens: null, cost_usd: null },
            { gateway: "codex-cli", runs: 3, errors: 0, input_tokens: null, cached_input_tokens: null, output_tokens: null, cost_usd: null },
          ],
        },
      };
    },
  });
  await expect(card).toContainText("Tokens unavailable");
  await expect(rows.nth(0).locator(".gateway-row-val")).toHaveText("Unavailable");
  await card.getByRole("group", { name: "Gateway metric" }).getByRole("button", { name: "Events" }).click();
  await expect(rows.nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("7");
  await expect(rows.nth(1).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("3");

  // All-zero
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          by_gateway: [
            { gateway: "codex-t3", runs: 0, errors: 0, input_tokens: 0, cached_input_tokens: 0, output_tokens: 0, cost_usd: 0 },
          ],
        },
      };
    },
  });
  await expect(card).toContainText("No tokens recorded");
  await expect(rows.nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("0");
});

test("overview Gateway activity keeps selected metric across 15s refresh and period switches", async ({ page }) => {
  await page.clock.install();
  let tick = 0;
  await mountConsole(page, {
    override: ({ key, url, result }) => {
      if (key !== "overview") return;
      const days = Number(url.searchParams.get("days"));
      const scale = days === 7 ? 7 : days === 30 ? 30 : 1;
      const bonus = tick++;
      return {
        json: {
          ...result.overview,
          days,
          by_gateway: [
            { gateway: "codex-t3", runs: 10 * scale, errors: 0, input_tokens: 5000 * scale, cached_input_tokens: 0, output_tokens: 0, cost_usd: (1.25 + bonus) * scale },
            { gateway: "antigravity-t3", runs: 5 * scale, errors: 0, input_tokens: 2000 * scale, cached_input_tokens: 0, output_tokens: 0, cost_usd: 0.5 * scale },
          ],
        },
      };
    },
  });
  const card = page.getByRole("region", { name: "Gateway activity" });
  const costBtn = card.getByRole("group", { name: "Gateway metric" }).getByRole("button", { name: "Cost" });
  await costBtn.click();
  await expect(costBtn).toHaveAttribute("aria-pressed", "true");
  await expect(card.locator(".gateway-row").nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$1.25");

  // Advance 15s for automatic poll; Cost stays active and value updates.
  await page.clock.runFor(15500);
  await expect(costBtn).toHaveAttribute("aria-pressed", "true");
  await expect(card.locator(".gateway-row").nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$2.25");

  // Switch Overview period 7d and 30d; Cost stays active.
  await page.getByRole("group", { name: "Reporting period" }).getByRole("button", { name: "7d" }).click();
  await expect(costBtn).toHaveAttribute("aria-pressed", "true");
  await expect(card.locator(".gateway-row").nth(0).locator(".gateway-row-val [aria-hidden='true']")).toHaveText("$22.75");
});

test("overview Gateway activity handles long unknown names, themes, motion, and 320px layout", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 740 });
  const longId = "averylongcustomgatewayidentifierwithoutanyspaces0123456789abcdef";
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key !== "overview") return;
      return {
        json: {
          ...result.overview,
          by_gateway: [
            { gateway: longId, runs: 22, errors: 0, input_tokens: 18500, cached_input_tokens: 1500, output_tokens: 0, cost_usd: 2.1 },
            { gateway: "codex-cli", runs: 8, errors: 0, input_tokens: 5000, cached_input_tokens: 0, output_tokens: 0, cost_usd: 0.4 },
          ],
        },
      };
    },
  });
  const card = page.getByRole("region", { name: "Gateway activity" });
  const firstRow = card.locator(".gateway-row").nth(0);
  await expect(firstRow.locator(".gateway-row-name")).toHaveText(longId);
  await expect(firstRow.locator(".gateway-row-val [aria-hidden='true']")).toHaveText("20K");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);

  // Dark and light mode accent colors on leading bar.
  await expect(firstRow.locator(".gateway-track span")).toHaveCSS("background-color", "rgb(180, 255, 85)");
  await button(page, "Menu").click();
  await page.getByRole("dialog").getByRole("button", { name: "Switch to light mode" }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(firstRow.locator(".gateway-track span")).toHaveCSS("background-color", "rgb(52, 122, 22)");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);

  // Row stagger and reduced motion.
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.reload();
  await expect(card.locator(".gateway-row")).toHaveCount(2);
  const delays = await card.locator(".gateway-row").evaluateAll(els => els.map(el => getComputedStyle(el).animationDelay));
  expect(delays).toEqual(["0s", "0.035s"]);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const reduced = await card.locator(".gateway-row").evaluateAll(els => els.flatMap(el => el.getAnimations().map(a => a.effect.getComputedTiming().endTime)));
  expect(reduced).toEqual([]);
});

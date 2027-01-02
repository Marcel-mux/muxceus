import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { mountConsole } from "./console.mjs";

test("Ceus launcher is hidden for non-owner users", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key }) => {
      if (key === "auth/me") {
        return { json: { authenticated: true, username: "viewer", is_ceus_owner: false, ceus_enabled: true, require_totp: true, client_ip: "192.0.2.18", device_name: "workstation" } };
      }
    },
  });
  await expect(page.locator("h1")).toHaveText("Overview");
  await expect(page.getByRole("button", { name: /Open Ceus assistant/ })).toHaveCount(0);
});

test("Ceus launcher is hidden when disabled by default", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key }) => {
      if (key === "auth/me") {
        return { json: { authenticated: true, username: "admin", is_ceus_owner: true, ceus_enabled: false, require_totp: true, client_ip: "192.0.2.18", device_name: "workstation" } };
      }
    },
  });
  await expect(page.locator("h1")).toHaveText("Overview");
  await expect(page.getByRole("button", { name: /Open Ceus assistant/ })).toHaveCount(0);
});

test("Ceus floating launcher, drawer keyboard focus, theme contrast, and reduced motion", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await mountConsole(page);
  const fab = page.getByRole("button", { name: /Open Ceus assistant/ });
  await expect(fab).toBeVisible();
  await expect(fab.locator(".ceus-float")).toHaveCSS("animation-name", "none");
  const brand = page.locator(".app-shell > .sidebar .brand");
  for (const part of [".mark-left", ".mark-right", ".mark-core"]) {
    await expect(fab.locator(part)).toHaveAttribute("d", await brand.locator(part).getAttribute("d"));
  }
  const brandColor = () => brand.locator(".mark-left").evaluate(el => getComputedStyle(el).fill);
  await expect(fab.locator(".mark-left")).toHaveCSS("fill", await brandColor());
  await fab.hover();
  await expect(fab.locator(".ceus-bot")).toHaveAttribute("data-mood", "happy");

  await fab.click();
  const dialog = page.getByRole("dialog", { name: "Ceus private assistant" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("combobox")).toHaveCount(0);
  await expect(dialog.getByText("Memory", {exact:true})).toHaveCount(0);
  await expect(dialog.locator(".ceus-prompts button")).toHaveCount(3);
  await dialog.getByLabel("Message Ceus").focus();
  await expect(dialog.locator(".ceus-stage .ceus-bot")).toHaveAttribute("data-mood", "listening");

  const darkAxe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(darkAxe.violations.map(v => [v.id, v.nodes.map(n => n.target)])).toEqual([]);

  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(fab).toBeFocused();

  await page.getByRole("button", { name: "Switch to light mode" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(fab.locator(".mark-left")).toHaveCSS("fill", await brandColor());
  await fab.click();
  const lightAxe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(lightAxe.violations.map(v => [v.id, v.nodes.map(n => n.target)])).toEqual([]);
});

test("Ceus streams replies, resumes history without model or memory controls, handles offline worker, and clears state on logout", async ({ page }) => {
  const messages = [];
  let chatBody;
  let offline = false;

  const requests = await mountConsole(page, {
    override: async ({ key, method, req, result }) => {
      if (key === "ceus/status") {
        return {
          json: {
            ...result["ceus/status"],
            worker: offline
              ? { available: false, state: "offline", reason: "Start muxceus-ceus.service to chat.", busy: false, worker_alive: false }
              : result["ceus/status"].worker,
          },
        };
      }
      if (key === "ceus/history") return { json: { state: result["ceus/status"].state, messages } };
      if (key === "ceus/chat" && method === "POST") {
        chatBody = req.postDataJSON();
        const body = { ...chatBody, model: result["ceus/status"].default_model };
        const um = {
          id: messages.length + 1, conversation_id: "conv-1", role: "user", content: body.message,
          model: body.model, actual_model: null, status: "complete", error_code: null,
          selected_event_id: body.selected_event_id, context_domains: ["errors"], cited_event_ids: [35],
          input_tokens: null, cached_input_tokens: null, output_tokens: null, thinking_tokens: null,
          duration_ms: null, created_ts: new Date().toISOString(), created_ms: Date.now(),
        };
        const am = {
          id: messages.length + 2, conversation_id: "conv-1", role: "assistant",
          content: "Checked #35: gateway request timed out.",
          model: body.model, actual_model: body.model, status: "complete", error_code: null,
          selected_event_id: body.selected_event_id, context_domains: ["errors"], cited_event_ids: [35],
          input_tokens: 120, cached_input_tokens: 30, output_tokens: 25, thinking_tokens: 10,
          duration_ms: 420, created_ts: new Date().toISOString(), created_ms: Date.now(),
        };
        messages.push(um, am);
        result["ceus/status"].state.conversation_id = "conv-1";
        const sse = [
          `event: start\ndata: ${JSON.stringify({ request_id: "r1", model: body.model, conversation_id: "conv-1", user_message: um })}\n\n`,
          `event: delta\ndata: ${JSON.stringify({ text: "Checked #35: " })}\n\n`,
          `event: delta\ndata: ${JSON.stringify({ text: "gateway request timed out." })}\n\n`,
          `event: done\ndata: ${JSON.stringify({ conversation_id: "conv-1", model: body.model, actual_model: body.model, assistant_message: am })}\n\n`,
        ].join("");
        return { status: 200, contentType: "text/event-stream", body: sse };
      }
    },
  });

  await page.getByRole("button", { name: /Open Ceus assistant/ }).click();
  const dialog = page.getByRole("dialog", { name: "Ceus private assistant" });
  await dialog.locator("#ceus-input").fill("What failed in #35?");
  await dialog.getByRole("button", { name: "Send message" }).click();
  await expect(dialog.getByText("Checked #35: gateway request timed out.")).toBeVisible();
  expect(chatBody).toEqual({ message: "What failed in #35?", selected_event_id: null });
  expect(requests.some(r => ["ceus/model","ceus/memory"].includes(r.key))).toBe(false);
  await expect(dialog.getByText(/175 tok|Hydrogen|Helium/)).toHaveCount(0);
  await page.reload();
  await page.getByRole("button", { name: /Open Ceus assistant/ }).click();
  await expect(dialog.getByText("Checked #35: gateway request timed out.")).toBeVisible();
  await dialog.getByRole("button", { name: "New chat" }).click();
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog.getByText("Checked #35: gateway request timed out.")).toBeVisible();

  offline = true;
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /Open Ceus assistant/ }).click();
  await expect(dialog.getByText("Start muxceus-ceus.service to chat.")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Send message" })).toBeDisabled();
  await page.keyboard.press("Escape");

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: /Open Ceus assistant/ })).toHaveCount(0);
  await expect(page.getByText("Checked #35: gateway request timed out.")).toHaveCount(0);
});

test("Ceus uses named alert SSE for grouping, escalation, recovery, sticky controls, reconnect reload, and safe dismissed toggle", async ({ page }) => {
  await page.clock.install();
  let chatCalls = 0;
  let alertFetches = 0;
  let releaseChat;
  const chatGate = new Promise(resolve => { releaseChat = resolve; });
  const now = Date.now();
  const baseAlert = {
    id: 10,
    event_id: 101,
    group_key: "9router:gateway_error:9router",
    severity: "warning",
    status: "active",
    source: "9router",
    category: "gateway",
    action: "gateway_error",
    title: "9router gateway error",
    summary: "Upstream timeout 1",
    occurrences: 1,
    first_ts: new Date(now).toISOString(),
    first_ms: now,
    last_ts: new Date(now).toISOString(),
    last_ms: now,
    dismissed_at: null,
    read_at: null,
  };
  const dismissedAlert = {
    id: 11,
    event_id: 99,
    group_key: "ssh:login_failed:unknown",
    severity: "warning",
    status: "active",
    source: "ssh",
    category: "security",
    action: "login_failed",
    title: "Login failed",
    summary: "Old dismissed alert",
    occurrences: 1,
    first_ts: new Date(now - 60_000).toISOString(),
    first_ms: now - 60_000,
    last_ts: new Date(now - 60_000).toISOString(),
    last_ms: now - 60_000,
    dismissed_at: new Date(now - 30_000).toISOString(),
    read_at: new Date(now - 30_000).toISOString(),
  };

  await mountConsole(page, {
    override: async ({ key, method, url }) => {
      if (key === "ceus/alerts" && method === "GET") {
        alertFetches += 1;
        const inc = url.searchParams.get("include_dismissed") === "true";
        return {
          json: {
            alerts: inc ? [baseAlert, dismissedAlert] : [baseAlert],
            unread_count: 1,
          },
        };
      }
      if (key === "ceus/chat" && method === "POST") {
        chatCalls += 1;
        await chatGate;
        return { status: 200, contentType: "text/event-stream", body: `event: done\ndata: ${JSON.stringify({ conversation_id: "c1" })}\n\n` };
      }
    },
  });

  await expect(page.getByRole("button", { name: /Open Ceus assistant/ })).toBeVisible();
  await page.waitForFunction(() => Boolean(window.ceusStream && window.testStream));
  const fetchesBeforeReconnect = alertFetches;

  // Raw liveEvents stream must NOT create duplicate Ceus popups.
  await page.evaluate(() => {
    window.testStream.onmessage({
      data: JSON.stringify({
        id: 500, ts: new Date().toISOString(), ts_ms: Date.now(), source: "hermes",
        category: "gateway", action: "gateway_error", severity: "critical", gateway: "hermes",
        summary: "Raw stream event should not toast",
      }),
    });
  });
  await expect(page.locator(".ceus-toast")).toHaveCount(0);

  // Reconnect ("ready") reloads the alert inbox from the server.
  await page.evaluate(() => {
    window.ceusStream.dispatchEvent(new MessageEvent("ready", { data: JSON.stringify({ ok: true, unread_count: 1 }) }));
  });
  await expect.poll(() => alertFetches).toBeGreaterThan(fetchesBeforeReconnect);

  // Warning alert -> duplicate grouping (2×).
  await page.evaluate((a) => {
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({ type: "alert", popup: true, unread_count: 1, alert: a }),
    }));
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({
        type: "alert", popup: true, unread_count: 1,
        alert: { ...a, event_id: 102, occurrences: 2, summary: "Upstream timeout 2", last_ms: a.last_ms + 1000 },
      }),
    }));
  }, baseAlert);

  const warnToast = page.locator('.ceus-toast[data-severity="warning"]');
  await expect(warnToast).toBeVisible();
  await expect(warnToast).toContainText("2×");

  // Hover pauses warning auto-hide; leaving lets it auto-hide.
  await warnToast.hover();
  await page.clock.runFor(9000);
  await expect(warnToast).toBeVisible();
  await page.mouse.move(0, 0);
  await page.clock.runFor(8500);
  await expect(warnToast).toHaveCount(0);

  // Escalation to critical becomes sticky past 8.5s.
  await page.evaluate((a) => {
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({
        type: "alert", popup: true, unread_count: 1,
        alert: { ...a, event_id: 103, severity: "critical", occurrences: 3, summary: "9router failed", last_ms: a.last_ms + 2000 },
      }),
    }));
  }, baseAlert);
  const critToast = page.locator('.ceus-toast[data-severity="critical"]');
  await expect(critToast).toBeVisible();
  await expect(page.locator(".ceus-fab .ceus-bot")).toHaveAttribute("data-mood", "concerned");
  await page.clock.runFor(9000);
  await expect(critToast).toBeVisible();

  // Recovery replaces the grouped toast and auto-hides after 8s.
  await page.evaluate((a) => {
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({
        type: "alert", popup: true, unread_count: 1,
        alert: {
          ...a, event_id: 104, severity: "recovery", status: "recovered",
          title: "9router recovered", summary: "9router active", last_ms: a.last_ms + 3000,
        },
      }),
    }));
  }, baseAlert);
  const recToast = page.locator('.ceus-toast[data-severity="recovery"]');
  await expect(recToast).toBeVisible();
  await expect(page.locator(".ceus-fab .ceus-bot")).toHaveAttribute("data-mood", "happy");
  await expect(critToast).toHaveCount(0);
  await page.clock.runFor(8500);
  await expect(recToast).toHaveCount(0);

  // Re-emit critical toast, click Investigate (does NOT auto-send).
  await page.evaluate((a) => {
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({
        type: "alert", popup: true, unread_count: 1,
        alert: { ...a, event_id: 105, severity: "critical", occurrences: 1, title: "9router down", summary: "9router failed", last_ms: a.last_ms + 4000 },
      }),
    }));
  }, baseAlert);
  await page.locator('.ceus-toast[data-severity="critical"]').getByRole("button", { name: "Investigate" }).click();
  const dialog = page.getByRole("dialog", { name: "Ceus private assistant" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("Attached: Event #105")).toBeVisible();
  await expect(dialog.locator("#ceus-input")).toHaveValue(/Investigate event #105/);
  expect(chatCalls).toBe(0);

  // Start an in-flight chat stream, switch to Alerts, toggle "Show dismissed", and verify chat is NOT aborted.
  let aborted = false;
  page.on("requestfailed", req => {
    if (req.url().endsWith("/api/ceus/chat")) aborted = true;
  });
  await dialog.getByRole("button", { name: "Send message" }).click();
  await expect(dialog.getByRole("button", { name: "Stop response" })).toBeVisible();
  await expect(dialog.locator(".ceus-header .ceus-bot")).toHaveAttribute("data-mood", "thinking");
  await dialog.getByRole("button", { name: /^Alerts/ }).click();
  await expect(dialog.getByText("Old dismissed alert")).toHaveCount(0);
  await dialog.getByLabel("Show dismissed").check();
  await expect(dialog.getByText("Old dismissed alert")).toBeVisible();
  // Dismissed SSE update while unchecked hides it from the filtered list.
  await dialog.getByLabel("Show dismissed").uncheck();
  await expect(dialog.getByText("Old dismissed alert")).toHaveCount(0);
  await page.evaluate((d) => {
    window.ceusStream.dispatchEvent(new MessageEvent("alert", {
      data: JSON.stringify({ type: "alert", popup: false, unread_count: 1, alert: d }),
    }));
  }, dismissedAlert);
  await expect(dialog.getByText("Old dismissed alert")).toHaveCount(0);
  await dialog.getByRole("button", { name: "Back to chat" }).click();
  await expect(dialog.getByRole("button", { name: "Stop response" })).toBeVisible();
  expect(aborted).toBe(false);
  releaseChat();
  await expect(dialog.getByRole("button", { name: "Send message" })).toBeVisible();
});

test("Ceus follows the pointer and animates only when motion is allowed", async ({ page }) => {
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await mountConsole(page);
  const bot = page.locator(".ceus-fab .ceus-bot");
  await expect(bot.locator(".ceus-float")).toHaveCSS("animation-name", "ceus-hover");
  await page.mouse.move(50, 50);
  await expect.poll(() => bot.evaluate(node => parseFloat(node.style.getPropertyValue("--look-x")))).toBeLessThan(0);
  await page.locator(".ceus-fab").click();
  await expect(page.locator(".ceus-stage .mark-left")).toHaveCSS("animation-name", "ceus-unlock");
  await expect(page.locator(".ceus-stage .mark-core")).toHaveCSS("animation-name", "ceus-lift");
  await expect(page.locator(".ceus-header .ceus-face")).toHaveCSS("animation-name", "ceus-wake");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect(page.locator(".ceus-stage .mark-core")).toHaveCSS("animation-name", "none");
  await expect(page.locator(".ceus-header .ceus-face")).toHaveCSS("animation-name", "none");
});

test("Ceus displays formatted logs as text and keeps the composer usable on a narrow phone", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 568 });
  await mountConsole(page, {
    override: ({ key }) => {
      if (key === "ceus/history") return { json: { messages: [{
        id: 1, role: "assistant", content: [
          "### Service health", "**One warning**", "- Check `gateway`", "- See #15", "```log",
          "<img src=x> " + "x".repeat(200), "```",
        ].join("\n"),
      }] }};
    },
  });
  await page.locator(".ceus-fab").click();
  const log = page.getByRole("log", { name: "Ceus conversation" });
  await expect(log.locator("strong")).toHaveText("One warning");
  await expect(log.getByRole("listitem")).toHaveCount(2);
  await expect(log.locator("li code")).toHaveText("gateway");
  await expect(log.locator("pre")).toContainText("<img src=x>");
  await expect(log.locator("img")).toHaveCount(0);
  expect(await log.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await expect(page.getByLabel("Message Ceus")).toBeInViewport();
});

test("Ceus mobile viewport keeps launcher non-blocking and accessible", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mountConsole(page);
  const fab = page.getByRole("button", { name: /Open Ceus assistant/ });
  await expect(fab).toBeVisible();
  const box = await fab.boundingBox();
  expect(box.width).toBeGreaterThanOrEqual(44);
  expect(box.height).toBeGreaterThanOrEqual(44);
  const bottomPad = await page.locator(".content").evaluate(el => parseFloat(getComputedStyle(el).paddingBottom));
  expect(bottomPad).toBeGreaterThanOrEqual(80);
  await fab.click();
  const dialog = page.getByRole("dialog", { name: "Ceus private assistant" });
  await expect(dialog).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test("Ceus gateway and turn events render with Ceus labels in Overview and Live feed", async ({ page }) => {
  await mountConsole(page, {
    override: ({ key, result }) => {
      if (key === "overview") {
        return {
          json: {
            ...result.overview,
            by_gateway: [
              { gateway: "ceus", runs: 3, errors: 0, input_tokens: 400, cached_input_tokens: 100, output_tokens: 50, cost_usd: 0 },
              ...result.overview.by_gateway,
            ],
          },
        };
      }
      if (key === "events") {
        return {
          json: {
            events: [
              {
                id: 99, ts: new Date().toISOString(), ts_ms: Date.now(), source: "ceus",
                category: "agent", action: "ceus_turn", severity: "info", actor: "ceus:owner",
                agent: "antigravity", provider: "google", model: "gemini-helium-xhigh",
                gateway: "ceus", project: "muxceus", confidence: "exact", status: "completed",
                input_tokens: 400, cached_input_tokens: 100, output_tokens: 50,
                summary: "Ceus turn completed (Helium Extra)", details_json: "{}",
              },
              ...result.events.events,
            ],
          },
        };
      }
    },
  });
  await expect(page.locator(".gateway-activity")).toContainText("Ceus");
  await page.getByRole("link", { name: "Open live feed" }).click();
  await expect(page.locator(".event-row").first()).toContainText("Ceus turn");
  await expect(page.locator(".event-row").first()).toContainText("Gateway Ceus");
});

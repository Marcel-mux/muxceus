import { expect, test } from "@playwright/test";
import { mountConsole } from "./console.mjs";

const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const visit = (page, name) => page.getByRole("link", { name, exact: true }).click();
const writes = requests => requests.filter(r => r.method !== "GET").map(r => [r.method, r.key]);

test("file filters apply together and clear back to the full history", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Files & rollback");
  await page.getByLabel("File path").fill("LiveFeed");
  await button(page, "Search").click();
  await page.getByLabel("Project", { exact: true }).selectOption("example-app");
  await page.getByLabel("Operation", { exact: true }).selectOption("modify");
  await page.getByLabel("Confidence", { exact: true }).selectOption("exact");
  const query = () => Object.fromEntries(requests.filter(r => r.key === "files").at(-1).url.searchParams);
  await expect.poll(query).toMatchObject({ q: "LiveFeed", project: "example-app", op: "modify", confidence: "exact" });
  await button(page, "Clear filters").click();
  await expect.poll(() => Object.keys(query())).toEqual(["limit"]);
  await expect(page.getByLabel("File path")).toHaveValue("");
  expect(writes(requests)).toEqual([]);
});

test("file history shows the diff and requires an available rollback preview", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Files & rollback");
  const dialog = page.getByRole("dialog");
  const rollback = page.getByRole("button", { name: /^Roll back / });
  await page.getByRole("button", { name: /^View diff for / }).first().click();
  await expect(dialog.getByRole("region")).toContainText("+new");
  await page.keyboard.press("Escape");

  await rollback.nth(1).click();
  await expect(dialog).toHaveAccessibleName("Rollback unavailable");
  await expect(dialog).toContainText("No saved version.");
  await expect(button(dialog, "Restore snapshot")).toHaveCount(0);
  await button(dialog, "Done").click();

  await rollback.first().click();
  await expect(dialog.getByRole("region")).toContainText("+old");
  expect(writes(requests)).toEqual([]);
  await button(dialog, "Restore snapshot").click();
  await expect(dialog).toHaveAccessibleName("Rollback complete");
  expect(writes(requests)).toEqual([["POST", "files/1/rollback"]]);
});

test("gateway restart can be cancelled, then submitted once", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Services");
  const dialog = page.getByRole("dialog");
  const restart = button(page, "Restart worker-c.service");
  await restart.click();
  await expect(dialog).toHaveAccessibleName("Restart worker-c.service?");
  await button(dialog, "Cancel").click();
  await expect(dialog).toHaveCount(0);
  await expect(restart).toBeFocused();
  expect(writes(requests)).toEqual([]);
  await restart.click();
  await button(dialog, "Restart service").click();
  await expect(dialog.getByRole("status")).toContainText("Action completed");
  await button(dialog, "Done").click();
  expect(writes(requests)).toEqual([["POST", "controls/units/worker-c.service/restart"]]);
});

test("SSH and process confirmations identify the target and send the expected action", async ({ page }) => {
  const payloads = [];
  const requests = await mountConsole(page, {
    override({ method, req }) {
      if (method !== "GET") payloads.push(req.postDataJSON());
    },
  });
  const dialog = page.getByRole("dialog");
  async function confirm(target, action) {
    await expect(dialog).toContainText(target);
    await button(dialog, action).click();
    await expect(dialog.getByRole("status")).toContainText("Action completed");
    await button(dialog, "Done").click();
  }
  await visit(page, "Devices & SSH");
  await button(page, "Ban IP 192.0.2.22").click();
  await confirm("192.0.2.22", "Ban IP");
  await visit(page, "Control panel");
  await button(page, "IP bans").click();
  await button(page, "Unban 192.0.2.87 from sshd").click();
  await confirm("192.0.2.87", "Unban IP");
  await button(page, "Processes").click();
  await button(page, "Stop worker (PID 451)").click();
  await confirm("PID 451", "Send SIGTERM");
  await button(page, "Audit log").click();
  await expect(page.getByRole("table", { name: "Recent control actions" })).toContainText("Restarted worker");
  expect(writes(requests)).toEqual([
    ["POST", "controls/bans"], ["DELETE", "controls/bans"], ["POST", "controls/processes/451/kill"],
  ]);
  expect(payloads).toEqual([{ ip: "192.0.2.22", jail: "sshd" }, { ip: "192.0.2.87", jail: "sshd" }, { signal: "SIGTERM" }]);
});

test("settings keep drafts through refresh and confirm changes that could block access", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Settings");
  const days = page.getByLabel("Retention in days");
  const dialog = page.getByRole("dialog");
  await days.fill("0");
  await button(page, "Save settings").click();
  await expect(days).toBeFocused();
  expect(writes(requests)).toEqual([]);
  await days.fill("45");
  await button(page, "Send test message").click();
  await expect(page.getByText(/Test message sent/)).toBeVisible();
  await button(page, "Prune data").click();
  await expect(dialog).toContainText("30-day");
  await button(dialog, "Cancel").click();
  await expect(days).toHaveValue("45");
  await button(page, "Prune data").click();
  await button(dialog, "Prune data").click();
  await expect(page.getByText("Removed 1 event.")).toBeVisible();
  await expect(days).toHaveValue("45");
  await button(page, "Save settings").click();
  await expect(page.getByText("Settings saved.")).toBeVisible();
  await expect(days).toHaveValue("45");
  await page.getByLabel("Allowed IP addresses").fill("192.0.2.11");
  await button(page, "Save settings").click();
  await expect(dialog).toContainText("192.0.2.18");
  await page.keyboard.press("Escape");
  await button(page, "Discard changes").click();
  await expect(page.getByLabel("Allowed IP addresses")).toHaveValue("192.0.2.18");
  expect(writes(requests)).toEqual([["POST", "settings/discord-test"], ["POST", "settings/prune"], ["PUT", "settings"]]);
});

test("rotated authenticator setup survives Escape and Back until acknowledged", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Settings");
  const dialog = page.getByRole("dialog");
  const qr = dialog.getByRole("img", { name: "QR code for authenticator setup" });
  await button(page, "Show QR code").click();
  await expect(dialog).toHaveAccessibleName("Confirm password to view QR code");
  await dialog.getByLabel("Current password").fill("test-current");
  await button(dialog, "Show QR code").click();
  await expect(qr).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await button(page, "Rotate TOTP secret").click();
  await button(dialog, "Cancel").click();
  expect(writes(requests)).toEqual([["POST", "auth/totp-qr"]]);
  await button(page, "Rotate TOTP secret").click();
  await button(dialog, "Rotate secret").click();
  await expect(qr).toBeVisible();
  await page.keyboard.press("Escape");
  await page.goBack();
  await expect(qr).toBeVisible();
  await button(dialog, "I’ve set it up. Sign in").click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByLabel("Authenticator code")).toBeVisible();
  expect(writes(requests)).toEqual([["POST", "auth/totp-qr"], ["POST", "auth/rotate-totp"]]);
});

test("a password change requires confirmation and returns to sign-in", async ({ page }) => {
  const requests = await mountConsole(page);
  await visit(page, "Settings");
  await page.getByLabel("Current password").fill("test-current");
  await page.getByLabel("New password").fill("test-new-password");
  await button(page, "Change password").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toContainText("all devices");
  expect(writes(requests)).toEqual([]);
  await button(dialog, "Change password").click();
  await expect(page.getByText(/Password updated/)).toBeVisible();
  await expect(page.getByLabel("Password", { exact: true })).toHaveValue("");
  expect(writes(requests)).toEqual([["POST", "auth/change-password"]]);
});

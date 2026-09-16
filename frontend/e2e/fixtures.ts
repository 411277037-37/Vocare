import { test as base, expect, type BrowserContext, type Page } from "@playwright/test";
import { randomUUID, randomBytes } from "node:crypto";
import { spawnSync } from "node:child_process";
import { mkdirSync } from "node:fs";

export const origin = process.env.VOCARE_E2E_ORIGIN!;
export type Account = { email: string; password: string; role: "senior" | "family"; id: number; token: string; page: Page };
export async function api(path: string, token = "", body?: unknown, method = body === undefined ? "GET" : "POST") {
  const response = await fetch(origin + "/api/v1/" + path, {
    method, headers: { "Content-Type": "application/json", Origin: origin, "X-VoCare-CSRF": "1", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return response;
}
export async function value<T = Record<string, unknown>>(path: string, token = "", body?: unknown, method?: string) {
  const response = await api(path, token, body, method);
  expect(response.ok, `${method ?? "API"} ${path.split("?")[0]} status ${response.status}`).toBe(true);
  if (response.status === 204) throw new Error("Use api() for empty responses");
  return response.json() as Promise<T>;
}
export async function mailLink(email: string, kind: "verify_email" | "reset_password") {
  let link = "";
  await expect.poll(async () => {
    const list = await (await fetch(process.env.VOCARE_E2E_MAILPIT + "/api/v1/messages")).json() as { messages: { ID: string; To: { Address: string }[] }[] };
    for (const message of list.messages ?? []) {
      if (!message.To?.some((to: { Address: string }) => to.Address === email)) continue;
      const detail = await (await fetch(process.env.VOCARE_E2E_MAILPIT + "/api/v1/message/" + message.ID)).json() as { Text: string };
      const found = String(detail.Text).match(new RegExp(`http[^\\s]+${kind}_token=[^\\s]+`));
      if (found) { link = found[0]; return true; }
    }
    return false;
  }, { message: "Mailpit receives the requested single-use link" }).toBe(true);
  return link;
}
export async function login(page: Page, account: Pick<Account, "email" | "password">) {
  await page.goto("/");
  await page.getByLabel("Email", { exact: true }).fill(account.email);
  await page.getByLabel("密碼", { exact: true }).fill(account.password);
  const me = page.waitForResponse(r => r.url().endsWith("/auth/me") && r.status() === 200);
  await page.getByRole("button", { name: "登入", exact: true }).click();
  await me;
  await expect(page.getByText("帳號與登入", { exact: true })).toBeVisible();
}
export async function accountMenu(page: Page) {
  if (!(await page.locator(".account-menu").getAttribute("open"))) {
    if (!(await page.locator(".account-menu").evaluate(el => (el as HTMLDetailsElement).open))) await page.getByText("帳號與登入", { exact: true }).click();
  }
}
export const permissions = ["can_view_health", "can_view_schedule", "can_view_life_status", "can_view_safety_status", "can_receive_alerts", "can_use_messages", "can_view_device", "can_view_location", "can_view_daily_summary"];
export async function bind(senior: Account, family: Account, allowed = true) {
  const invite = await value(`seniors/${senior.id}/family-invitations`, senior.token, {});
  await value("family-invitations/redeem", family.token, { invitation_code: invite.invitation_code });
  if (allowed) await grant(senior, family, true);
}
export async function grant(senior: Account, family: Account, enabled: boolean) {
  await value(`family-links/${senior.id}/${family.id}`, senior.token, Object.fromEntries(permissions.map(p => [p, enabled])), "PATCH");
}
type World = { account: (role?: "senior" | "family", verified?: boolean) => Promise<Account> };
export const test = base.extend<{ world: World }>({
  world: async ({ browser }, provide, info) => {
    const prefix = `e2e-${randomUUID().replaceAll("-", "")}-`;
    const contexts: BrowserContext[] = [];
    let count = 0;
    const blocked: string[] = [];
    await provide({ account: async (role = "senior", verified = true) => {
      const email = `${prefix}${count++}@example.com`;
      const password = randomBytes(24).toString("base64url");
      await value("auth/register", "", { email, password, name: role === "senior" ? "測試長者" : "測試家屬", role });
      const context = await browser.newContext({ baseURL: origin, locale: "zh-TW", timezoneId: "Asia/Taipei", viewport: { width: 1440, height: 1000 }, serviceWorkers: "block" });
      contexts.push(context);
      await context.route("**/*", route => {
        if (new URL(route.request().url()).origin === origin) return route.continue();
        blocked.push("external request");
        return route.abort("blockedbyclient");
      });
      const page = await context.newPage();
      if (verified) {
        const link = await mailLink(email, "verify_email");
        expect((await api("auth/email-verification/confirm", "", { token: new URL(link).searchParams.get("verify_email_token") })).status).toBe(204);
        const session = await value<{ user: { profile_id: number }; access_token: string }>("auth/login", "", { email, password });
        return { email, password, role, id: session.user.profile_id, token: session.access_token, page };
      }
      return { email, password, role, id: 0, token: "", page };
    } });
    if (info.status !== info.expectedStatus) {
      // Preserve failure status/location, but redact values before Playwright
      // can write its automatic error-context file in the private temp tree.
      for (const error of info.errors) {
        const fields = error as unknown as Record<string, unknown>;
        for (const key of Object.keys(fields)) if (key !== "location") delete fields[key];
        error.message = "Assertion failed; credential-bearing details omitted";
      }
      mkdirSync("e2e-artifacts", { recursive: true });
      let index = 0;
      for (const context of contexts) for (const page of context.pages()) {
        // Mask all entered values, account identity and live regions (invitation codes).
        await page.screenshot({ path: `e2e-artifacts/failure-${info.testId.replace(/[^a-z0-9]/gi, "")}-${index++}.png`, mask: [page.locator("input, textarea, .account-menu, [role=status], [role=alert]")] }).catch(() => undefined);
      }
    }
    for (const context of contexts) await context.close();
    const cleanup = spawnSync(process.env.VOCARE_E2E_PYTHON!, ["../scripts/e2e_cleanup.py"], { input: JSON.stringify({ prefix }), stdio: ["pipe", "pipe", "pipe"] });
    expect(cleanup.status, "Own test data cleanup completed").toBe(0);
    const mailbox = await (await fetch(process.env.VOCARE_E2E_MAILPIT + "/api/v1/messages")).json() as { messages: { ID: string; To: { Address: string }[] }[] };
    const ids = mailbox.messages.filter(message => message.To.some(to => to.Address.startsWith(prefix))).map(message => message.ID);
    if (ids.length) {
      const removed = await fetch(process.env.VOCARE_E2E_MAILPIT + "/api/v1/messages", { method: "DELETE", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ IDs: ids }) });
      expect(removed.ok, "Only this test's Mailpit messages removed").toBe(true);
    }
    expect(blocked, "Browser did not attempt external services").toEqual([]);
  },
});
export { expect };

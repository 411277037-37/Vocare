import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind, value, api, permissions as permissionFields } from "./fixtures";

// The nine shared grants plus the separate Apple 健康 grant.
const permissionValues = (enabled: boolean) => Object.fromEntries([...permissionFields, "can_view_device_health"].map(field => [field, enabled]));

async function refreshFamilyData(page: Parameters<typeof login>[0]) {
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
}

test("family access center stays read only across permission states, failures and revocation", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family, false);
  const partial = {
    ...permissionValues(false),
    can_view_health: true,
    can_view_schedule: true,
    can_view_safety_status: true,
    can_use_messages: true,
  };
  await value(`family-links/${senior.id}/${family.id}`, senior.token, partial, "PATCH");

  await login(family.page, family);
  await family.page.getByRole("button", { name: "授權與紀錄", exact: true }).click();
  const center = family.page.locator(".family-access-center");
  await expect(center.getByRole("heading", { name: "授權與紀錄", exact: true })).toBeVisible();
  await expect(center.getByText("已授權 4 / 10 項", { exact: true })).toBeVisible();
  await expect(center.locator(".family-access-status")).toHaveCount(10);
  await expect(center.locator('.family-access-status[aria-label$="已授權"]')).toHaveCount(4);
  await expect(center.locator('.family-access-status[aria-label$="未授權"]')).toHaveCount(6);
  await expect(center.getByRole("switch")).toHaveCount(0);
  await expect(center.getByRole("button", { name: /修改|開啟|授權/ })).toHaveCount(0);
  await expect(center.getByText("家屬端不提供完整稽核紀錄", { exact: false })).toBeVisible();

  await value(`family-links/${senior.id}/${family.id}`, senior.token, permissionValues(true), "PATCH");
  await refreshFamilyData(family.page);
  await expect(center.getByText("已授權 10 / 10 項", { exact: true })).toBeVisible();

  await value(`family-links/${senior.id}/${family.id}`, senior.token, permissionValues(false), "PATCH");
  await refreshFamilyData(family.page);
  await expect(center.getByText("已授權 0 / 10 項", { exact: true })).toBeVisible();
  await expect(center.locator('.family-access-status[aria-label$="未授權"]')).toHaveCount(10);

  await value(`family-links/${senior.id}/${family.id}`, senior.token, partial, "PATCH");
  await refreshFamilyData(family.page);
  await expect(center.getByText("已授權 4 / 10 項", { exact: true })).toBeVisible();

  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]) {
    await family.page.setViewportSize(viewport);
    await expect(center).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  }
  await family.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  const axe = await new AxeBuilder({ page: family.page }).include(".family-access-center").analyze();
  expect(axe.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")).map(item => item.id)).toEqual([]);
  await family.page.evaluate(() => { document.documentElement.style.fontSize = ""; });

  const linkPattern = `**/api/v1/family-links/${senior.id}/${family.id}`;
  await family.page.route(linkPattern, async route => {
    if (route.request().method() === "GET") {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "synthetic failure" } }) });
      return;
    }
    await route.continue();
  });
  await refreshFamilyData(family.page);
  await expect(center.getByText("目前無法取得授權資訊", { exact: true })).toBeVisible();
  await expect(center.locator(".family-access-status")).toHaveCount(0);
  await expect(center.getByText(/已授權 \d+ \/ 10 項/)).toHaveCount(0);

  await family.page.unroute(linkPattern);
  await center.getByRole("button", { name: "重新讀取", exact: true }).click();
  await expect(center.getByText("已授權 4 / 10 項", { exact: true })).toBeVisible();

  const removed = await api(`family-links/${senior.id}/${family.id}`, senior.token, undefined, "DELETE");
  expect(removed.status).toBe(204);
  await refreshFamilyData(family.page);
  await expect(center.getByText("目前無法取得授權資訊", { exact: true })).toBeVisible();
  await expect(center.locator(".family-access-status")).toHaveCount(0);
});

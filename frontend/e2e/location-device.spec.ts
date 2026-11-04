import { randomUUID } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind, value } from "./fixtures";

test("telemetry permissions: location revoke clears coordinates while device remains", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family, false);
  const captured_at = new Date().toISOString();
  await value(`seniors/${senior.id}/locations`, senior.token, {
    latitude: 0, longitude: 0, accuracy_m: 10, source: "manual",
    captured_at, client_event_id: randomUUID(),
  });
  await value(`seniors/${senior.id}/device-status`, senior.token, {
    battery_percent: 50, is_charging: false, network_type: "wifi", app_version: "0.1-test",
    captured_at, client_event_id: randomUUID(),
  });

  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "更多功能", exact: true }).click();
  await senior.page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await senior.page.getByRole("button", { name: "管理家人權限", exact: true }).click();
  const permissionsPanel = senior.page.locator("[data-family-permissions]");
  await permissionsPanel.getByRole("button", { name: /安全與裝置.*展開/ }).click();
  for (const name of ["位置資料", "裝置狀態"]) {
    const toggle = permissionsPanel.getByRole("button", { name: new RegExp(name) });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    const saved = senior.page.waitForResponse(response => response.url().endsWith(`/family-links/${senior.id}/${family.id}`) && response.request().method() === "PATCH" && response.ok());
    await toggle.click();
    await saved;
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
  }

  await login(family.page, family);
  await family.page.getByRole("button", { name: "位置與裝置", exact: true }).click();
  const location = family.page.getByRole("region", { name: "最後位置資訊", exact: true });
  const device = family.page.getByRole("region", { name: "裝置資訊", exact: true });
  const field = (region: typeof location, label: string) => region.locator("dt").filter({ hasText: new RegExp(`^${label}$`) }).locator("+ dd");
  await expect(family.page.getByRole("heading", { name: "位置與裝置", exact: true })).toBeVisible();
  await expect(family.page.getByText("已收到位置回報", { exact: true })).toBeVisible();
  await expect(family.page.getByText("已收到裝置回報", { exact: true })).toBeVisible();
  await expect(field(location, "緯度")).toHaveText("0");
  await expect(field(location, "經度")).toHaveText("0");
  await expect(field(location, "定位精度")).toHaveText("10 公尺");
  const verifyDevice = async () => {
    await expect(field(device, "電量")).toHaveText("50%");
    await expect(field(device, "充電狀態")).toHaveText("未充電");
    await expect(field(device, "網路類型")).toHaveText("Wi-Fi");
    await expect(field(device, "App 版本")).toHaveText("0.1-test");
  };
  await verifyDevice();

  const telemetry = family.page.locator(".family-location-device");
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]) {
    await family.page.setViewportSize(viewport);
    await expect(telemetry).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await expect(family.page.getByRole("heading", { name: "最後位置資訊", exact: true })).toBeVisible();
    await expect(family.page.getByRole("heading", { name: "裝置資訊", exact: true })).toBeVisible();
  }
  await family.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const axeResult = await new AxeBuilder({ page: family.page }).include(".family-location-device").analyze();
  const serious = axeResult.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? ""));
  expect(serious.map(violation => ({ id: violation.id, targets: violation.nodes.map(node => node.target) }))).toEqual([]);
  await family.page.evaluate(() => { document.documentElement.style.fontSize = ""; });

  const locationToggle = permissionsPanel.getByRole("button", { name: /位置資料/ });
  await locationToggle.click();
  await expect(locationToggle).toHaveAttribute("aria-pressed", "false");
  const permissions = await value(`family-links/${senior.id}/${family.id}`, senior.token);
  expect(permissions.can_view_location).toBe(false);
  expect(permissions.can_view_device).toBe(true);
  // Observe the existing five-second authorization poll; no sleep or mocked API.
  await expect(location.getByRole("status")).toContainText("長者尚未授權");
  await expect(location.locator("dd")).toHaveCount(0);
  await verifyDevice();

  await family.page.setViewportSize({ width: 390, height: 844 });
  const overflow = await family.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await expect(family.page.getByRole("heading", { name: "最後位置資訊", exact: true })).toBeVisible();
  await expect(family.page.getByRole("heading", { name: "裝置資訊", exact: true })).toBeVisible();
});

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
  await expect(family.page.getByRole("heading", { name: "位置與裝置", exact: true })).toBeVisible();
  const dashboard = family.page.locator('[aria-label="裝置管理中心"]');
  await expect(dashboard).toBeVisible();
  for (const title of ["環境即時掃描", "機器人目前狀態", "聲音感知", "自主移動"]) {
    await expect(dashboard.getByRole("heading", { name: title, exact: true })).toBeVisible();
  }
  await dashboard.getByText("查看設備詳細資訊", { exact: true }).click();
  await expect(dashboard.getByText("最後位置", { exact: true })).toBeVisible();
  await expect(dashboard.getByText("0, 0", { exact: true })).toBeVisible();
  await expect(dashboard.getByText("Android 手機", { exact: true }).first()).toBeVisible();
  await expect(dashboard.getByText("電量 50%・未充電", { exact: true })).toBeVisible();
  await expect(dashboard.getByText("Wi-Fi", { exact: true }).first()).toBeVisible();
  await expect(dashboard.getByText(/App 版本 0\.1-test/)).toBeVisible();

  const telemetry = family.page.locator(".family-location-device");
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]) {
    await family.page.setViewportSize(viewport);
    await expect(telemetry).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await expect(dashboard.getByRole("heading", { name: "機器人目前狀態", exact: true })).toBeVisible();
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
  await expect(dashboard.getByText("長者尚未授權", { exact: true })).toBeVisible();
  await expect(dashboard.getByText("電量 50%・未充電", { exact: true })).toBeVisible();

  await family.page.setViewportSize({ width: 390, height: 844 });
  const overflow = await family.page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await expect(dashboard.getByRole("heading", { name: "機器人目前狀態", exact: true })).toBeVisible();

  const deviceToggle = permissionsPanel.getByRole("button", { name: /裝置狀態/ });
  await deviceToggle.click();
  await expect(deviceToggle).toHaveAttribute("aria-pressed", "false");
  const revokedPermissions = await value(`family-links/${senior.id}/${family.id}`, senior.token);
  expect(revokedPermissions.can_view_location).toBe(false);
  expect(revokedPermissions.can_view_device).toBe(false);
  await expect(dashboard.getByText("長者尚未授權", { exact: true }).first()).toBeVisible();
  await expect(dashboard.getByText(/電量 50%/)).toHaveCount(0);
  await expect(dashboard.getByText(/App 版本 0\.1-test/)).toHaveCount(0);
});

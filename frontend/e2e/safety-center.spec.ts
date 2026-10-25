import AxeBuilder from "@axe-core/playwright";
import { randomUUID } from "node:crypto";
import { mkdirSync, writeFileSync } from "node:fs";
import { test, expect, login, value } from "./fixtures";

test("safety center keeps real check-in, alert and help flows separate", async ({ world }) => {
  const senior = await world.account();
  await value("check-ins", senior.token, {
    senior_id: senior.id,
    status: "need_help",
    help_type: "discomfort",
    note: "合成安全中心事件",
  });

  await login(senior.page, senior);
  const page = senior.page;
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "安全與求助", exact: true }).click();

  const center = page.locator(".safety-center-page");
  await expect(center.getByRole("heading", { name: "安全與求助", exact: true })).toBeVisible();
  await expect(center.locator(".section-card-grid, .explain-panel")).toHaveCount(0);
  await expect(center.getByText("今天尚未回報平安", { exact: true })).toBeVisible();
  await expect(center.getByText("1 件待處理", { exact: true })).toBeVisible();
  await center.getByText("查看事件說明", { exact: true }).click();
  await expect(center.getByText("合成安全中心事件", { exact: true })).toBeVisible();
  await expect(center.getByText("尚未提供", { exact: true })).toBeVisible();
  await expect(center.getByText("目前沒有硬體感測資料", { exact: true })).toBeVisible();

  await page.route("**/api/v1/check-ins", async route => {
    const url = new URL(route.request().url());
    if (route.request().method() === "POST" && url.pathname === "/api/v1/check-ins") {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "synthetic failure" } }) });
      return;
    }
    await route.continue();
  });
  await center.getByRole("button", { name: "我很平安", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("暫時無法確認平安回報");
  await expect(center.getByText("今天尚未回報平安", { exact: true })).toBeVisible();
  await expect(center.getByText("本人已回報平安", { exact: true })).toHaveCount(0);
  await page.unroute("**/api/v1/check-ins");

  const saved = page.waitForResponse(response => response.url().endsWith("/api/v1/check-ins") && response.request().method() === "POST" && response.status() === 201);
  await center.getByRole("button", { name: "我很平安", exact: true }).click();
  await saved;
  await expect(center.getByText("本人已回報平安", { exact: true })).toBeVisible();
  const checkIns = await value<{ status: string }[]>(`seniors/${senior.id}/check-ins`, senior.token);
  expect(checkIns.some(item => item.status === "safe")).toBe(true);

  await center.getByRole("button", { name: "我需要幫助", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "求助確認" })).toBeVisible();
  await expect(page.getByRole("button", { name: /跌倒或身體不舒服/ })).toBeVisible();
  await page.getByRole("button", { name: "關閉", exact: true }).click();
});

test("a check-in read failure does not become a false empty state or hide other safety data", async ({ world }) => {
  const senior = await world.account();
  const capturedAt = new Date().toISOString();
  await value(`seniors/${senior.id}/device-status`, senior.token, {
    battery_percent: 64,
    is_charging: false,
    network_type: "wifi",
    app_version: "safety-test",
    captured_at: capturedAt,
    client_event_id: randomUUID(),
  });
  await value("check-ins", senior.token, {
    senior_id: senior.id,
    status: "need_help",
    help_type: "family_assistance",
    note: "單一 API 失敗時仍可讀取的安全事件",
  });

  const page = senior.page;
  const checkInReadRoute = /\/api\/v1\/seniors\/\d+\/check-ins(?:\?.*)?$/;
  await page.route(checkInReadRoute, async route => {
    if (route.request().method() === "GET") {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "synthetic check-in read failure" } }) });
      return;
    }
    await route.continue();
  });
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "安全與求助", exact: true }).click();

  const center = page.locator(".safety-center-page");
  await expect(center.getByText("暫時無法取得平安紀錄", { exact: true })).toBeVisible();
  await expect(center.getByText("今天尚未回報平安", { exact: true })).toHaveCount(0);
  await center.getByText("查看事件說明", { exact: true }).click();
  await expect(center.getByText("單一 API 失敗時仍可讀取的安全事件", { exact: true })).toBeVisible();
  await expect(center.getByText("已有裝置回報", { exact: true })).toBeVisible();
  await expect(center.getByText("可開啟求助選項", { exact: true })).toBeVisible();
  await expect(center.getByText("選擇求助類型後才會嘗試提交；是否成功以送出後的明確結果為準。", { exact: true })).toBeVisible();

  await center.getByRole("button", { name: "我需要幫助", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "求助確認" })).toBeVisible();
  await page.getByRole("button", { name: "關閉", exact: true }).click();

  await page.unroute(checkInReadRoute);
  const saved = page.waitForResponse(response => response.url().endsWith("/api/v1/check-ins") && response.request().method() === "POST" && response.status() === 201);
  await center.getByRole("button", { name: "我很平安", exact: true }).click();
  await saved;
  await expect(center.getByText("本人已回報平安", { exact: true })).toBeVisible();
});

test("an alerts read failure does not become a false zero-event state", async ({ world }) => {
  const senior = await world.account();
  const capturedAt = new Date().toISOString();
  await value(`seniors/${senior.id}/device-status`, senior.token, {
    battery_percent: 71,
    is_charging: true,
    network_type: "wifi",
    app_version: "safety-alert-test",
    captured_at: capturedAt,
    client_event_id: randomUUID(),
  });
  await value("check-ins", senior.token, {
    senior_id: senior.id,
    status: "safe",
    note: "alerts API 隔離失敗測試",
  });

  const page = senior.page;
  const alertsReadRoute = /\/api\/v1\/seniors\/\d+\/alerts(?:\?.*)?$/;
  await page.route(alertsReadRoute, async route => {
    if (route.request().method() === "GET") {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "synthetic alerts read failure" } }) });
      return;
    }
    await route.continue();
  });
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "安全與求助", exact: true }).click();

  const center = page.locator(".safety-center-page");
  const events = center.locator(".safety-events-card");
  await expect(events.getByText("暫時無法取得安全事件紀錄", { exact: true })).toBeVisible();
  await expect(events.getByText("目前沒有安全事件紀錄", { exact: true })).toHaveCount(0);
  await expect(events.locator("header b")).toHaveCount(0);
  await expect(center.getByText("本人已回報平安", { exact: true })).toBeVisible();
  await expect(center.getByText("已有裝置回報", { exact: true })).toBeVisible();
});

test("safety center remains readable and accessible across supported viewports", async ({ world }) => {
  const senior = await world.account();
  await login(senior.page, senior);
  const page = senior.page;
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "安全與求助", exact: true }).click();
  const center = page.locator(".safety-center-page");

  for (const viewport of [
    { width: 1536, height: 1024 },
    { width: 1440, height: 900 },
    { width: 390, height: 844 },
  ]) {
    await page.setViewportSize(viewport);
    await expect(center).toBeVisible();
    await expect(center.getByRole("button", { name: "我需要幫助", exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }

  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  await expect(center.getByRole("heading", { name: "安全與求助", exact: true })).toBeVisible();
  await expect(center.getByRole("button", { name: "我需要幫助", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);

  mkdirSync("e2e-artifacts", { recursive: true });
  const result = await new AxeBuilder({ page }).include(".safety-center-page").analyze();
  writeFileSync("e2e-artifacts/axe-safety-center.json", JSON.stringify(result.violations.map(violation => ({ id: violation.id, impact: violation.impact, targets: violation.nodes.map(node => node.target) })), null, 2));
  expect(result.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? "")).map(violation => ({ id: violation.id, targets: violation.nodes.map(node => node.target) }))).toEqual([]);
});

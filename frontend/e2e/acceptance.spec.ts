import { mkdirSync, writeFileSync } from "node:fs";
import { createHmac } from "node:crypto";
import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, accountMenu, api, value, mailLink, bind, grant } from "./fixtures";

test("auth: wrong password, me role, reload refresh and logout", async ({ world }) => {
  const user = await world.account();
  const page = user.page;
  await page.goto("/");
  await page.getByLabel("Email", { exact: true }).fill(user.email);
  await page.getByLabel("密碼", { exact: true }).fill("incorrect-example-password");
  await page.getByRole("button", { name: "登入", exact: true }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await login(page, user);
  await accountMenu(page);
  await expect(page.getByText("正式帳號・長者", { exact: true })).toBeVisible();
  const refresh = page.waitForResponse(r => r.url().endsWith("/auth/refresh") && r.ok());
  await page.reload();
  await refresh;
  await accountMenu(page);
  await page.getByRole("button", { name: "登出帳號", exact: true }).click();
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare" })).toBeVisible();
  await expect(page.getByText("正式帳號・長者", { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare" })).toBeVisible();
});

test("accessibility: login, companion, keyboard dialog and reduced motion", async ({ world }) => {
  const user = await world.account();
  const page = user.page;
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare" })).toBeVisible();
  const scan = async () => {
    const result = await new AxeBuilder({ page }).analyze();
    mkdirSync("e2e-artifacts", { recursive: true });
    writeFileSync("e2e-artifacts/axe.json", JSON.stringify(result.violations.map(v => ({ id: v.id, impact: v.impact, targets: v.nodes.map(n => n.target) })), null, 2));
    expect(result.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => ({ id: v.id, targets: v.nodes.map(n => n.target) }))).toEqual([]);
  };
  await scan();
  await login(page, user);
  await page.emulateMedia({ reducedMotion: "reduce" });
  const phone = page.getByRole("button", { name: "打電話", exact: true });
  await phone.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect.poll(() => dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Shift+Tab");
  await expect.poll(() => dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
  await page.keyboard.press("Tab");
  await expect.poll(() => dialog.evaluate(el => el.contains(document.activeElement))).toBe(true);
  await scan();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(phone).toBeFocused();
  await expect(page.locator(".blink-eyes")).not.toHaveClass(/is-blinking/);
  await scan();
});

test("accessibility: core care screens, forms, emergency dialog and enlarged text", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const audit = async (page: typeof senior.page, screen: string) => {
    const result = await new AxeBuilder({ page }).analyze();
    const findings = result.violations.map(v => ({ id: v.id, impact: v.impact, targets: v.nodes.map(n => n.target) }));
    mkdirSync("e2e-artifacts", { recursive: true });
    writeFileSync(`e2e-artifacts/axe-${screen}.json`, JSON.stringify(findings, null, 2));
    expect.soft(findings.filter(v => ["critical", "serious"].includes(v.impact ?? "")), screen).toEqual([]);
  };
  await login(family.page, family);
  await expect(family.page.getByRole("heading", { name: /照護/ }).first()).toBeVisible();
  await audit(family.page, "family-overview");
  await family.page.getByRole("button", { name: "留言與聯絡", exact: true }).click();
  await expect(family.page.locator(".family-message-composer")).toBeVisible();
  await audit(family.page, "family-contacts");
  await family.page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  await family.page.getByRole("button", { name: "新增用藥", exact: true }).click();
  await family.page.getByRole("button", { name: /自己輸入/ }).click();
  const medicationName = family.page.getByLabel("藥品名稱", { exact: true });
  await medicationName.pressSequentially("Test medicine");
  await expect(medicationName).toHaveValue("Test medicine");
  await expect(medicationName).toBeFocused();
  await audit(family.page, "medication-form");
  await family.page.keyboard.press("Escape");
  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "更多功能", exact: true }).click();
  await audit(senior.page, "senior-overview");
  await senior.page.getByRole("button", { name: "行程與提醒", exact: true }).click();
  await expect(senior.page.getByRole("heading", { name: "今日行程與提醒", exact: true })).toBeVisible();
  await senior.page.locator(".water-custom > summary").click();
  await expect(senior.page.getByLabel("自訂飲水量")).toBeVisible();
  await audit(senior.page, "schedule-care");
  await senior.page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await senior.page.getByRole("button", { name: "管理家人權限", exact: true }).click();
  await expect(senior.page.locator("#settings-family-panel").getByRole("heading", { name: "家人與分享", exact: true })).toBeVisible();
  await audit(senior.page, "settings");
  await senior.page.getByRole("button", { name: "返回陪伴畫面", exact: true }).first().click();
  await senior.page.getByRole("button", { name: /我需要幫助/ }).click();
  await audit(senior.page, "help");
  await senior.page.keyboard.press("Escape");
  await expect(senior.page.getByRole("dialog", { name: "求助確認" })).toBeVisible();
  await senior.page.getByRole("button", { name: /我沒事/ }).click();
  // Browser viewport at 200% desktop zoom equivalent, then double text size.
  await senior.page.setViewportSize({ width: 720, height: 500 });
  await senior.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  for (const name of ["更多功能", "打電話"]) {
    const button = senior.page.getByRole("button", { name, exact: true });
    await expect(button).toBeInViewport();
    const box = await button.boundingBox();
    expect(box!.width).toBeGreaterThanOrEqual(44);
    expect(box!.height).toBeGreaterThanOrEqual(44);
  }
  await senior.page.getByRole("button", { name: "打電話", exact: true }).click();
  const close = senior.page.getByRole("button", { name: "關閉通話視窗" });
  await close.focus();
  await expect(close).toBeInViewport();
  await senior.page.keyboard.press("Escape");
  await expect(senior.page.getByRole("button", { name: "打電話", exact: true })).toBeFocused();
});

test("schedule care: direct real-data layout, future reminder and responsive accessibility", async ({ world }) => {
  const senior = await world.account();
  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "更多功能", exact: true }).click();
  await senior.page.getByRole("button", { name: "行程與提醒", exact: true }).click();

  const page = senior.page;
  const schedule = page.locator(".schedule-care-page");
  await expect(schedule.getByRole("heading", { name: "今日行程與提醒", exact: true })).toBeVisible();
  await expect(schedule.getByRole("heading", { name: "每日生活狀態", exact: true })).toBeVisible();
  await expect(schedule.getByRole("heading", { name: "用藥提醒與家屬協作", exact: true })).toBeVisible();
  await expect(schedule.locator(".section-card-grid, .explain-panel")).toHaveCount(0);

  const tomorrowParts = Object.fromEntries(new Intl.DateTimeFormat("en", {
    timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
  }).formatToParts(new Date(Date.now() + 86_400_000)).map(part => [part.type, part.value]));
  const tomorrow = `${tomorrowParts.year}-${tomorrowParts.month}-${tomorrowParts.day}`;
  await schedule.getByRole("button", { name: "新增行程或提醒", exact: true }).click();
  await schedule.getByLabel("事項", { exact: true }).fill("驗收未來行程");
  await schedule.getByLabel("日期", { exact: true }).fill(tomorrow);
  await schedule.getByLabel("開始時間", { exact: true }).fill("09:30");
  await schedule.getByLabel("地點", { exact: true }).fill("測試地點");
  await schedule.getByLabel("備註", { exact: true }).fill("合成驗收資料");
  await schedule.getByRole("button", { name: "確認建立", exact: true }).click();
  await expect(schedule.getByText("驗收未來行程", { exact: true })).toHaveCount(0);
  await schedule.getByRole("button", { name: "接下來", exact: true }).click();
  await expect(schedule.getByText("驗收未來行程", { exact: true })).toBeVisible();
  await expect(schedule.getByText(/測試地點.*合成驗收資料/)).toBeVisible();

  for (const viewport of [{ width: 1536, height: 1024 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(viewport);
    await expect(schedule).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const cards = await schedule.locator(".schedule-care-card").evaluateAll(elements =>
      elements.map(element => {
        const rect = element.getBoundingClientRect();
        return { width: rect.width, left: rect.left, right: rect.right };
      }),
    );
    expect(cards.every(card => card.width > 0 && card.left >= 0 && card.right <= viewport.width + 1)).toBe(true);
  }

  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await expect(schedule.getByRole("button", { name: "新增行程或提醒", exact: true })).toBeVisible();
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await expect(schedule.getByRole("heading", { name: "接下來的行程", exact: true })).toBeVisible();

  const result = await new AxeBuilder({ page }).include(".schedule-care-page").analyze();
  const serious = result.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? ""));
  mkdirSync("e2e-artifacts", { recursive: true });
  writeFileSync("e2e-artifacts/axe-schedule-responsive.json", JSON.stringify(serious.map(violation => ({ id: violation.id, impact: violation.impact, targets: violation.nodes.map(node => node.target) })), null, 2));
  expect(serious.map(violation => ({ id: violation.id, targets: violation.nodes.map(node => node.target) }))).toEqual([]);
});

test("family overview uses real due medication records and opens the existing health detail", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const now = new Date();
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(now).filter(part => part.type !== "literal").map(part => [part.type, part.value]));
  const currentMinute = Number(parts.hour) * 60 + Number(parts.minute);
  const dueMinute = Math.max(0, currentMinute - 1);
  const dueTime = `${String(Math.floor(dueMinute / 60)).padStart(2, "0")}:${String(dueMinute % 60).padStart(2, "0")}`;
  const today = `${parts.year}-${parts.month}-${parts.day}`;
  await value("medications", senior.token, { senior_id: senior.id, name: "早晨用藥", dosage: "一顆", reminder_times: [dueTime] });
  await value("medications", senior.token, { senior_id: senior.id, name: "第二項用藥", dosage: "一顆", reminder_times: [dueTime] });
  const schedule = await value<Array<{ id: number; status: string }>>(`seniors/${senior.id}/medication-schedule?date=${today}`, senior.token);
  expect(schedule).toHaveLength(2);
  await value(`medication-records/${schedule[0].id}`, senior.token, { status: "taken" }, "PATCH");

  await login(family.page, family);
  const overview = family.page.locator(".family-care-overview");
  const medication = overview.getByRole("button", { name: "查看今日用藥詳情", exact: true });
  await expect(medication).toContainText("1 / 2 已服用");
  await expect(medication.getByRole("progressbar", { name: "今日已到期用藥完成" })).toHaveAttribute("aria-valuenow", "50");
  await medication.click();
  await expect(family.page.getByRole("heading", { name: "健康、生活與用藥趨勢", exact: true })).toBeVisible();
});

test("family care overview stays readable from desktop to 200 percent mobile text", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await login(family.page, family);
  const overview = family.page.locator(".family-care-overview");
  await expect(overview.getByRole("heading", { name: "家屬照護中心", exact: true })).toBeVisible();
  await expect(overview.getByRole("heading", { name: "需要關注", exact: true })).toBeVisible();
  await expect(overview.getByRole("heading", { name: "今日摘要", exact: true })).toBeVisible();
  await expect(overview.getByRole("heading", { name: "今日提醒", exact: true })).toBeVisible();
  await expect(overview.getByRole("heading", { name: "最近動態", exact: true })).toBeVisible();
  await expect(overview.getByText("目前沒有需要關注的安全事件", { exact: true })).toBeVisible();
  await expect(overview.locator(".family-stat")).toHaveCount(4);
  await expect(overview.getByRole("button", { name: "查看平安回報詳情", exact: true })).toBeVisible();
  await expect(overview.getByRole("button", { name: "查看今日用藥詳情", exact: true })).toContainText("今日無已到期用藥");
  await expect(overview.getByRole("progressbar", { name: "今日已到期用藥完成" })).toHaveCount(0);
  await expect(overview.getByRole("button", { name: "查看今日飲水詳情", exact: true })).toBeVisible();
  await expect(overview.getByRole("button", { name: "查看睡眠紀錄詳情", exact: true })).toBeVisible();
  const phone = overview.getByRole("button", { name: "打電話", exact: true });
  await expect(phone).toHaveText("");
  await expect(phone.locator("svg")).toBeVisible();
  await phone.click();
  const calls = family.page.getByRole("dialog", { name: "你想打給誰？" });
  await expect(calls.getByText("模擬通話，不會真的撥出電話", { exact: true })).toBeVisible();
  await calls.getByRole("button", { name: "關閉通話視窗", exact: true }).click();

  for (const viewport of [
    { width: 1440, height: 1000 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]) {
    await family.page.setViewportSize(viewport);
    await expect(overview).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    const summaryColumns = await overview.locator(".family-stat-grid").evaluate(element => getComputedStyle(element).gridTemplateColumns.split(" ").length);
    expect(summaryColumns).toBe(viewport.width === 1440 ? 4 : 2);
    if (viewport.width === 390) {
      const cards = await overview.locator(".family-stat").evaluateAll(elements => elements.map(element => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, width: rect.width };
      }));
      expect(cards[0].width).toBeGreaterThan(cards[2].width * 1.8);
      expect(cards[1].width).toBeGreaterThan(cards[3].width * 1.8);
      expect(Math.abs(cards[2].top - cards[3].top)).toBeLessThanOrEqual(2);
    }
    if (viewport.width === 1440) {
      await expect.poll(() => overview.locator(".family-overview-lower").evaluate(element => {
        const trend = element.querySelector(".fo-trend")!.getBoundingClientRect();
        const today = element.querySelector(".fo-today")!.getBoundingClientRect();
        const messages = element.querySelector(".fo-messages")!.getBoundingClientRect();
        return Math.max(Math.abs(trend.top - today.top), Math.abs(trend.bottom - messages.bottom));
      })).toBeLessThanOrEqual(1);
    }
  }

  await family.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  await expect.poll(() => overview.locator(".family-stat-grid").evaluate(element => getComputedStyle(element).gridTemplateColumns.split(" ").length)).toBe(1);
  const safetySummary = overview.getByRole("button", { name: "查看平安回報詳情", exact: true });
  await expect(safetySummary).toBeVisible();
  await safetySummary.focus();
  await expect(safetySummary).toBeFocused();
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const axeResult = await new AxeBuilder({ page: family.page }).include(".family-care-overview").analyze();
  const serious = axeResult.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? ""));
  mkdirSync("e2e-artifacts", { recursive: true });
  writeFileSync("e2e-artifacts/axe-family-overview-responsive.json", JSON.stringify(serious.map(violation => ({ id: violation.id, impact: violation.impact, targets: violation.nodes.map(node => node.target) })), null, 2));
  expect(serious.map(violation => ({ id: violation.id, targets: violation.nodes.map(node => node.target) }))).toEqual([]);
  await family.page.evaluate(() => { document.documentElement.style.fontSize = ""; });
});

test("permissions and water: binding, grant, 500 ml trend, revoke and user switch", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family, false);
  await login(family.page, family);
  await expect(family.page.getByText("長者尚未授權照護總覽", { exact: true })).toBeVisible();
  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "更多功能", exact: true }).click();
  await senior.page.getByRole("button", { name: "行程與提醒", exact: true }).click();
  const water = senior.page.locator(".schedule-life-card");
  await water.locator(".water-custom > summary").click();
  await water.getByLabel("自訂飲水量").fill("200");
  await water.getByRole("button", { name: "新增飲水紀錄", exact: true }).click();
  await expect(water.getByText("今天已回報 200 ml", { exact: true })).toBeVisible();
  await water.getByLabel("自訂飲水量").fill("300");
  await water.getByRole("button", { name: "新增飲水紀錄", exact: true }).click();
  await expect(water.getByText("今天已回報 500 ml", { exact: true })).toBeVisible();
  for (const invalid of ["0", "-1", "1.5", "abc", "2001"]) {
    await water.getByLabel("自訂飲水量").fill(invalid);
    await water.getByRole("button", { name: "新增飲水紀錄", exact: true }).click();
    await expect(water.getByRole("alert")).toBeVisible();
  }
  for (const amount of [0, -1, 1.5, "300", 2001]) {
    expect((await api("life-statuses", senior.token, { senior_id: senior.id, category: "hydration", amount_ml: amount })).status).toBe(422);
  }
  await senior.page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await senior.page.getByRole("button", { name: "管理家人權限", exact: true }).click();
  const permissions = senior.page.locator("[data-family-permissions]");
  await permissions.getByRole("button", { name: /日常照護.*展開/ }).click();
  for (const name of ["每日生活回報", "照護總覽"]) {
    const toggle = permissions.getByRole("button", { name: new RegExp(name) });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-pressed", "true");
  }
  await expect(family.page.getByRole("button", { name: "查看今日飲水詳情", exact: true })).toContainText("500 ml");
  await family.page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  await expect(family.page.getByRole("heading", { name: "照護趨勢", exact: true })).toBeVisible();
  await expect(family.page.locator(".family-health-life-list article").filter({ hasText: "飲水" })).toContainText("500 ml");
  // Delay delivery of one REAL response. No endpoint or response body is mocked.
  await family.page.evaluate(() => {
    const control = window as unknown as { held: boolean; releaseResponse: () => void; staleVisible: boolean };
    const original = window.fetch.bind(window);
    let armed = true;
    window.fetch = async (...args) => {
      const hold = armed && String(args[0]).includes("/daily-summary?");
      if (hold) armed = false;
      const response = await original(...args);
      if (hold && response.ok) {
        await response.clone().json();
        await new Promise<void>(resolve => { control.releaseResponse = resolve; control.held = true; });
      }
      return response;
    };
    window.dispatchEvent(new Event("focus"));
  });
  await expect.poll(() => family.page.evaluate(() => (window as unknown as { held: boolean }).held)).toBe(true);
  await grant(senior, family, false);
  // Five-second polling plus bounded response/render time; no forced reload.
  await expect(family.page.getByText(/飲水 500 ml/)).toHaveCount(0, { timeout: 7000 });
  await expect(family.page.locator(".family-health-today-medication").getByText("未獲授權查看健康與用藥", { exact: true })).toBeVisible();
  await family.page.evaluate(() => {
    const control = window as unknown as { releaseResponse: () => void; staleVisible: boolean };
    control.staleVisible = false;
    new MutationObserver(() => {
      if (document.body.textContent?.includes("500 ml")) control.staleVisible = true;
    }).observe(document.body, { subtree: true, childList: true, characterData: true });
    control.releaseResponse();
  });
  const nextLink = family.page.waitForResponse(r => r.url().includes("/family-links/") && r.ok());
  await nextLink;
  await expect(family.page.getByText(/500 ml/)).toHaveCount(0);
  expect(await family.page.evaluate(() => (window as unknown as { staleVisible: boolean }).staleVisible)).toBe(false);
  // Close the modal before switching accounts; protected workspace must unmount.
  await senior.page.keyboard.press("Escape");
  await accountMenu(senior.page);
  await Promise.all([
    senior.page.waitForResponse(response => new URL(response.url()).pathname.endsWith("/auth/logout") && response.ok()),
    senior.page.getByRole("button", { name: "登出帳號", exact: true }).click(),
  ]);
  await login(senior.page, family);
  await expect(senior.page.getByText(/500 ml/)).toHaveCount(0);
});

test("alerts: real help, five-minute dedup, acknowledge and resolve persist", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await login(senior.page, senior);
  await login(family.page, family);
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  for (let attempt = 0; attempt < 2; attempt++) {
    await senior.page.getByRole("button", { name: /我需要幫助/ }).click();
    await senior.page.getByRole("button", { name: /跌倒或身體不舒服/ }).click();
    await expect(senior.page.getByText("請確認是否有危險狀況", { exact: true })).toBeVisible();
    await senior.page.getByRole("button", { name: "關閉", exact: true }).click();
  }
  await expect(family.page.getByRole("button", { name: "標記為已查看", exact: true })).toHaveCount(1);
  const rows = await value<{ id: number; status: string }[]>(`seniors/${senior.id}/alerts`, senior.token);
  expect(rows).toHaveLength(1);
  expect(rows[0].status).toBe("open");

  await family.page.getByRole("button", { name: "今日總覽", exact: true }).click();
  const preview = family.page.locator(".family-attention-item");
  await expect(preview).toHaveCount(1);
  await expect(preview.getByText("尚未查看", { exact: true })).toBeVisible();
  await expect(preview.getByRole("button", { name: "查看詳情", exact: true })).toBeVisible();
  await expect(preview.getByRole("button", { name: "標記為已查看", exact: true })).toBeVisible();
  await expect(family.page.getByRole("button", { name: "查看平安回報詳情", exact: true })).toContainText("累積待處理 1 件");
  const compactMetrics = await preview.evaluate(element => {
    const style = getComputedStyle(element);
    const icon = element.querySelector<HTMLElement>(".family-attention-kind > span")!;
    const button = element.querySelector<HTMLElement>(".family-attention-actions button")!;
    return {
      paddingTop: parseFloat(style.paddingTop),
      paddingBottom: parseFloat(style.paddingBottom),
      iconHeight: icon.getBoundingClientRect().height,
      buttonHeight: button.getBoundingClientRect().height,
    };
  });
  expect(compactMetrics.paddingTop + compactMetrics.paddingBottom).toBeLessThanOrEqual(20);
  expect(compactMetrics.iconHeight).toBe(40);
  expect(compactMetrics.buttonHeight).toBeGreaterThanOrEqual(36);
  for (const [viewport, minimumActionHeight] of [
    [{ width: 768, height: 1024 }, 42],
    [{ width: 390, height: 844 }, 44],
  ] as const) {
    await family.page.setViewportSize(viewport);
    await expect(preview).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    expect(await preview.getByRole("button", { name: "查看詳情", exact: true }).evaluate(button => button.getBoundingClientRect().height)).toBeGreaterThanOrEqual(minimumActionHeight);
  }
  await family.page.setViewportSize({ width: 1440, height: 1000 });

  await preview.getByRole("button", { name: "查看詳情", exact: true }).click();
  const overviewDetail = family.page.getByRole("dialog", { name: "事件詳情", exact: true });
  await expect(overviewDetail).toBeVisible();
  await expect(overviewDetail).toContainText("已查看不代表事件已處理");
  await expect(overviewDetail).toContainText("建議先聯絡長者");
  await family.page.keyboard.press("Escape");
  await expect(overviewDetail).toHaveCount(0);
  await expect(family.page.getByRole("heading", { name: "警報與事件", exact: true })).toBeFocused();

  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  await family.page.getByRole("button", { name: "標記為已查看", exact: true }).click();
  await expect(family.page.getByRole("button", { name: "標記已處理", exact: true })).toBeVisible();
  await family.page.getByRole("button", { name: "今日總覽", exact: true }).click();
  await expect(preview.getByText("已查看・待處理", { exact: true })).toBeVisible();
  await expect(family.page.getByRole("button", { name: "查看平安回報詳情", exact: true })).toContainText("累積待處理 1 件");
  await expect(preview.getByRole("button", { name: "標記為已查看", exact: true })).toHaveCount(0);
  await expect(preview.getByRole("button", { name: "查看詳情", exact: true })).toBeVisible();
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  await family.page.reload();
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  await family.page.getByRole("button", { name: "標記已處理", exact: true }).click();
  const resolutionDialog = family.page.getByRole("dialog", { name: "事件詳情", exact: true });
  await expect(resolutionDialog.getByText("確認將此事件標記為已處理？", { exact: true })).toBeVisible();
  await resolutionDialog.getByRole("button", { name: "取消", exact: true }).click();
  expect((await value<{ status: string }[]>(`seniors/${senior.id}/alerts`, senior.token))[0].status).toBe("acknowledged");
  await resolutionDialog.getByRole("button", { name: "標記已處理", exact: true }).click();
  await resolutionDialog.getByRole("button", { name: "確認標記已處理", exact: true }).click();
  await expect(resolutionDialog.locator(".family-alert-status")).toHaveText("已處理");
  await family.page.keyboard.press("Escape");
  await expect(resolutionDialog).toHaveCount(0);
  await expect(family.page.locator(".family-alert-row").getByRole("button", { name: "已處理", exact: true })).toBeDisabled();
  await family.page.reload();
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  await expect(family.page.locator(".family-alert-row").getByRole("button", { name: "已處理", exact: true })).toBeDisabled();
});

test("family alert center filters, paginates, opens details and stays responsive", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const types = ["medication", "check_in", "health", "fall", "device"] as const;
  const severities = ["info", "warning", "critical"] as const;
  const created = [] as { id: number }[];
  for (let index = 0; index < 12; index++) {
    created.push(await value<{ id: number }>("alerts", senior.token, {
      senior_id: senior.id,
      alert_type: types[index % types.length],
      severity: severities[index % severities.length],
      title: `驗收警報 ${index + 1}`,
      message: `這是第 ${index + 1} 筆隔離的完整事件說明，用來驗證列表與詳情。`,
    }));
  }
  for (const alert of created.slice(0, 2)) await value(`alerts/${alert.id}`, family.token, { status: "acknowledged", family_member_id: family.id }, "PATCH");
  for (const alert of created.slice(2, 4)) await value(`alerts/${alert.id}`, family.token, { status: "resolved", family_member_id: family.id }, "PATCH");

  await login(family.page, family);
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  const center = family.page.locator(".family-alert-center");
  await expect(center.getByRole("heading", { name: "警報與事件", exact: true })).toBeVisible();
  await expect(center.locator(".family-alert-stats .pending")).toContainText("10");
  await expect(center.locator(".family-alert-stats .acknowledged")).toContainText("2");
  await expect(center.locator(".family-alert-stats .resolved")).toContainText("2");
  await expect(center.locator(".family-alert-row")).toHaveCount(10);
  await expect(center.getByText("第 1 頁，共 2 頁", { exact: true })).toBeVisible();

  const statusTabs = center.locator(".family-alert-status-tabs");
  await statusTabs.getByRole("button", { name: "已處理", exact: true }).click();
  await expect(center.locator(".family-alert-row")).toHaveCount(2);
  await expect(center.getByText("共 2 筆符合條件", { exact: false })).toBeVisible();
  await expect(center.locator(".family-alert-row.status-resolved")).toHaveCount(2);

  await center.getByRole("button", { name: "重設篩選", exact: true }).click();
  await center.locator(".family-alert-toolbar label").filter({ hasText: "事件類型" }).locator("select").selectOption("fall");
  await expect(center.locator(".family-alert-row")).toHaveCount(2);
  await center.getByRole("button", { name: "重設篩選", exact: true }).click();
  await center.locator(".family-alert-search input").fill("驗收警報 12");
  await expect(center.locator(".family-alert-row")).toHaveCount(1);
  await expect(center.getByText("驗收警報 12", { exact: true })).toBeVisible();
  await center.getByRole("button", { name: "重設篩選", exact: true }).click();

  // A failed legal state transition must keep the true server-backed status and action.
  const openRow = center.locator(".family-alert-row.status-open").first();
  await family.page.route("**/api/v1/alerts/*", route => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "隔離的狀態更新失敗" } }) }));
  await openRow.getByRole("button", { name: "標記為已查看", exact: true }).click();
  await expect(family.page.getByText("隔離的狀態更新失敗", { exact: true })).toBeVisible();
  await expect(openRow.getByText("尚未查看", { exact: true })).toBeVisible();
  await expect(openRow.getByRole("button", { name: "標記為已查看", exact: true })).toBeEnabled();
  await family.page.unroute("**/api/v1/alerts/*");

  await center.getByRole("button", { name: "下一頁", exact: true }).click();
  await expect(center.locator(".family-alert-row")).toHaveCount(2);
  await expect(center.getByText("第 2 頁，共 2 頁", { exact: true })).toBeVisible();

  const detailTrigger = center.getByRole("button", { name: "查看詳情", exact: true }).first();
  await detailTrigger.click();
  const dialog = family.page.getByRole("dialog", { name: "事件詳情", exact: true });
  const assertDetailLayerAndFocus = async () => {
    await expect(dialog).toBeVisible();
    const close = dialog.getByRole("button", { name: "關閉事件詳情", exact: true });
    await expect(close).toBeFocused();
    expect(await close.evaluate(button => {
      const rect = button.getBoundingClientRect();
      const topmost = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      return rect.left >= 0 && rect.top >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight
        && (topmost === button || button.contains(topmost));
    })).toBe(true);
    expect(await family.page.locator(".account-menu > summary").evaluate(accountEntry => {
      const rect = accountEntry.getBoundingClientRect();
      return !document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)?.closest(".account-menu");
    })).toBe(true);
    await family.page.keyboard.press("Shift+Tab");
    expect(await dialog.evaluate(element => element.contains(document.activeElement))).toBe(true);
    await family.page.keyboard.press("Tab");
    await expect(close).toBeFocused();
  };
  await expect(dialog).toContainText("完整事件說明");
  await assertDetailLayerAndFocus();
  await family.page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(detailTrigger).toBeFocused();

  for (const viewport of [{ width: 1440, height: 1000 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    await family.page.setViewportSize(viewport);
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await expect(center).toBeVisible();
    await detailTrigger.click();
    await assertDetailLayerAndFocus();
    await dialog.getByRole("button", { name: "關閉事件詳情", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await expect(detailTrigger).toBeFocused();
  }
  await family.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const mobileAction = center.getByRole("button", { name: "查看詳情", exact: true }).first();
  await expect(mobileAction).toBeVisible();
  expect((await mobileAction.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await mobileAction.click();
  await assertDetailLayerAndFocus();
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await family.page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(mobileAction).toBeFocused();
  const result = await new AxeBuilder({ page: family.page }).include(".family-alert-center").analyze();
  const serious = result.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? ""));
  mkdirSync("e2e-artifacts", { recursive: true });
  writeFileSync("e2e-artifacts/axe-family-alert-center.json", JSON.stringify(serious.map(violation => ({ id: violation.id, impact: violation.impact, targets: violation.nodes.map(node => node.target) })), null, 2));
  expect(serious.map(violation => ({ id: violation.id, targets: violation.nodes.map(node => node.target) }))).toEqual([]);
});

test("family alert center distinguishes API failure from missing permission", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await family.page.route("**/api/v1/seniors/*/alerts", route => route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "isolated failure" } }) }));
  await login(family.page, family);
  await family.page.getByRole("button", { name: "警報與事件", exact: true }).click();
  const center = family.page.locator(".family-alert-center");
  await expect(center.getByText("暫時無法取得警報紀錄", { exact: true })).toBeVisible();
  await expect(center.getByText("目前沒有警報紀錄", { exact: true })).toHaveCount(0);
  await expect(center.locator(".family-alert-stats")).toContainText("無法取得");
  await family.page.unroute("**/api/v1/seniors/*/alerts");
  await grant(senior, family, false);
  await family.page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(center.getByText("未獲授權查看警報", { exact: true })).toBeVisible();
  await expect(center.getByRole("button", { name: /標記為已查看|標記已處理/ })).toHaveCount(0);
});

for (const action of ["taken", "snoozed", "skipped"] as const) {
  test(`medication: due dialog ${action}, family status and notification dedup`, async ({ world }) => {
    const senior = await world.account();
    const family = await world.account("family");
    await bind(senior, family);
    const now = new Date(Date.now() - 60_000);
    const time = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hour12: false }).format(now);
    await value("medications", senior.token, { senior_id: senior.id, name: "驗收用藥", dosage: "一顆（測試）", reminder_times: [time] });
    await login(senior.page, senior);
    const dialog = senior.page.getByRole("dialog", { name: "到期提醒" });
    await expect(dialog).toBeVisible();
    await senior.page.keyboard.press("Escape");
    await expect(dialog).toBeVisible();
    const actionResponse = senior.page.waitForResponse(response =>
      response.request().method() === "PATCH" &&
      new URL(response.url()).pathname.match(/\/api\/v1\/reminder-notifications\/\d+$/) !== null,
    );
    await dialog.getByRole("button", { name: { taken: "已服用", snoozed: "10 分鐘後提醒", skipped: "略過" }[action], exact: true }).click();
    const actionResult = await actionResponse;
    expect(actionResult.status()).toBe(200);
    expect(await actionResult.json()).toMatchObject({ action });
    await expect(dialog).toHaveCount(0);
    await login(family.page, family);
    await family.page.getByRole("button", { name: "健康與用藥", exact: true }).click();
    const medicationRow = family.page.locator(".family-health-medication-list li").filter({ hasText: "驗收用藥" });
    await expect(medicationRow).toHaveCount(1);
    await expect(medicationRow.locator(".family-health-med-status")).toHaveText({ taken: "已服用", snoozed: "稍後提醒", skipped: "本人已略過" }[action]);
    const path = `seniors/${senior.id}/reminder-notifications`;
    const first = await value<{ id: number; action: string; snoozed_until: string | null }[]>(path, senior.token);
    const again = await value<{ id: number; action: string }[]>(path, senior.token);
    expect(first).toHaveLength(1);
    expect(again.map(row => row.id)).toEqual(first.map(row => row.id));
    expect(first[0].action).toBe(action);
    if (action === "snoozed") expect(Date.parse(first[0].snoozed_until!) - Date.now()).toBeGreaterThan(9 * 60_000);
    await senior.page.reload();
    await expect(senior.page.getByRole("button", { name: "打電話", exact: true })).toBeVisible();
    await expect(dialog).toHaveCount(0);
  });
}

for (const action of ["completed", "snoozed"] as const) {
  test(`schedule: due reminder ${action} persists without duplicate notification`, async ({ world }) => {
    const senior = await world.account();
    const family = await world.account("family");
    await bind(senior, family);
    await value("reminders", senior.token, { senior_id: senior.id, reminder_type: "appointment", title: "驗收行程", scheduled_at: new Date(Date.now() - 60_000).toISOString() });
    await login(senior.page, senior);
    const dialog = senior.page.getByRole("dialog", { name: "到期提醒" });
    await expect(dialog).toContainText("驗收行程");
    await dialog.getByRole("button", { name: action === "completed" ? "我知道了" : "10 分鐘後提醒", exact: true }).click();
    await expect(dialog).toHaveCount(0);
    await login(family.page, family);
    const path = `seniors/${senior.id}/reminder-notifications`;
    const records = await value<{ id: number; action: string }[]>(path, family.token);
    expect(records).toHaveLength(1);
    expect(records[0].action).toBe(action);
    expect((await value<{ id: number }[]>(path, family.token)).map(r => r.id)).toEqual(records.map(r => r.id));
    const activity = family.page.locator(".family-log article").filter({ hasText: action === "completed" ? "驗收行程・已完成" : "驗收行程・10 分鐘後提醒" });
    await expect(activity.first()).toBeVisible();
  });
}

test("contacts: backend contact, explicit simulated connect hangup and family history", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await value(`seniors/${senior.id}/contacts`, senior.token, { name: "測試聯絡人", relationship: "女兒", phone: "0900000000" });
  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "打電話", exact: true }).click();
  await expect(senior.page.getByText("模擬通話，不會真的撥出電話", { exact: true })).toBeVisible();
  await senior.page.getByRole("button", { name: "打給女兒測試聯絡人" }).click();
  await senior.page.getByRole("button", { name: "確認撥打", exact: true }).click();
  await senior.page.getByRole("button", { name: "模擬接通", exact: true }).click();
  await senior.page.getByRole("button", { name: "掛斷通話", exact: true }).click();
  await expect(senior.page.getByText("結果已儲存；這是模擬通話，對方沒有真的接聽。", { exact: true })).toBeVisible();
  await expect(senior.page.locator('a[href^="tel:"]')).toHaveCount(0);
  await login(family.page, family);
  await family.page.getByRole("button", { name: "留言與聯絡", exact: true }).click();
  await family.page.getByRole("tab", { name: "通話紀錄", exact: true }).click();
  await expect(family.page.locator(".family-call-record").filter({ hasText: "測試聯絡人" }).filter({ hasText: "已結束" })).toBeVisible();
  const calls = await value<{ status: string }[]>(`seniors/${senior.id}/call-records`, family.token);
  expect(calls).toHaveLength(1);
  expect(calls[0].status).toBe("ended");
});

test("family message center: scoped conversation, retry, contact management and responsive accessibility", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await value("messages", senior.token, { senior_id: senior.id, family_member_id: family.id, sender_role: "senior", content: "長者端真實留言" });
  await value("messages", family.token, { senior_id: senior.id, family_member_id: family.id, sender_role: "family", content: "家屬端真實留言" });
  for (let index = 1; index <= 12; index += 1) {
    await value("messages", index % 2 ? senior.token : family.token, {
      senior_id: senior.id, family_member_id: family.id,
      sender_role: index % 2 ? "senior" : "family", content: `捲動驗收留言 ${index}`,
    });
  }
  const longContactName = "驗收聯絡人名字很長仍需完整顯示";
  await value(`seniors/${senior.id}/contacts`, senior.token, { name: longContactName, relationship: "鄰居與照護協助", phone: "0911222333" });
  for (let index = 1; index <= 7; index += 1) {
    await value(`seniors/${senior.id}/contacts`, senior.token, { name: `驗收聯絡人 ${index}`, relationship: "家人", phone: `09000000${String(index).padStart(2, "0")}` });
  }

  const page = family.page;
  await login(page, family);
  await page.getByRole("button", { name: "留言與聯絡", exact: true }).click();
  const center = page.locator(".family-message-center");
  await expect(center.getByRole("heading", { name: "留言與聯絡", exact: true })).toBeVisible();
  await expect(center.getByText("一對一私人留言", { exact: true })).toBeVisible();
  await center.locator(".family-conversation-privacy summary").click();
  await expect(center.getByText(/只包含您與.*其他家屬有各自獨立的留言串/)).toBeVisible();
  await center.locator(".family-conversation-privacy summary").click();
  await expect(center.locator(".family-message-bubble.is-senior").filter({ hasText: "長者端真實留言" })).toBeVisible();
  await expect(center.locator(".family-message-bubble.is-mine").filter({ hasText: "家屬端真實留言" })).toBeVisible();
  await expect.poll(async () => {
    const rows = await value<{ content: string; read_at: string | null }[]>(`messages?senior_id=${senior.id}&family_member_id=${family.id}`, family.token);
    return rows.find(row => row.content === "長者端真實留言")?.read_at ?? null;
  }).not.toBeNull();

  const history = center.locator(".family-message-history");
  await expect.poll(() => history.evaluate(element => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(48);
  await history.evaluate(element => { element.scrollTop = 0; element.dispatchEvent(new Event("scroll")); });
  await expect(center.getByRole("button", { name: "回到最新訊息", exact: true })).toBeVisible();
  await value("messages", senior.token, { senior_id: senior.id, family_member_id: family.id, sender_role: "senior", content: "輪詢期間收到的新留言" });
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(center.locator(".family-message-bubble").filter({ hasText: "輪詢期間收到的新留言" })).toBeVisible();
  await expect.poll(() => history.evaluate(element => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeGreaterThan(96);
  await expect(center.getByRole("button", { name: "回到最新訊息", exact: true })).toBeVisible();
  await center.getByRole("button", { name: "回到最新訊息", exact: true }).click();
  await expect(center.getByRole("button", { name: "回到最新訊息", exact: true })).toHaveCount(0);
  await expect.poll(() => history.evaluate(element => element.scrollHeight - element.scrollTop - element.clientHeight)).toBeLessThan(48);

  const composer = center.getByLabel("留言內容", { exact: true });
  const compactComposerHeight = await composer.evaluate(element => element.getBoundingClientRect().height);
  expect(compactComposerHeight).toBeLessThanOrEqual(80);
  await composer.fill("第一行\n第二行\n第三行\n第四行\n第五行\n第六行");
  await expect.poll(() => composer.evaluate(element => element.getBoundingClientRect().height)).toBeGreaterThan(compactComposerHeight);
  expect(await composer.evaluate(element => element.getBoundingClientRect().height)).toBeLessThanOrEqual(153);
  await expect(composer).toHaveCSS("overflow-y", "auto");
  let failNextPost = true;
  await page.route("**/api/v1/messages", async route => {
    if (route.request().method() === "POST" && failNextPost) {
      failNextPost = false;
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "synthetic send failure" } }) });
    } else await route.continue();
  });
  await composer.fill("失敗後保留的草稿");
  await center.getByRole("button", { name: "傳送留言", exact: true }).click();
  await expect(center.getByRole("alert").filter({ hasText: "內容已保留" })).toBeVisible();
  await expect(composer).toHaveValue("失敗後保留的草稿");
  await page.unroute("**/api/v1/messages");
  await center.getByRole("button", { name: "傳送留言", exact: true }).click();
  await expect(center.locator(".family-message-bubble.is-mine").filter({ hasText: "失敗後保留的草稿" })).toBeVisible();
  await expect(composer).toHaveValue("");

  await center.getByRole("button", { name: "選擇通話對象", exact: true }).click();
  await expect(page.getByRole("dialog").getByRole("heading", { name: "你想打給誰？", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "關閉通話視窗", exact: true }).click();

  const contactList = center.getByLabel("聯絡人清單", { exact: true });
  await expect(contactList.locator(".family-contact-card")).toHaveCount(8);
  expect(await contactList.evaluate(element => element.scrollHeight > element.clientHeight)).toBe(true);
  const contactCard = center.locator(".family-contact-card").filter({ hasText: longContactName });
  await expect(contactCard.locator(".family-contact-phone")).toContainText("911222333");
  await contactCard.getByRole("button", { name: `與${longContactName}通話`, exact: true }).click();
  await expect(page.getByRole("dialog").getByRole("heading")).toContainText(longContactName);
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await contactCard.getByRole("button", { name: `${longContactName}的更多操作`, exact: true }).click();
  await page.getByRole("menu", { name: `聯絡人操作：${longContactName}` }).getByRole("menuitem", { name: "停用", exact: true }).click();
  await expect(contactCard).toContainText("不會解除家屬帳號連結，也不會刪除留言或通話紀錄");
  await contactCard.getByRole("button", { name: "取消", exact: true }).click();

  for (const viewport of [{ width: 1440, height: 900 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await expect(center).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  await expect(composer).toBeVisible();
  await composer.focus();
  await expect(composer).toBeFocused();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  const axe = await new AxeBuilder({ page }).include(".family-message-center").analyze();
  expect(axe.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")).map(item => ({ id: item.id, targets: item.nodes.map(node => node.target) }))).toEqual([]);
});

test("recovery: Mailpit verify and reset links are single use; old sessions invalid", async ({ world }) => {
  const user = await world.account("senior", false);
  const page = user.page;
  const verification = await mailLink(user.email, "verify_email");
  await page.goto(verification);
  await page.getByRole("button", { name: "確認", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("Email 驗證成功");
  expect((await api("auth/email-verification/confirm", "", { token: new URL(verification).searchParams.get("verify_email_token") })).ok).toBe(false);
  await page.getByRole("button", { name: "返回登入", exact: true }).click();
  await login(page, user);
  const old = await value<{ access_token: string }>("auth/login", "", { email: user.email, password: user.password });
  await accountMenu(page);
  await page.getByRole("button", { name: "登出帳號", exact: true }).click();
  await page.getByRole("button", { name: "忘記密碼", exact: true }).click();
  await page.getByLabel("Email", { exact: true }).fill(user.email);
  await page.getByRole("button", { name: "寄送重設連結", exact: true }).click();
  const reset = await mailLink(user.email, "reset_password");
  await page.goto(reset);
  const password = user.password + "-changed";
  await page.getByLabel("新密碼（10 至 128 字元）").fill(password);
  await page.getByRole("button", { name: "確認", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("密碼已重設");
  expect((await api("auth/me", old.access_token)).status).toBe(401);
  expect((await api("auth/password-reset/confirm", "", { reset_token: new URL(reset).searchParams.get("reset_password_token"), new_password: password })).ok).toBe(false);
  await page.getByRole("button", { name: "返回登入", exact: true }).click();
  await login(page, { ...user, password });
});

test("logout-all: previous API session and browser refresh are rejected", async ({ world }) => {
  const user = await world.account();
  await login(user.page, user);
  await accountMenu(user.page);
  // 「登出所有裝置」 sits inside the account menu's 「帳號與安全」 group.
  await user.page.locator(".account-menu summary", { hasText: "帳號與安全" }).click();
  const revoked = user.page.waitForResponse(r => r.url().endsWith("/auth/logout-all") && r.status() === 204);
  await user.page.getByRole("button", { name: "登出所有裝置", exact: true }).click();
  await expect(user.page.getByRole("heading", { name: "歡迎來到 VoCare" })).toBeVisible();
  await revoked;
  expect((await api("auth/me", user.token)).status).toBe(401);
  await user.page.reload();
  await expect(user.page.getByRole("heading", { name: "歡迎來到 VoCare" })).toBeVisible();
});

test("auth: expired access is refreshed by real backend; local role is untrusted", async ({ world }) => {
  const user = await world.account();
  await user.page.addInitScript(() => {
    localStorage.setItem("vocare-session", JSON.stringify({ role: "family", profileId: 999999 }));
  });
  await login(user.page, user);
  await expect(user.page.getByRole("button", { name: "更多功能", exact: true })).toBeVisible();
  let expired = false;
  await user.page.route("**/api/v1/seniors/**", async route => {
    const headers = route.request().headers();
    if (!expired && headers.authorization) {
      expired = true;
      const [header, encoded] = headers.authorization.slice(7).split(".");
      const claims = JSON.parse(Buffer.from(encoded, "base64url").toString());
      // Test-owned signing key and session, only its time claims change.
      const payload = Buffer.from(JSON.stringify({ ...claims, iat: 1, exp: 2 })).toString("base64url");
      const signature = createHmac("sha256", process.env.JWT_SECRET!).update(`${header}.${payload}`).digest("base64url");
      await route.continue({ headers: { ...headers, authorization: `Bearer ${header}.${payload}.${signature}` } });
    } else await route.continue();
  });
  const rejected = user.page.waitForResponse(r => r.url().includes("/seniors/") && r.status() === 401);
  const refreshed = user.page.waitForResponse(r => r.url().endsWith("/auth/refresh") && r.status() === 200);
  await user.page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await rejected;
  await refreshed;
  await accountMenu(user.page);
  await expect(user.page.getByText("正式帳號・長者", { exact: true })).toBeVisible();
  await expect(user.page.getByRole("heading", { name: "歡迎來到 VoCare" })).toHaveCount(0);
});

test("medication plans: authorized family edits and deactivates without deleting history", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const plan = await value<{ id: number }>("medications", senior.token, {
    senior_id: senior.id, name: "Synthetic plan", dosage: "Test dose", instruction: "Synthetic instructions",
    reminder_times: ["08:00", "23:59"],
  });
  const page = family.page;
  await page.setViewportSize({ width: 390, height: 844 });
  await login(page, family);
  const healthNavigation = page.getByRole("button", { name: "健康與用藥", exact: true });
  await healthNavigation.waitFor({ state: "visible" });
  await expect.poll(() => healthNavigation.evaluate(button => {
    const box = button.getBoundingClientRect();
    return button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  }), { message: "Mobile health navigation is not covered by the account menu" }).toBe(true);
  await page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  const healthCenter = page.locator(".family-health-center");
  await expect(healthCenter.getByRole("heading", { name: "健康、生活與用藥趨勢", exact: true })).toBeVisible();
  await expect(healthCenter.locator(".family-health-summary article")).toHaveCount(4);
  await expect(healthCenter.getByRole("heading", { name: "今日用藥", exact: true })).toBeVisible();
  await expect(healthCenter.getByRole("heading", { name: "今日生活回報", exact: true })).toBeVisible();
  await expect(healthCenter.getByRole("heading", { name: "照護趨勢", exact: true })).toBeVisible();
  await expect(healthCenter.locator(".care-chart-day")).toHaveCount(7);
  const plans = page.getByRole("region", { name: "有效用藥計畫" });
  await expect(plans.locator("article")).toHaveCount(1);
  await expect(plans).toContainText("08:00、23:59");
  for (const viewport of [{ width: 1440, height: 1000 }, { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await expect(healthCenter).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await expect(healthCenter.getByRole("button", { name: "新增用藥", exact: true }).first()).toBeVisible();
  await page.evaluate(() => { document.documentElement.style.fontSize = ""; });
  await page.setViewportSize({ width: 390, height: 844 });
  await plans.getByRole("button", { name: "編輯用藥計畫：Synthetic plan", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "編輯用藥計畫" });
  await dialog.getByLabel("藥品名稱", { exact: true }).fill("Updated synthetic plan");
  await dialog.getByLabel("每次劑量", { exact: true }).fill("Updated test dose");
  await dialog.getByLabel("提醒時間", { exact: false }).fill("09:00, 22:00");
  await dialog.getByRole("button", { name: "儲存變更", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(plans).toContainText("Updated synthetic plan");
  const persisted = await value<Array<{ id: number; name: string; dosage: string; reminder_times: string[] }>>(`seniors/${senior.id}/medications`, family.token);
  expect(persisted.find(item => item.id === plan.id)).toMatchObject({ name: "Updated synthetic plan", dosage: "Updated test dose", reminder_times: ["09:00", "22:00"] });
  await page.reload();
  await page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  await plans.getByRole("button", { name: "停用用藥計畫：Updated synthetic plan", exact: true }).click();
  const confirmation = page.getByRole("dialog", { name: "停用用藥計畫" });
  await expect(confirmation).toContainText("過去已服用、略過與漏服紀錄會保留");
  const findings = await new AxeBuilder({ page }).analyze();
  expect(findings.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.keyboard.press("Escape");
  await expect(confirmation).toHaveCount(0);
  await plans.getByRole("button", { name: "停用用藥計畫：Updated synthetic plan", exact: true }).click();
  await confirmation.getByRole("button", { name: "確認停用", exact: true }).click();
  await expect(plans).toContainText("目前沒有有效用藥計畫");
  const active = await value<Array<{ id: number }>>(`seniors/${senior.id}/medications`, family.token);
  expect(active.some(item => item.id === plan.id)).toBe(false);
  const all = await value<Array<{ id: number; active: boolean }>>(`seniors/${senior.id}/medications?active_only=false`, family.token);
  expect(all.find(item => item.id === plan.id)?.active).toBe(false);
});

test("medication scan: mobile review corrects synthetic AI output before real creation", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const page = family.page;
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await login(page, family);
  await page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  const add = page.getByRole("button", { name: "新增用藥", exact: true });
  await add.click();
  await page.getByRole("button", { name: /拍藥袋辨識/ }).click();
  const dialog = page.getByRole("dialog", { name: "新增用藥資訊" });
  const image = await page.evaluate(() => {
    const canvas = document.createElement("canvas"); canvas.width = canvas.height = 64;
    const context = canvas.getContext("2d")!; context.fillStyle = "white"; context.fillRect(0, 0, 64, 64);
    return canvas.toDataURL("image/png").split(",")[1];
  });
  await dialog.getByLabel("選擇藥袋照片", { exact: true }).setInputFiles({ name: "synthetic.png", mimeType: "image/png", buffer: Buffer.from(image, "base64") });
  await dialog.getByRole("button", { name: "開始 AI 辨識", exact: true }).click();
  await expect(dialog.getByRole("heading", { name: "確認辨識結果" })).toBeVisible();
  expect(await value<unknown[]>(`seniors/${senior.id}/medications`, family.token)).toHaveLength(0);
  await dialog.getByRole("button", { name: "確認並建立提醒", exact: true }).click();
  await expect(dialog.getByLabel("提醒時間", { exact: true })).toHaveAttribute("aria-invalid", "true");
  expect(await value<unknown[]>(`seniors/${senior.id}/medications`, family.token)).toHaveLength(0);
  await dialog.getByLabel("藥品名稱", { exact: true }).fill("Corrected synthetic scan");
  await dialog.getByLabel("每次劑量", { exact: true }).fill("Corrected synthetic dose");
  await dialog.getByLabel("提醒時間", { exact: true }).fill("08:00, 20:00, 08:00");
  await dialog.getByLabel("注意事項", { exact: true }).fill("Synthetic review only");
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  const findings = await new AxeBuilder({ page }).analyze();
  expect(findings.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);
  const confirm = dialog.getByRole("button", { name: "確認並建立提醒", exact: true });
  await confirm.focus(); await page.keyboard.press("Enter");
  await expect(dialog).toHaveCount(0);
  await expect(add).toBeFocused();
  const rows = await value<Array<{ name: string; dosage: string; reminder_times: string[]; instruction: string }>>(`seniors/${senior.id}/medications`, family.token);
  expect(rows).toHaveLength(1);
  expect(rows[0]).toMatchObject({ name: "Corrected synthetic scan", dosage: "Corrected synthetic dose", reminder_times: ["08:00", "20:00"], instruction: "Synthetic review only" });
});

test("senior home: two clean actions retain keyboard access and settings at mobile text zoom", async ({ world }) => {
  const user = await world.account();
  const page = user.page;
  await login(page, user);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    for (const size of ["100%", "200%"]) {
      await page.evaluate(value => { document.documentElement.style.fontSize = value; }, size);
      const home = page.getByRole("region", { name: "VoCare 陪伴首頁", exact: true });
      const actions = home.getByRole("navigation", { name: "主要操作" });
      await expect(actions.getByRole("button")).toHaveCount(2);
      await expect(home.getByRole("button", { name: /家屬端|查看照護摘要/ })).toHaveCount(0);
      const account = page.locator(".account-menu");
      const entry = account.locator(":scope > summary");
      await expect(entry).toHaveCount(1);
      expect(await entry.evaluate(el => {
        const r = el.getBoundingClientRect();
        return r.x + r.width / 2 > innerWidth / 2 && r.right <= innerWidth - 10 && r.top < 60;
      })).toBe(true);
      await entry.click(); await expect(account).toHaveAttribute("open", "");
      const panel = account.locator(":scope > .account-bar");
      await expect(panel.getByRole("button", { name: "登出帳號", exact: true })).toBeVisible();
      expect(await panel.evaluate(el => {
        const r = el.getBoundingClientRect();
        return r.left >= 0 && r.right <= innerWidth && el.scrollWidth <= el.clientWidth &&
          [...document.querySelectorAll(".face-voice-status, .face-preview-actions button, .face-help-button")].every(control => {
            const c = control.getBoundingClientRect();
            return r.right <= c.left || r.left >= c.right || r.bottom <= c.top || r.top >= c.bottom;
          });
      })).toBe(true);
      await entry.focus(); await page.keyboard.press("Enter");
      await expect(account).not.toHaveAttribute("open", ""); await expect(entry).toBeFocused();
      await page.keyboard.press("Enter"); await expect(account).toHaveAttribute("open", "");
      await page.keyboard.press("Tab");
      await expect.poll(() => panel.evaluate(el => el.contains(document.activeElement))).toBe(true);
      await page.keyboard.press("Shift+Tab"); await expect(entry).toBeFocused();
      await page.keyboard.press("Enter"); await expect(account).not.toHaveAttribute("open", "");

      await expect(home.getByText("設定與隱私", { exact: true })).toHaveCount(0);
      // The unchanged illustration contains each large title once; no overlay label remains.
      await expect(home.locator(".face-preview-art")).toHaveAttribute("src", "/vocare-first-screen-mouth.webp");
      await expect(actions.locator("span")).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      for (const name of ["更多功能", "打電話"]) {
        const button = actions.getByRole("button", { name, exact: true });
        await expect(button).toHaveAccessibleName(name);
        await expect(button).toBeVisible();
        expect(await button.evaluate(el => {
          const r = el.getBoundingClientRect();
          return r.width >= 44 && r.height >= 44 && r.left >= 0 && r.right <= innerWidth &&
            el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
        })).toBe(true);
      }
      const phone = actions.getByRole("button", { name: "打電話", exact: true });
      await phone.focus(); await page.keyboard.press("Enter");
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.keyboard.press("Escape"); await expect(phone).toBeFocused();
      await actions.getByRole("button", { name: "更多功能", exact: true }).focus();
      await page.keyboard.press("Enter");
      const settingsEntry = page.locator('.sidebar nav button[aria-label="設定與隱私"]');
      await settingsEntry.focus();
      await page.keyboard.press("Enter");
      await expect(page.getByRole("heading", { name: "個人與介面", exact: true })).toBeVisible();
      await expect(page.getByRole("form", { name: "健康基本資料" })).toBeVisible();
      // Desktop and mobile each expose a return control; use the visible one.
      await page.getByRole("button", { name: "返回陪伴畫面", exact: true }).filter({ visible: true }).click();
    }
  }
});

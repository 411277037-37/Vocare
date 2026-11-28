import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, value } from "./fixtures";

test("visual care: real water updates, responsive health cards and persisted owner settings", async ({ world }) => {
  const senior = await world.account();
  await value("life-statuses", senior.token, {
    senior_id: senior.id,
    category: "hydration",
    amount_ml: 300,
    recorded_at: new Date().toISOString(),
  });

  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();

  const overview = page.locator(".today-overview");
  const health = overview.locator(".today-health-grid");
  const water = health.locator(".today-water-card");
  await expect(health.getByText("今日用藥", { exact: true })).toBeVisible();
  await expect(health.getByText("尚無活動資料", { exact: true })).toBeVisible();
  await expect(health.getByText("尚未回報睡眠", { exact: true })).toBeVisible();
  await expect(health.getByRole("progressbar")).toHaveCount(0);
  await expect(water.getByText("300 ml", { exact: true })).toBeVisible();
  await expect(water.getByRole("button", { name: "快速記錄喝一杯" })).toBeEnabled();

  const expand = water.getByRole("button", { name: "展開更多飲水控制" });
  await expect(expand).toHaveAttribute("aria-expanded", "false");
  await expand.focus();
  await page.keyboard.press("Enter");
  await expect(water.getByRole("button", { name: "收合飲水控制" })).toHaveAttribute("aria-expanded", "true");
  const controls = water.locator(".quick-water-controls");
  await expect(controls).toBeVisible();
  await expect(controls.getByRole("button", { name: "撤銷上一筆", exact: true })).toBeDisabled();

  await controls.getByRole("button", { name: "＋ 喝半杯", exact: true }).click();
  await expect(water.getByText("400 ml", { exact: true })).toBeVisible();
  await controls.getByRole("button", { name: "撤銷上一筆", exact: true }).click();
  await expect(water.getByText("300 ml", { exact: true })).toBeVisible();
  await water.getByRole("button", { name: "收合飲水控制" }).click();
  await water.getByRole("button", { name: "快速記錄喝一杯" }).click();
  await expect(water.getByText("500 ml", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  const form = page.getByRole("form", { name: "健康基本資料" });
  await expect(form).toBeVisible();
  await form.getByLabel("常用水杯容量").selectOption("250");
  await form.getByRole("button", { name: "儲存水杯容量", exact: true }).click();
  await expect(form).toContainText("水杯容量已儲存。");
  await form.getByLabel("身高（cm）").fill("170.5");
  await form.getByLabel("體重（kg）").fill("65");
  await form.getByRole("button", { name: "儲存健康資料" }).focus();
  await page.keyboard.press("Enter");
  await expect(form).toContainText("健康基本資料已儲存。");

  for (const [width, scale] of [[1440, 1], [390, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await expect(form.getByRole("button", { name: "儲存健康資料" })).toBeVisible();
  }
  const settingsAxe = await new AxeBuilder({ page }).include(".health-settings-form").analyze();
  expect(settingsAxe.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);

  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
  await page.getByRole("button", { name: "今日總覽", exact: true }).click();
  await expect(water.getByText("500 ml", { exact: true })).toBeVisible();
  await water.getByRole("button", { name: "快速記錄喝一杯" }).click();
  await expect(water.getByText("750 ml", { exact: true })).toBeVisible();

  await page.reload();
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(water.getByText("750 ml", { exact: true })).toBeVisible();

  // Return to desktop navigation after the mobile settings checks.
  // The narrow navigation intentionally scrolls horizontally.
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await expect(form.getByLabel("身高（cm）")).toHaveValue("170.5");
  await expect(form.getByLabel("體重（kg）")).toHaveValue("65");
  await expect(form.getByLabel("常用水杯容量")).toHaveValue("250");
  const account = page.locator(".account-menu");
  await account.locator(":scope > summary").click();
  await account.getByRole("button", { name: "登出帳號", exact: true }).click();
  await expect(overview).toHaveCount(0);

  const other = await world.account();
  await login(page, other);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(water.getByText("0 ml", { exact: true })).toBeVisible();
  await expect(water).not.toContainText("750 ml");
});

test("today overview: health cards remain responsive and accessible without shifting the sidebar", async ({ world }) => {
  const senior = await world.account();
  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  const overview = page.locator(".today-overview");
  await expect(overview.locator(".today-health-card")).toHaveCount(4);
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const [width, scale] of [[1440, 1], [1024, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    const layout = await overview.evaluate(el => {
      const sidebar = document.querySelector(".sidebar")!;
      const before = sidebar.getBoundingClientRect().width;
      const previousDisplay = (el as HTMLElement).style.display;
      (el as HTMLElement).style.display = "none";
      const after = sidebar.getBoundingClientRect().width;
      (el as HTMLElement).style.display = previousDisplay;
      const grid = el.querySelector(".today-health-grid")!;
      const cards = [...grid.querySelectorAll<HTMLElement>(".today-health-card")];
      return {
        before, after,
        pageFits: document.documentElement.scrollWidth <= window.innerWidth,
        overviewFits: el.scrollWidth <= el.clientWidth,
        cardsFit: cards.every(card => card.scrollWidth <= card.clientWidth && card.getBoundingClientRect().right <= grid.getBoundingClientRect().right + 1),
        buttonsFit: [...el.querySelectorAll<HTMLElement>(".today-water-actions button")].every(button => button.getBoundingClientRect().height >= 42),
      };
    });
    expect(layout.before).toBe(layout.after);
    expect(layout.pageFits).toBe(true);
    expect(layout.overviewFits).toBe(true);
    expect(layout.cardsFit).toBe(true);
    expect(layout.buttonsFit).toBe(true);
  }
  const axe = await new AxeBuilder({ page }).include(".today-overview").analyze();
  expect(axe.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);

  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
});

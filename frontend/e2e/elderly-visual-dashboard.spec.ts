import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, value } from "./fixtures";

test("visual care: real water updates, focused cards, responsive cards and unchanged sidebar", async ({ world }) => {
  const senior = await world.account();
  await value("life-statuses", senior.token, { senior_id: senior.id, category: "hydration", amount_ml: 300, recorded_at: new Date().toISOString() });
  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  const summary = page.getByRole("region", { name: "今日照護圖形摘要" });
  const water = summary.getByRole("article", { name: "今日飲水摘要" });
  await expect(water).toContainText("今天已喝 1.5 杯");
  await expect(summary.getByRole("progressbar")).toHaveCount(0);
  await expect(water.getByRole("button", { name: "撤銷上一筆", exact: true })).toBeDisabled();
  await water.getByRole("button", { name: "＋ 喝半杯", exact: true }).click();
  await expect(water).toContainText("今天已喝 2 杯");
  await water.getByRole("button", { name: "撤銷上一筆", exact: true }).click();
  await expect(water).toContainText("今天已喝 1.5 杯");
  await expect(summary.getByRole("progressbar")).toHaveCount(0);
  await expect(page.locator('.daily-checkin-care .status-card.mint')).toHaveCount(0);
  await expect(page.getByRole("button", { name: /用藥設定/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /提醒設定/ })).toBeVisible();
  await expect(summary.getByRole("article", { name: "活動量摘要" })).toHaveCount(0);
  await expect(summary.getByRole("article", { name: "本人回報睡眠摘要" })).toHaveCount(0);
  await water.getByRole("button", { name: "前往設定與隱私" }).click();
  const form = page.getByRole("form", { name: "健康基本資料" });
  await form.getByLabel("常用水杯容量").selectOption("250");
  await form.getByRole("button", { name: "儲存水杯容量", exact: true }).click();
  await expect(form).toContainText("水杯容量已儲存。");
  await page.keyboard.press("Escape");
  await expect(water).toContainText("每杯以 250 ml 計算");
  await water.getByRole("button", { name: "前往設定與隱私" }).click();
  await expect(form.getByLabel("常用水杯容量")).toHaveValue("250");
  await form.getByLabel("常用水杯容量").selectOption("200");
  await form.getByLabel("身高（cm）").fill("170.5");
  await form.getByLabel("體重（kg）").fill("65");
  await form.getByRole("button", { name: "儲存健康資料" }).focus();
  await page.keyboard.press("Enter");
  await expect(form).toContainText("健康基本資料已儲存。");
  await page.keyboard.press("Escape");
  await expect(water).toContainText("每日目標約 8.1 杯");
  await page.reload();
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await expect(page.getByRole("heading", { name: "個人與介面", exact: true })).toBeVisible();
  await expect(form.getByLabel("身高（cm）")).toHaveValue("170.5");
  await expect(form.getByLabel("體重（kg）")).toHaveValue("65");
  await expect(form.getByLabel("常用水杯容量")).toHaveValue("200");
  for (const [width, scale] of [[1440, 1], [390, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    expect(await form.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    await expect(form.getByRole("button", { name: "儲存健康資料" })).toBeVisible();
  }
  const formAxe = await new AxeBuilder({ page }).include(".health-settings-form").analyze();
  expect(formAxe.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);
  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "今日總覽", exact: true }).click();
  await expect(water.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "300");
  const beforeFill = Number(await water.locator(".elder-visual-orb").getAttribute("data-fill-ratio"));
  expect(beforeFill).toBeCloseTo(300 / 1625);
  await water.getByRole("button", { name: "＋ 喝一杯", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(water).toContainText("今天已喝 2.5 杯");
  await water.getByRole("button", { name: "＋ 喝半杯", exact: true }).click();
  await expect(water).toContainText("今天已喝 3 杯");
  await water.getByRole("button", { name: "撤銷上一筆", exact: true }).click();
  await expect(water).toContainText("今天已喝 2.5 杯");
  await expect.poll(async () => Number(await water.locator(".elder-visual-orb").getAttribute("data-fill-ratio"))).toBeGreaterThan(beforeFill);
  await expect(water.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "500");
  await expect(water.locator(".elder-visual-water-level")).toHaveAttribute("style", /30\.769/);
  for (const [amount, total] of [[1125, 1625], [200, 1825]]) {
    await value("life-statuses", senior.token, { senior_id: senior.id, category: "hydration", amount_ml: amount });
    await expect(water.getByRole("progressbar")).toHaveAttribute("aria-valuetext", new RegExp(total.toLocaleString("zh-TW")));
    await expect(water.locator(".elder-visual-orb")).toHaveAttribute("data-fill-ratio", "1");
    await expect(water).toContainText("已達標");
  }
  await expect(water).toContainText("超過目標 200 ml");
  await page.emulateMedia({ reducedMotion: "reduce" });
  for (const [width, height] of [[1920, 1080], [1440, 900], [1366, 768], [1280, 720], [1024, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    for (const scale of [1, 2]) {
      await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
      const metrics = await summary.evaluate(el => {
        const sidebar = document.querySelector(".sidebar")!;
        const before = sidebar.getBoundingClientRect().width;
        const oldDisplay = (el as HTMLElement).style.display;
        (el as HTMLElement).style.display = "none";
        const without = sidebar.getBoundingClientRect().width;
        (el as HTMLElement).style.display = oldDisplay;
        const cards = [...el.querySelectorAll<HTMLElement>(".elder-visual-card")];
        const grid = el.querySelector(".elder-visual-grid")!;
        return { before, without, width: el.getBoundingClientRect().width,
          font: parseFloat(getComputedStyle(cards[0]).fontSize), rootFont: parseFloat(getComputedStyle(document.documentElement).fontSize),
          columns: getComputedStyle(grid).gridTemplateColumns.split(" ").length,
          circle: Math.abs(el.querySelector(".elder-visual-orb")!.getBoundingClientRect().width - el.querySelector(".elder-visual-orb")!.getBoundingClientRect().height) <= 1,
          remindersAbove: document.querySelector('.daily-checkin-reminders')!.getBoundingClientRect().bottom <= el.getBoundingClientRect().top,
          reminderAligned: Math.abs(document.querySelector('.daily-checkin-reminders')!.getBoundingClientRect().left - el.getBoundingClientRect().left) <= 1,
          buttonsFit: [...el.querySelectorAll(".quick-water-controls button")].every(b => b.scrollWidth <= b.clientWidth && b.getBoundingClientRect().height >= 44),
          fits: cards.every(card => card.scrollWidth <= card.clientWidth && card.getBoundingClientRect().right <= el.getBoundingClientRect().right + 1),
          transform: getComputedStyle(el).transform, zoom: getComputedStyle(el).zoom };
      });
      expect(metrics.before).toBe(metrics.without);
      expect(metrics.font).toBe(metrics.rootFont);
      expect(metrics.columns).toBe(metrics.width >= 42 * metrics.rootFont ? 2 : 1);
      expect(metrics.fits).toBe(true); expect(metrics.circle).toBe(true); expect(metrics.remindersAbove).toBe(true); expect(metrics.reminderAligned).toBe(true); expect(metrics.buttonsFit).toBe(true);
      expect(metrics.transform).toBe("none"); expect(metrics.zoom).toBe("1");
    }
  }
  // Narrow only this component's available width; no outer layout modifications.
  await summary.evaluate(el => { (el as HTMLElement).style.maxWidth = "280px"; });
  await expect.poll(() => summary.locator(".elder-visual-grid").evaluate(el => getComputedStyle(el).gridTemplateColumns.split(" ").length)).toBe(1);
  await summary.evaluate(el => { (el as HTMLElement).style.maxWidth = ""; });
  const findings = await new AxeBuilder({ page }).include(".elder-visual-summary").analyze();
  expect(findings.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);
  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
  const account = page.locator(".account-menu");
  await account.locator(":scope > summary").click();
  await account.getByRole("button", { name: "登出", exact: true }).click();
  await expect(summary).toHaveCount(0);
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(water).toContainText("每日目標約 8.1 杯");
  await account.locator(":scope > summary").click();
  await account.getByRole("button", { name: "登出", exact: true }).click();
  await expect(summary).toHaveCount(0);
  const other = await world.account(); await login(page, other);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(water).toContainText("今天已喝 0 杯");
  await expect(summary).not.toContainText("500");
  await expect(summary.getByRole("article", { name: "本人回報睡眠摘要" })).toHaveCount(0);
});

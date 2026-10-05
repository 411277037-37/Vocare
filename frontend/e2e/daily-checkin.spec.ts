import AxeBuilder from "@axe-core/playwright";
import { test, expect, login } from "./fixtures";

test("daily checkin: owner choices persist, partial updates, responsive keyboard and accessibility", async ({ world }) => {
  const senior = await world.account(); const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  const report = page.getByRole("region", { name: "今日狀況回報" });
  const sleep = report.getByRole("group", { name: "睡眠狀況" });
  const physical = report.getByRole("group", { name: "身體狀況" });
  const meal = report.getByRole("group", { name: "吃飯狀況" });
  await expect(sleep.getByRole("button", { name: "很好", exact: true })).toBeEnabled();
  await expect(report.locator('[aria-pressed="true"]')).toHaveCount(0);
  await sleep.getByRole("button", { name: "很好", exact: true }).focus();
  await page.keyboard.press("Enter");
  await expect(sleep.getByRole("button", { name: "很好", exact: true })).toHaveAttribute("aria-pressed", "true");
  await physical.getByRole("button", { name: "舒服", exact: true }).click();
  await meal.getByRole("button", { name: "有吃飯", exact: true }).click();
  await expect(report.locator('[aria-pressed="true"]')).toHaveCount(3);
  await page.reload();
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(sleep.getByRole("button", { name: "很好", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(physical.getByRole("button", { name: "舒服", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "有吃飯", exact: true })).toHaveAttribute("aria-pressed", "true");
  await sleep.getByRole("button", { name: "普通", exact: true }).click();
  await expect(sleep.getByRole("button", { name: "普通", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(physical.getByRole("button", { name: "舒服", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "有吃飯", exact: true })).toHaveAttribute("aria-pressed", "true");
  const summary = page.getByRole("region", { name: "今日照護圖形摘要" });
  await expect(summary.getByRole("article", { name: "今日飲水摘要" })).toBeVisible();
  await expect(summary.getByRole("article", { name: "今日用藥時序" })).toBeVisible();
  await expect(summary.getByRole("article", { name: "活動量摘要" })).toHaveCount(0);
  await expect(summary.getByRole("article", { name: "本人回報睡眠摘要" })).toHaveCount(0);
  for (const [width, scale] of [[1920, 1], [1440, 1], [1280, 1], [1440, 2], [390, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    const layout = await report.evaluate(el => {
      const sidebar = document.querySelector(".sidebar")!;
      const before = sidebar.getBoundingClientRect().width;
      (el as HTMLElement).style.display = "none";
      const after = sidebar.getBoundingClientRect().width;
      (el as HTMLElement).style.display = "";
      const columns = el.closest(".daily-checkin-columns")!;
      const care = columns.querySelector(".daily-checkin-care")!;
      const orb = care.querySelector(".elder-visual-orb")!.getBoundingClientRect();
      const left = care.getBoundingClientRect(), right = el.getBoundingClientRect();
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
      const wide = columns.getBoundingClientRect().width >= 64 * rem;
      return { before, after, fits: el.scrollWidth <= el.clientWidth,
        wide, columns: getComputedStyle(columns).gridTemplateColumns.split(" ").length,
        aligned: wide ? Math.abs(left.top - right.top) <= 1 && right.left >= left.right : right.top >= left.bottom,
        careFits: care.scrollWidth <= care.clientWidth,
        circle: Math.abs(orb.width - orb.height) <= 1,
        reportWidth: right.width, rem,
        buttonsFit: [...el.querySelectorAll("button")].every(button => button.scrollWidth <= button.clientWidth && button.getBoundingClientRect().height >= 44) };
    });
    expect(layout.before).toBe(layout.after); expect(layout.fits).toBe(true); expect(layout.buttonsFit).toBe(true);
    expect(layout.columns).toBe(layout.wide ? 2 : 1);
    expect(layout.aligned).toBe(true); expect(layout.careFits).toBe(true); expect(layout.circle).toBe(true);
    if (layout.wide) expect(layout.reportWidth).toBeLessThanOrEqual(26 * layout.rem + 1);
    await meal.getByRole("button", { name: "還沒吃", exact: true }).focus();
    await expect(meal.getByRole("button", { name: "還沒吃", exact: true })).toBeFocused();
  }
  await page.keyboard.press("Space");
  await expect(meal.getByRole("button", { name: "還沒吃", exact: true })).toHaveAttribute("aria-pressed", "true");
  const axe = await new AxeBuilder({ page }).include(".daily-checkin").analyze();
  expect(axe.violations.filter(v => ["critical", "serious"].includes(v.impact ?? "")).map(v => v.id)).toEqual([]);
  await page.evaluate(() => { document.documentElement.style.fontSize = "100%"; });
  const deviceEntry = page.locator('.sidebar nav button[aria-label="機器人與裝置"]');
  await deviceEntry.focus();
  await page.keyboard.press("Enter");
  for (const scale of [1, 2]) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    await expect(page.locator('.sidebar nav .active')).toHaveAttribute('aria-label', '機器人與裝置');
    await expect(page.locator('.section-card')).toHaveCount(3);
    expect(await page.locator('.content-inner').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    for (const title of ['裝置狀態', '移動與視野', '離線與同步']) {
      const entry = page.locator('.section-card').filter({has: page.getByText(title, {exact:true})});
      // Pointer activation must work too; keyboard focus cannot hide an overlay bug.
      await entry.click();
      const dialog = page.getByRole('dialog', {name:'機器人與裝置狀態',exact:true});
      for (const content of ['Android 手機','移動底盤','網路','視野','安全優先']) await expect(dialog).toContainText(content);
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
      await expect(entry).toBeFocused();
      await page.keyboard.press('Enter');
      await expect(dialog).toBeVisible();
      await page.getByRole('button',{name:'關閉',exact:true}).click();
      await expect(dialog).toHaveCount(0);
      await expect(entry).toBeFocused();
    }
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = '100%'; });
  const account = page.locator(".account-menu"); await account.locator(":scope > summary").click();
  await account.getByRole("button", { name: "登出", exact: true }).click();
  await expect(report).toHaveCount(0);
  await login(page, senior); await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(sleep.getByRole("button", { name: "普通", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "還沒吃", exact: true })).toHaveAttribute("aria-pressed", "true");
});

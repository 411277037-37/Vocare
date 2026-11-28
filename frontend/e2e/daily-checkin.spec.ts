import AxeBuilder from "@axe-core/playwright";
import { test, expect, login } from "./fixtures";

test("daily checkin: owner choices persist, partial updates, responsive keyboard and accessibility", async ({ world }) => {
  const senior = await world.account(); const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  const toggle = page.getByRole("button", { name: /更新今日狀況/ });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /收合今日狀況/ })).toHaveAttribute("aria-expanded", "true");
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
  await expect(report).toHaveCount(0);
  await page.getByRole("button", { name: /更新今日狀況/ }).click();
  await expect(sleep.getByRole("button", { name: "很好", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(physical.getByRole("button", { name: "舒服", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "有吃飯", exact: true })).toHaveAttribute("aria-pressed", "true");
  await sleep.getByRole("button", { name: "普通", exact: true }).click();
  await expect(sleep.getByRole("button", { name: "普通", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(physical.getByRole("button", { name: "舒服", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "有吃飯", exact: true })).toHaveAttribute("aria-pressed", "true");
  const health = page.locator(".today-health-grid");
  const sidebarHelp = page.locator(".sidebar-help-card");
  await expect(sidebarHelp).toContainText("需要幫忙時");
  await expect(sidebarHelp).toContainText("119");
  await expect(sidebarHelp).toContainText("安心專線 1925");
  await expect(sidebarHelp).toContainText("24 小時都有人接聽");
  await expect(sidebarHelp.locator("a, button")).toHaveCount(0);
  await expect(health.getByText("飲水", { exact: true })).toBeVisible();
  await expect(health.getByText("今日用藥", { exact: true })).toBeVisible();
  await expect(health.getByText("尚無活動資料", { exact: true })).toBeVisible();
  await expect(health.getByRole("progressbar")).toHaveCount(0);
  for (const [width, scale] of [[1920, 1], [1440, 1], [1280, 1], [1440, 2], [390, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 900 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    const layout = await report.evaluate(el => {
      const sidebar = document.querySelector(".sidebar")!;
      const before = sidebar.getBoundingClientRect().width;
      (el as HTMLElement).style.display = "none";
      const after = sidebar.getBoundingClientRect().width;
      (el as HTMLElement).style.display = "";
      const entry = el.closest(".today-checkin-entry")!;
      const cards = [...document.querySelectorAll<HTMLElement>(".today-health-card")];
      const grid = document.querySelector<HTMLElement>(".today-health-grid")!;
      return {
        before, after,
        fits: el.scrollWidth <= el.clientWidth && entry.scrollWidth <= entry.clientWidth,
        pageFits: document.documentElement.scrollWidth <= window.innerWidth,
        cardsFit: cards.every(card => card.scrollWidth <= card.clientWidth && card.getBoundingClientRect().right <= grid.getBoundingClientRect().right + 1),
        buttonsFit: [...el.querySelectorAll("button")].every(button => button.scrollWidth <= button.clientWidth && button.getBoundingClientRect().height >= 44),
      };
    });
    expect(layout.before).toBe(layout.after);
    expect(layout.fits).toBe(true);
    expect(layout.pageFits).toBe(true);
    expect(layout.cardsFit).toBe(true);
    expect(layout.buttonsFit).toBe(true);
    if (width === 1440 && scale === 2) {
      const sidebarScroll = await page.locator(".sidebar").evaluate(element => {
        const sidebar = element as HTMLElement;
        sidebar.scrollTop = sidebar.scrollHeight;
        const card = sidebar.querySelector<HTMLElement>(".sidebar-help-card")!;
        const footer = sidebar.querySelector<HTMLElement>(".sidebar-footer")!;
        return {
          overflowY: getComputedStyle(sidebar).overflowY,
          cardBeforeFooter: card.getBoundingClientRect().bottom <= footer.getBoundingClientRect().top,
          footerVisible: footer.getBoundingClientRect().bottom <= sidebar.getBoundingClientRect().bottom + 1,
        };
      });
      expect(sidebarScroll).toEqual({ overflowY: "auto", cardBeforeFooter: true, footerVisible: true });
    }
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
  await page.setViewportSize({ width: 1440, height: 900 });
  const desktopScan = page.locator(".device-scan-card");
  const desktopSide = page.locator(".device-dashboard-side");
  await expect(desktopScan).toBeVisible();
  await expect(desktopSide).toBeVisible();
  await expect.poll(async () => {
    const scanBox = await desktopScan.boundingBox();
    const sideBox = await desktopSide.boundingBox();
    return Boolean(scanBox && sideBox && Math.abs(scanBox.y - sideBox.y) <= 1 && sideBox.x > scanBox.x + scanBox.width);
  }).toBe(true);
  const deviceAxe = await new AxeBuilder({ page }).include('[aria-label="裝置管理中心"]').analyze();
  expect(deviceAxe.violations.filter(violation => ['critical', 'serious'].includes(violation.impact ?? '')).map(violation => violation.id)).toEqual([]);
  for (const scale of [1, 2]) {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.evaluate(factor => { document.documentElement.style.fontSize = `${factor * 100}%`; }, scale);
    await expect(page.locator('.sidebar nav .active')).toHaveAttribute('aria-label', '機器人與裝置');
    const deviceCenter = page.locator('[aria-label="裝置管理中心"]');
    await expect(deviceCenter).toBeVisible();
    for (const title of ['環境即時掃描', '機器人目前狀態', '聲音感知', '自主移動']) {
      await expect(deviceCenter.getByRole('heading', {name:title, exact:true})).toBeVisible();
    }
    await expect(deviceCenter).toContainText('尚未取得 LiDAR 掃描資料');
    await expect(deviceCenter).not.toContainText('正在掃描');
    await expect(page.locator('.section-card')).toHaveCount(0);
    expect(await page.locator('.content-inner').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    const movementControls = deviceCenter.locator('.device-direction-pad button');
    await expect(movementControls).toHaveCount(5);
    for (let index = 0; index < 5; index += 1) await expect(movementControls.nth(index)).toBeDisabled();
    await expect(deviceCenter.locator('.device-vision-list article')).toHaveCount(2);
    await expect(deviceCenter).toContainText('尚未提供同步佇列回報');
  }
  await page.evaluate(() => { document.documentElement.style.fontSize = '100%'; });
  const account = page.locator(".account-menu"); await account.locator(":scope > summary").click();
  await account.getByRole("button", { name: "登出帳號", exact: true }).click();
  await expect(report).toHaveCount(0);
  await login(page, senior); await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: /更新今日狀況/ }).click();
  await expect(sleep.getByRole("button", { name: "普通", exact: true })).toHaveAttribute("aria-pressed", "true");
  await expect(meal.getByRole("button", { name: "還沒吃", exact: true })).toHaveAttribute("aria-pressed", "true");
});

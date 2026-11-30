import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind } from "./fixtures";

test("family portal shares one warm accessible theme across every family page", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  await login(family.page, family);

  const portal = family.page.locator(".family-portal");
  const sidebar = portal.locator(".family-sidebar");
  await expect(portal).toBeVisible();
  await expect(sidebar).toBeVisible();

  expect(await portal.evaluate(element => {
    const style = getComputedStyle(element);
    return {
      page: style.getPropertyValue("--family-theme-page").trim(),
      surface: style.getPropertyValue("--family-theme-surface").trim(),
      primary: style.getPropertyValue("--family-theme-primary").trim(),
      sage: style.getPropertyValue("--family-theme-sage").trim(),
      ink: style.getPropertyValue("--family-theme-ink").trim(),
      background: style.backgroundImage,
    };
  })).toEqual({
    page: "#f7f3ea",
    surface: "#fffdf8",
    primary: "#427a99",
    sage: "#e5efe9",
    ink: "#243e52",
    background: expect.stringContaining("radial-gradient"),
  });

  const activeNavigation = sidebar.locator("nav button.active");
  await expect(activeNavigation).toHaveCSS("background-color", "rgb(232, 240, 246)");
  await expect(activeNavigation).toHaveCSS("color", "rgb(36, 80, 111)");
  await expect(sidebar).toHaveCSS("background-color", "rgb(255, 255, 255)");

  const pages = [
    ["今日總覽", ".family-care-overview"],
    ["回憶時光", ".memory-moments"],
    ["警報與事件", ".family-alert-center"],
    ["健康與用藥", ".family-health-center"],
    ["留言與聯絡", ".family-message-center"],
    ["位置與裝置", ".family-location-device"],
    ["授權與紀錄", ".family-access-center"],
  ] as const;

  for (const [navigationName, rootSelector] of pages) {
    await portal.getByRole("button", { name: navigationName, exact: true }).click();
    const root = portal.locator(rootSelector);
    await expect(root).toBeVisible();
    const color = rootSelector === ".family-message-center" ? "rgb(41, 45, 48)" : "rgb(36, 62, 82)";
    await expect(root).toHaveCSS("color", color);
  }

  await portal.getByRole("button", { name: "今日總覽", exact: true }).click();
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 768, height: 1024 },
    { width: 390, height: 844 },
  ]) {
    await family.page.setViewportSize(viewport);
    await expect(portal).toBeVisible();
    expect(await family.page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
  }

  await family.page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  expect(await family.page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
  const axe = await new AxeBuilder({ page: family.page }).include(".family-portal").analyze();
  expect(axe.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")).map(item => item.id)).toEqual([]);
});

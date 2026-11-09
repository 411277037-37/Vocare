import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, accountMenu, bind } from "./fixtures";

const familyGroups = ":scope > .family-account-section, :scope > .profile-avatar-settings, :scope > .ui-sound-preference, :scope > .account-invitation-settings";

test("family account menu keeps grouped controls readable without changing the senior panel", async ({ world }) => {
  const senior = await world.account("senior");
  const family = await world.account("family");
  await bind(senior, family);

  const page = family.page;
  await login(page, family);
  const familyMenu = page.locator(".account-menu-family");
  const familyPanel = familyMenu.locator(":scope > .account-bar");

  for (const [width, height, scale] of [[1440, 900, 1], [768, 1024, 1], [390, 844, 1], [390, 844, 2]] as const) {
    await page.setViewportSize({ width, height });
    await page.evaluate(value => { document.documentElement.style.fontSize = `${value * 100}%`; }, scale);
    await accountMenu(page);
    await expect(familyPanel).toBeVisible();
    await expect(familyPanel.locator(familyGroups)).toHaveCount(6);
    await expect(familyPanel.getByRole("switch")).toBeVisible();
    await expect(familyPanel.getByRole("button", { name: "試聽音效", exact: true })).toBeVisible();
    await expect(familyPanel.locator("#family-care-recipient")).toBeVisible();

    const layout = await familyPanel.evaluate((panel, selector) => {
      const panelRect = panel.getBoundingClientRect();
      const groups = [...panel.querySelectorAll(selector as string)].map(element => {
        const rect = element.getBoundingClientRect();
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, width: rect.width };
      });
      return {
        panel: { left: panelRect.left, right: panelRect.right, width: panelRect.width },
        groups,
        noHorizontalOverflow: panel.scrollWidth <= panel.clientWidth,
      };
    }, familyGroups);
    expect(layout.panel.left).toBeGreaterThanOrEqual(0);
    expect(layout.panel.right).toBeLessThanOrEqual(width);
    expect(layout.noHorizontalOverflow).toBe(true);
    for (const group of layout.groups) {
      expect(group.left).toBeGreaterThanOrEqual(layout.panel.left);
      expect(group.right).toBeLessThanOrEqual(layout.panel.right);
      expect(group.width).toBeGreaterThan(0);
    }
    for (let index = 1; index < layout.groups.length; index++) {
      expect(layout.groups[index].top).toBeGreaterThanOrEqual(layout.groups[index - 1].bottom - 1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await familyMenu.locator(":scope > summary").click();
  }

  await accountMenu(page);
  const soundSwitch = familyPanel.getByRole("switch");
  const initialSound = await soundSwitch.getAttribute("aria-checked");
  await soundSwitch.focus();
  await page.keyboard.press("Space");
  await expect(soundSwitch).toHaveAttribute("aria-checked", initialSound === "true" ? "false" : "true");
  const preview = familyPanel.getByRole("button", { name: "試聽音效", exact: true });
  await preview.focus();
  await page.keyboard.press("Enter");
  const violations = (await new AxeBuilder({ page }).include(".account-menu-family").analyze()).violations
    .filter(violation => ["critical", "serious"].includes(violation.impact ?? ""));
  expect(violations.map(violation => violation.id)).toEqual([]);

  const seniorPage = senior.page;
  await login(seniorPage, senior);
  await seniorPage.setViewportSize({ width: 390, height: 844 });
  await seniorPage.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  await accountMenu(seniorPage);
  const seniorMenu = seniorPage.locator(".account-menu-senior");
  await expect(seniorMenu).toBeVisible();
  await expect(seniorMenu.locator(".family-account-section")).toHaveCount(0);
  const seniorLayout = await seniorMenu.evaluate(element => {
    const rect = element.getBoundingClientRect();
    return { left: rect.left, right: rect.right };
  });
  expect(seniorLayout.left).toBeGreaterThanOrEqual(0);
  expect(seniorLayout.right).toBeLessThanOrEqual(390);
  expect(await seniorPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

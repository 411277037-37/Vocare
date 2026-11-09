import AxeBuilder from "@axe-core/playwright";
import { test, expect } from "./fixtures";

test("login uses the floral surface with responsive accessible account flows", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");

  const screen = page.locator(".auth-login-screen");
  const card = page.locator(".auth-login-card");
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare", exact: true })).toBeVisible();
  await expect(page.getByText("智慧陪伴，讓每一份關心都更靠近。", { exact: true })).toBeVisible();
  await expect(screen).toHaveCSS("background-color", "rgb(247, 243, 234)");
  expect(await screen.evaluate(element => getComputedStyle(element).backgroundImage)).toContain("vocare-login-floral.jpg");
  await expect(card.locator(".auth-brand-logo")).toBeVisible();
  expect(await card.locator(".auth-brand-logo").evaluate(element => getComputedStyle(element).backgroundImage)).toContain("vocare-logo-transparent.png");

  const desktopBox = await card.boundingBox();
  expect(desktopBox).not.toBeNull();
  expect(desktopBox!.width).toBeLessThanOrEqual(460);
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);

  await page.getByLabel("Email", { exact: true }).focus();
  await expect(page.getByLabel("Email", { exact: true })).toBeFocused();
  const axeDesktop = await new AxeBuilder({ page }).include(".auth-login-screen").analyze();
  expect(axeDesktop.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")).map(item => ({ id: item.id, targets: item.nodes.map(node => node.target) }))).toEqual([]);

  await page.getByRole("button", { name: "建立長者／家屬帳號", exact: true }).click();
  await expect(page.getByRole("heading", { name: "建立帳號", exact: true })).toBeVisible();
  await expect(page.getByLabel("姓名", { exact: true })).toBeVisible();
  await expect(page.locator("#auth-role")).toBeVisible();
  await expect(screen).toHaveCSS("background-color", "rgb(247, 243, 234)");
  for (const viewport of [{ width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await expect(page.getByLabel("姓名", { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
  }

  await page.getByRole("button", { name: "已有帳號，登入", exact: true }).click();
  await page.getByRole("button", { name: "忘記密碼", exact: true }).click();
  await expect(page.getByRole("heading", { name: "忘記密碼", exact: true })).toBeVisible();
  await expect(page.locator(".auth-recovery-card")).toBeVisible();
  await expect(screen).toHaveCSS("background-color", "rgb(247, 243, 234)");
  await page.getByRole("button", { name: "返回登入", exact: true }).click();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "登入", exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(1);
  const mobileBox = await card.boundingBox();
  expect(mobileBox).not.toBeNull();
  expect(mobileBox!.x).toBeGreaterThanOrEqual(0);
  expect(mobileBox!.x + mobileBox!.width).toBeLessThanOrEqual(390);

  const axeMobile = await new AxeBuilder({ page }).include(".auth-login-screen").analyze();
  expect(axeMobile.violations.filter(item => ["critical", "serious"].includes(item.impact ?? "")).map(item => ({ id: item.id, targets: item.nodes.map(node => node.target) }))).toEqual([]);
});

import { test, expect, login, accountMenu, bind } from "./fixtures";

async function installAudioProbe(page: import("@playwright/test").Page) {
  await page.addInitScript(() => {
    const starts: { frequency: number; at: number }[] = [];
    Object.defineProperty(window, "__vocareSoundStarts", { configurable: true, value: starts });
    class Parameter {
      value = 0;
      setValueAtTime(value: number) { this.value = value; }
      exponentialRampToValueAtTime(value: number) { this.value = value; }
    }
    class Oscillator {
      frequency = new Parameter();
      type = "sine";
      onended: null | (() => void) = null;
      connect(node: unknown) { return node; }
      disconnect() {}
      start(at: number) { starts.push({ frequency: this.frequency.value, at }); }
      stop() { queueMicrotask(() => this.onended?.()); }
    }
    class Gain {
      gain = new Parameter();
      connect(node: unknown) { return node; }
      disconnect() {}
    }
    class AudioProbeContext {
      currentTime = 1;
      destination = {};
      state: AudioContextState = "running";
      createOscillator() { return new Oscillator(); }
      createGain() { return new Gain(); }
      async resume() { this.state = "running"; }
    }
    Object.defineProperty(window, "AudioContext", { configurable: true, value: AudioProbeContext });
    Object.defineProperty(window, "webkitAudioContext", { configurable: true, value: undefined });
  });
}

async function soundCount(page: import("@playwright/test").Page) {
  return page.evaluate(() => ((window as typeof window & { __vocareSoundStarts?: unknown[] }).__vocareSoundStarts ?? []).length);
}
async function clearSounds(page: import("@playwright/test").Page) {
  await page.evaluate(() => { ((window as typeof window & { __vocareSoundStarts?: unknown[] }).__vocareSoundStarts ?? []).splice(0); });
}

test("button sounds are user controlled, persist per account and never replace safety UI", async ({ world }) => {
  const senior = await world.account("senior");
  const family = await world.account("family");
  await bind(senior, family);
  const page = senior.page;
  await installAudioProbe(page);
  await login(page, senior);
  expect(await soundCount(page), "initial load stays silent").toBe(0);

  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(page.getByRole("button", { name: "設定與隱私", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  const preference = page.locator(".settings-overview-page .ui-sound-preference");
  await expect(preference).toBeVisible();
  const toggle = preference.getByRole("switch", { name: /按鈕音效|已開啟|已關閉/ });
  await expect(toggle).toHaveAttribute("aria-checked", "true");

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-checked", "false");
  await clearSounds(page);
  await page.getByRole("button", { name: "回憶時光", exact: true }).click();
  expect(await soundCount(page), "disabled navigation stays silent").toBe(0);
  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await preference.getByRole("button", { name: "試聽音效", exact: true }).click();
  expect(await soundCount(page), "explicit preview works while disabled").toBe(1);

  await page.reload();
  await expect(page.getByLabel(/^帳號與登入：/)).toBeVisible();
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "設定與隱私", exact: true }).click();
  await expect(page.locator(".settings-overview-page .ui-sound-switch")).toHaveAttribute("aria-checked", "false");

  await page.locator(".settings-overview-page .ui-sound-switch").click();

  const height = page.getByLabel("身高（cm）", { exact: true });
  const weight = page.getByLabel("體重（kg）", { exact: true });
  await height.fill("170");
  await weight.fill("65");
  await clearSounds(page);
  await page.getByRole("button", { name: "儲存健康資料", exact: true }).click();
  await expect(page.getByText("健康基本資料已儲存。", { exact: true })).toBeVisible();
  await expect.poll(() => soundCount(page), { message: "successful API save plays the two-tone confirmation" }).toBe(2);

  // Sounds closer than the 70 ms anti-chatter interval are dropped by design; a person cannot save twice that fast, so
  // let the success tones age past it before the failing save.
  const afterSuccess = await page.evaluate(() => performance.now());
  await expect.poll(() => page.evaluate(start => performance.now() - start, afterSuccess)).toBeGreaterThan(120);
  await page.route("**/api/v1/seniors/*/settings", route => {
    if (route.request().method() === "PATCH") return route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "unavailable" } }) });
    return route.continue();
  });
  await height.fill("171");
  await clearSounds(page);
  await page.getByRole("button", { name: "儲存健康資料", exact: true }).click();
  await expect(page.getByText(/未能確認儲存成功/)).toBeVisible();
  await expect.poll(() => soundCount(page), { message: "failed user save plays one error tone" }).toBe(1);
  await page.unroute("**/api/v1/seniors/*/settings");

  const safetyNavigation = page.getByRole("button", { name: "安全與求助", exact: true });
  await clearSounds(page);
  await page.waitForTimeout(90); // Outside the intentional rapid-fire sound throttle.
  await safetyNavigation.focus();
  await safetyNavigation.press("Enter");
  await expect.poll(() => soundCount(page), { message: "keyboard navigation receives the same click feedback" }).toBe(1);
  await expect(page.getByRole("button", { name: "我需要幫助", exact: true })).toBeVisible();
  await clearSounds(page);
  await page.getByRole("button", { name: "我需要幫助", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "求助確認" })).toBeVisible();
  expect(await soundCount(page), "emergency flow has no general click sound").toBe(0);
  await page.getByRole("dialog", { name: "求助確認" }).getByRole("button", { name: "關閉", exact: true }).click();

  await page.getByRole("button", { name: "返回陪伴畫面", exact: true }).click();
  await clearSounds(page);
  await page.getByRole("button", { name: /隨時跟我說話/ }).click();
  await expect(page.getByRole("dialog", { name: "語音陪伴" })).toBeVisible();
  expect(await soundCount(page), "voice interaction stays free of general UI sounds").toBe(0);
  await page.getByRole("dialog", { name: "語音陪伴" }).getByRole("button", { name: "關閉", exact: true }).click();
  await clearSounds(page);
  await page.getByRole("button", { name: "打電話", exact: true }).click();
  await expect(page.locator(".contact-call-dialog")).toBeVisible();
  expect(await soundCount(page), "Demo call flow stays free of general UI sounds").toBe(0);
  await page.getByRole("button", { name: "關閉通話視窗", exact: true }).click();

  await accountMenu(page);
  await Promise.all([
    page.waitForResponse(response => new URL(response.url()).pathname.endsWith("/auth/logout") && response.ok()),
    page.locator(".account-menu").getByRole("button", { name: "登出帳號", exact: true }).click(),
  ]);
  await login(page, family);
  await accountMenu(page);
  await expect(page.locator(".account-menu .ui-sound-preference")).toHaveCount(0);
  await page.locator(".account-menu > summary").click();
  await page.getByRole("button", { name: "留言與聯絡", exact: true }).click();
  await expect(page.locator(".family-message-center")).toBeVisible();
  await clearSounds(page);
  await page.waitForResponse(response => response.url().includes("/messages?senior_id=") && response.status() === 200, { timeout: 7_000 });
  expect(await soundCount(page), "five-second message polling stays silent").toBe(0);
});

import { api, bind, expect, login, test, value } from "./fixtures";

// Synthetic samples only, sent the way the prebuilt VoCare Health Sync Shortcut sends them; they stand for no real person.
const zh = (date: Date) => {
  const local = new Date(date.getTime() + 8 * 3600_000); // Asia/Taipei, no daylight saving time
  const hour = local.getUTCHours();
  return `${local.getUTCFullYear()}年${local.getUTCMonth() + 1}月${local.getUTCDate()}日 ${hour < 12 ? "上午" : "下午"}${hour % 12 || 12}:${String(local.getUTCMinutes()).padStart(2, "0")}`;
};

test("apple health: pairing code for the prebuilt Shortcut, step sync, family view and unlink", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  // The nine existing grants; Apple 健康 is a separate one and stays off.
  await bind(senior, family);

  // The sync button sits right of 新增用藥, same height; without the separate grant it explains instead of pairing.
  await login(family.page, family);
  await family.page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  const add = family.page.getByRole("button", { name: "新增用藥", exact: true });
  const sync = family.page.getByRole("button", { name: "同步健康資料" });
  await expect(sync).toBeVisible();
  const [addBox, syncBox] = [await add.boundingBox(), await sync.boundingBox()];
  expect(addBox && syncBox && syncBox.x >= addBox.x + addBox.width && Math.abs(syncBox.height - addBox.height) <= 1).toBe(true);
  await sync.click();
  const forbidden = family.page.getByRole("dialog", { name: "尚未分享 Apple 健康資料" });
  await expect(forbidden).toContainText("家人與分享");
  await forbidden.getByRole("button", { name: "知道了" }).click();

  // The senior grants Apple 健康 separately; the dialog shows a real code and the QR that opens the Shortcut.
  await value(`family-links/${senior.id}/${family.id}`, senior.token, { can_view_device_health: true }, "PATCH");
  await family.page.reload();
  await family.page.getByRole("button", { name: "健康與用藥", exact: true }).click();
  const paired = family.page.waitForResponse(response => response.url().endsWith("/health/apple/pair") && response.request().method() === "POST");
  await family.page.getByRole("button", { name: "同步健康資料" }).click();
  const pairing = await (await paired).json() as { pairing_code: string; activation_url: string; shortcut_run_url: string };
  const dialog = family.page.getByRole("dialog", { name: "連結 Apple 健康" });
  await expect(dialog.getByRole("img", { name: /配對 QR Code/ })).toBeVisible();
  await expect(dialog.locator(".apple-health-code")).toHaveText(pairing.pairing_code);
  expect(pairing.shortcut_run_url).toBe("shortcuts://run-shortcut?name=VoCare%20Health%20Sync&input=text&text=" + encodeURIComponent(pairing.activation_url));

  // The Shortcut on the iPhone: the code (typed in lower case) buys this phone's own credential, once.
  const activate = (code: string) => fetch(`${process.env.VOCARE_E2E_ORIGIN}/api/v1/health/apple/shortcut/activate`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code, device_name: "長者的 iPhone" }),
  });
  const activated = await activate(pairing.pairing_code.toLowerCase());
  expect(activated.status).toBe(201);
  const { sync_token: credential, sync_url: syncUrl } = await activated.json() as { sync_token: string; sync_url: string };
  expect(credential.startsWith("vch_")).toBe(true);
  expect((await activate(pairing.pairing_code)).status).toBe(409);

  // The family's dialog notices the pairing by itself.
  await expect(dialog).toContainText("已連結 長者的 iPhone", { timeout: 15_000 });
  await dialog.getByRole("button", { name: "完成" }).click();

  // Steps first: the Shortcut sends the whole sample list as columns, dates in the iPhone's own words.
  const now = new Date();
  const day = 24 * 3600_000, taipei = 8 * 3600_000;
  const taipeiMidnight = new Date(Math.floor((now.getTime() + taipei) / day) * day - taipei);
  const first = new Date(Math.max(taipeiMidnight.getTime() + 60_000, now.getTime() - 50 * 60_000));
  const second = new Date(first.getTime() + 15 * 60_000);
  const upload = (body: unknown) => fetch(`${process.env.VOCARE_E2E_ORIGIN}${new URL(syncUrl).pathname}`, {
    method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${credential}` }, body: JSON.stringify(body),
  });
  const steps = await upload({ type: "steps", values: "600\n634", starts: `${zh(first)}\n${zh(second)}`,
    ends: `${zh(new Date(first.getTime() + 600_000))}\n${zh(new Date(second.getTime() + 600_000))}`, sources: "iPhone" });
  const stepResult = await steps.json() as { status: string; imported: number };
  expect([steps.status, stepResult.status, stepResult.imported]).toEqual([200, "success", 2]);

  await family.page.getByRole("button", { name: "同步健康資料" }).click();
  await expect(family.page.locator(".apple-health-sync-notice")).toContainText("已更新 Apple 健康資料・最後同步");
  const readings = family.page.locator(".family-health-device");
  await expect(readings).toContainText("今日步數");
  await expect(readings).toContainText("1,234");

  // Then sleep: it updates the existing 睡眠 item, so 今日生活回報's count and ring move (steps never do).
  // The Shortcut's sleep lines: sleep|stage|stage|start|end|source. Awake and in-bed time are not sleep.
  const sleepEnd = new Date(Math.min(now.getTime() - 10 * 60_000, taipeiMidnight.getTime() + 6 * 3600_000));
  const sleepStart = new Date(sleepEnd.getTime() - 6 * 3600_000);
  const lines = [
    `sleep|在床上|stage|${zh(new Date(sleepStart.getTime() - 30 * 60_000))}|${zh(sleepEnd)}|iPhone`,
    `sleep|核心|stage|${zh(sleepStart)}|${zh(new Date(sleepStart.getTime() + 3 * 3600_000))}|Apple Watch`,
    `sleep|清醒|stage|${zh(new Date(sleepStart.getTime() + 3 * 3600_000))}|${zh(new Date(sleepStart.getTime() + 3.5 * 3600_000))}|Apple Watch`,
    `sleep|快速動眼期|stage|${zh(new Date(sleepStart.getTime() + 3.5 * 3600_000))}|${zh(sleepEnd)}|Apple Watch`,
  ];
  const sleep = await upload({ samples: lines.join("\n") });
  expect((await sleep.json() as { imported: number; rejected: number })).toMatchObject({ imported: 4, rejected: 0 });
  await family.page.getByRole("button", { name: "同步健康資料" }).click();
  const sleepTile = family.page.locator(".family-health-life-list article", { hasText: "睡眠" });
  // From falling asleep to waking up: 6 hours (the 30 awake minutes inside are part of the span).
  await expect(sleepTile).toContainText("6 小時");
  await expect(sleepTile).toContainText("Apple 健康");
  await expect(family.page.locator(".family-health-summary .life")).toContainText("1 / 4 項有紀錄");
  await expect(family.page.locator(".family-health-summary .life .family-health-ring")).toContainText("25%");
  // The 7-day table fills today's night from Apple 健康, labelled with its source.
  await expect(family.page.locator(".family-health-trend-table tbody tr").last()).toContainText("6 小時（Apple 健康）");

  // The family cannot unlink or delete; the senior unlinks in 設定與隱私 and the credential stops working.
  expect((await api(`health/apple/connection?senior_id=${senior.id}`, family.token, undefined, "DELETE")).status).toBe(403);
  await login(senior.page, senior);
  await senior.page.getByRole("button", { name: "更多功能" }).first().click();
  await senior.page.getByRole("button", { name: /設定與隱私/ }).first().click();
  await senior.page.getByRole("tab", { name: "感測與資料" }).click();
  const card = senior.page.locator(".apple-health-settings");
  await expect(card).toContainText("長者的 iPhone");
  await card.getByRole("button", { name: "解除連結" }).click();
  await senior.page.getByRole("dialog", { name: "解除 Apple 健康連結？" }).getByRole("button", { name: "解除連結" }).click();
  await expect(card).toContainText("已解除連結，同步憑證已失效");
  expect((await upload({ type: "steps", values: "1", starts: zh(now) })).status).toBe(401);
});

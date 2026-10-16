import { mkdirSync, writeFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind, value, grant } from "./fixtures";

test("family messaging: real separate rooms, persisted replies and accessible responsive layout", async ({ world }) => {
  const senior = await world.account();
  const son = await world.account("family");
  const secondSon = await world.account("family");
  const daughter = await world.account("family");
  const denied = await world.account("family");
  for (const [account, name, relationship_label] of [[son, "合成家人甲", "兒子"], [daughter, "合成家人乙", "女兒"], [secondSon, "合成家人丙", "兒子"], [denied, "合成未授權", "家屬"]] as const) {
    await value(`family-members/${account.id}`, account.token, { name, relationship_label }, "PATCH");
    await bind(senior, account, account !== denied);
  }
  for (const [account, content] of [[son, "合成兒子留言"], [daughter, "合成女兒留言"], [secondSon, "合成另一位兒子留言"]] as const) {
    await value("messages", account.token, { senior_id: senior.id, family_member_id: account.id, sender_role: "family", content });
  }
  const page = senior.page;
  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(page.locator("#family-group")).toHaveCount(0);
  await expect(page.locator(".today-health-grid")).toContainText("今日用藥");
  await expect(page.locator(".today-family-message")).toContainText(/合成.*留言/);
  await expect(page.getByRole("button", { name: "查看留言", exact: true })).toBeVisible();
  await expect(page.locator(".sidebar nav button")).toHaveText(["今日總覽", "家人聯絡", "回憶時光", "行程與提醒", "安全與求助", "機器人與裝置", "設定與隱私"]);
  await page.getByRole("button", { name: "家人聯絡", exact: true }).click();
  const chat = page.getByRole("region", { name: "家人聊天室", exact: true });
  await expect(chat.getByText("合成未授權")).toHaveCount(0);
  const sonRoom = chat.locator(".family-chat-person").filter({ hasText: "合成家人甲" });
  const daughterRoom = chat.locator(".family-chat-person").filter({ hasText: "合成家人乙" });
  await expect(chat.locator(".family-chat-person")).toHaveCount(3);
  await expect(sonRoom).toBeVisible(); await expect(daughterRoom).toBeVisible();
  await expect(chat.getByRole("button", { name: "打電話給兒子合成家人甲，通話功能尚未連線" })).toBeDisabled();
  await sonRoom.focus(); await page.keyboard.press("Enter");
  await expect(chat.getByRole("heading", { level: 2 })).toHaveText("合成家人甲（兒子）");
  await expect(chat.getByRole("list", { name: "歷史訊息" })).toHaveText(/合成兒子留言/);
  await expect(chat.getByRole("button", { name: "傳送", exact: true })).toBeDisabled();
  await chat.getByLabel("留言內容").fill("合成長者回覆甲");
  await chat.getByRole("button", { name: "傳送", exact: true }).click();
  await expect(chat.getByRole("list", { name: "歷史訊息" })).toContainText("合成長者回覆甲");
  await daughterRoom.click();
  await expect(chat.getByRole("list", { name: "歷史訊息" })).toContainText("合成女兒留言");
  await expect(chat.getByRole("list", { name: "歷史訊息" })).not.toContainText("合成長者回覆甲");
  await chat.locator(".family-chat-person").filter({hasText:"合成家人丙"}).click();
  await expect(chat.getByRole("list", {name:"歷史訊息"})).toContainText("合成另一位兒子留言");
  await expect(chat.getByRole("list", {name:"歷史訊息"})).not.toContainText("合成長者回覆甲");
  await page.reload(); await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "家人聯絡", exact: true }).click();
  await sonRoom.click(); await expect(chat.getByRole("list", { name: "歷史訊息" })).toContainText("合成長者回覆甲");
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 900 });
    for (const scale of [1, 2]) {
      await page.evaluate(size => { document.documentElement.style.fontSize = `${size * 100}%`; }, scale);
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
      const findings = (await new AxeBuilder({ page }).include('.family-chat').analyze()).violations.filter(v => ['critical','serious'].includes(v.impact ?? ''));
      mkdirSync("e2e-artifacts", {recursive:true});
      writeFileSync(`e2e-artifacts/axe-family-${width}-${scale}.json`, JSON.stringify(findings.map(v => ({id:v.id,impact:v.impact,targets:v.nodes.map(n=>n.target)}))));
      expect(findings.map(v => v.id)).toEqual([]);
      await chat.getByRole('button', { name: '返回家人列表' }).click();
      await expect(sonRoom).toBeVisible();
      await sonRoom.focus(); await page.keyboard.press('Enter');
      await expect(chat.getByLabel('留言內容')).toBeVisible();
    }
  }
  await grant(senior, son, false);
  await expect(chat.getByRole('heading', { name: '合成家人甲（兒子）' })).toHaveCount(0);
  await expect(sonRoom).toHaveCount(0);
});

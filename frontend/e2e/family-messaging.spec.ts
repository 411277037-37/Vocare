import { mkdirSync, writeFileSync } from "node:fs";
import AxeBuilder from "@axe-core/playwright";
import { test, expect, login, bind, value, grant, origin } from "./fixtures";

const avatarPng = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
  "base64",
);

async function uploadSyntheticAvatar(token: string) {
  const response = await fetch(`${origin}/api/v1/me/avatar`, {
    method: "PUT",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "image/png",
      Origin: origin,
      "X-VoCare-CSRF": "1",
    },
    body: avatarPng,
  });
  expect(response.status).toBe(200);
}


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
  for (let index = 1; index <= 14; index += 1) {
    await value("messages", son.token, { senior_id: senior.id, family_member_id: son.id, sender_role: "family", content: `合成歷史留言 ${index}` });
  }
  await uploadSyntheticAvatar(senior.token);
  await uploadSyntheticAvatar(son.token);
  const page = senior.page;
  await page.setViewportSize({ width: 1440, height: 900 });
  await login(page, senior);
  const fontState = await page.evaluate(async () => {
    await Promise.all([
      document.fonts.load('650 16px "Source Han Sans TW"', "臺灣家人聯絡"),
      document.fonts.load('825 40px "Source Han Serif TW"', "家人聯絡"),
    ]);
    const loadedFamilies = Array.from(document.fonts)
      .filter(font => font.status === "loaded")
      .map(font => font.family);
    return {
      sansLoaded: loadedFamilies.some(family => family.includes("Source Han Sans TW")),
      serifLoaded: loadedFamilies.some(family => family.includes("Source Han Serif TW")),
      bodyFamily: getComputedStyle(document.body).fontFamily,
      buttonFamily: getComputedStyle(document.querySelector("button")!).fontFamily,
    };
  });
  expect(fontState.sansLoaded).toBe(true);
  expect(fontState.serifLoaded).toBe(true);
  expect(fontState.bodyFamily).toContain("Source Han Sans TW");
  expect(fontState.buttonFamily).toContain("Source Han Sans TW");
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await expect(page.locator(".account-menu-summary .account-menu-avatar img")).toBeVisible();
  await expect(page.locator("#family-group")).toHaveCount(0);
  await expect(page.locator(".today-health-grid")).toContainText("今日用藥");
  await expect(page.locator(".today-family-message")).toContainText(/合成.*留言/);
  await expect(page.getByRole("button", { name: "查看留言", exact: true })).toBeVisible();
  await expect(page.locator(".sidebar nav button")).toHaveText(["今日總覽", "家人聯絡", "回憶時光", "行程與提醒", "安全與求助", "機器人與裝置", "設定與隱私"]);
  await page.getByRole("button", { name: "家人聯絡", exact: true }).click();
  const chat = page.getByRole("region", { name: "家人聊天室", exact: true });
  await expect(chat.getByText("合成未授權")).toHaveCount(0);
  await expect(chat.locator(".family-family-card")).toBeVisible();
  await expect(chat.locator(".family-quick-actions")).toBeVisible();
  await expect(chat.locator(".family-chat-list")).toBeVisible();
  await expect(chat.locator(".family-chat-stage")).toContainText("家人快照");
  await expect(chat.locator(".family-chat-stage")).toContainText("生活分享示意");
  await expect(chat.locator(".family-chat-quick-person").first()).toBeVisible();
  const typography = await chat.evaluate(() => {
    const read = (selector: string) => {
      const element = document.querySelector(selector);
      if (!(element instanceof HTMLElement)) throw new Error(`Missing typography fixture: ${selector}`);
      const style = getComputedStyle(element);
      return { fontWeight: style.fontWeight, fontSize: Number.parseFloat(style.fontSize) };
    };
    return {
      body: read("body"),
      title: read(".family-chat-intro h1"),
      titleFamily: getComputedStyle(document.querySelector(".family-chat-intro h1")!).fontFamily,
      navigation: read(".sidebar nav button"),
      familyName: read(".family-chat-quick-person strong"),
      invite: read(".family-chat-invite"),
      helper: read(".family-chat-section-label span"),
    };
  });
  expect(typography.titleFamily).toContain("Source Han Sans TW");
  expect({
    body: typography.body.fontWeight,
    title: typography.title.fontWeight,
    navigation: typography.navigation.fontWeight,
    familyName: typography.familyName.fontWeight,
    invite: typography.invite.fontWeight,
    helper: typography.helper.fontWeight,
  }).toEqual({ body: "650", title: "825", navigation: "750", familyName: "750", invite: "750", helper: "650" });
  expect(typography.helper.fontSize).toBeGreaterThanOrEqual(12.8);
  await expect.poll(async () => {
    const [familyCard, quickCard, recentCard, stageCard] = await Promise.all([
      chat.locator(".family-family-card").boundingBox(),
      chat.locator(".family-quick-actions").boundingBox(),
      chat.locator(".family-chat-list").boundingBox(),
      chat.locator(".family-chat-stage").boundingBox(),
    ]);
    return familyCard !== null && quickCard !== null && recentCard !== null && stageCard !== null
      && Math.abs(familyCard.y - quickCard.y) <= 1
      && recentCard.y >= familyCard.y + familyCard.height
      && stageCard.y >= quickCard.y + quickCard.height
      && stageCard.y < recentCard.y;
  }).toBe(true);
  for (const viewport of [{ width: 1536, height: 1024 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(viewport);
    const [section, recent, stage, lastRow] = await Promise.all([
      chat.boundingBox(),
      chat.locator(".family-chat-list").boundingBox(),
      chat.locator(".family-chat-stage").boundingBox(),
      chat.locator(".family-chat-list article").last().boundingBox(),
    ]);
    const snapshots = await chat.locator(".family-snapshots").boundingBox();
    expect(section).not.toBeNull();
    expect(recent).not.toBeNull();
    expect(stage).not.toBeNull();
    expect(lastRow).not.toBeNull();
    expect(snapshots).not.toBeNull();
    if (!section || !recent || !stage || !lastRow || !snapshots) throw new Error("Missing family activity geometry");
    const sectionBottom = section.y + section.height;
    const cardsBottom = Math.max(recent.y + recent.height, stage.y + stage.height);
    // 11-29: 最近的對話 hugs its rows instead of stretching down to the stage (no tall empty card).
    expect((recent.y + recent.height) - (lastRow.y + lastRow.height)).toBeLessThanOrEqual(40);
    // With no chat open the stage is the 家人快照 card, which also hugs its content: it must not cut the card off.
    expect(snapshots.y + snapshots.height).toBeLessThanOrEqual(stage.y + stage.height + 1);
    expect(sectionBottom - cardsBottom).toBeGreaterThanOrEqual(24);
    expect(sectionBottom - cardsBottom).toBeLessThanOrEqual(40);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  const sonRoom = chat.locator(".family-chat-person").filter({ hasText: "合成家人甲" });
  const daughterRoom = chat.locator(".family-chat-person").filter({ hasText: "合成家人乙" });
  await expect(chat.locator(".family-chat-person")).toHaveCount(3);
  await expect(sonRoom).toBeVisible(); await expect(daughterRoom).toBeVisible();
  await expect(chat.getByRole("region", { name: "快速選擇家人" }).getByRole("button", { name: "查看與合成家人甲的對話" }).locator("img")).toBeVisible();
  await expect(chat.getByRole("button", { name: "打電話給兒子合成家人甲，通話功能尚未連線" })).toBeDisabled();
  await sonRoom.focus(); await page.keyboard.press("Enter");
  await expect(chat.getByRole("heading", { name: "合成家人甲（兒子）" })).toBeVisible();
  await expect(chat.getByRole("list", { name: "歷史訊息" })).toHaveText(/合成兒子留言/);
  await expect(chat.locator(".family-chat-quick-list")).toHaveCSS("flex-wrap", "nowrap");
  for (const viewport of [{ width: 1536, height: 1024 }, { width: 1440, height: 900 }]) {
    await page.setViewportSize(viewport);
    const [section, recent, stage, composer, lastRow] = await Promise.all([
      chat.boundingBox(),
      chat.locator(".family-chat-list").boundingBox(),
      chat.locator(".family-chat-stage").boundingBox(),
      chat.locator(".family-chat-composer").boundingBox(),
      chat.locator(".family-chat-list article").last().boundingBox(),
    ]);
    expect(section).not.toBeNull();
    expect(recent).not.toBeNull();
    expect(stage).not.toBeNull();
    expect(composer).not.toBeNull();
    expect(lastRow).not.toBeNull();
    if (!section || !recent || !stage || !composer || !lastRow) throw new Error("Missing family chat geometry");
    const minimumStageHeight = viewport.height === 1024 ? 520 : 475;
    const sectionBottom = section.y + section.height;
    const cardsBottom = Math.max(recent.y + recent.height, stage.y + stage.height);
    expect((recent.y + recent.height) - (lastRow.y + lastRow.height)).toBeLessThanOrEqual(40);
    expect(stage.height).toBeGreaterThanOrEqual(minimumStageHeight);
    expect(composer.y + composer.height).toBeLessThanOrEqual(stage.y + stage.height);
    expect(sectionBottom - cardsBottom).toBeGreaterThanOrEqual(24);
    expect(sectionBottom - cardsBottom).toBeLessThanOrEqual(40);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await chat.locator(".family-chat-composer").scrollIntoViewIfNeeded();
  await expect(chat.getByLabel("留言內容")).toBeVisible();
  await expect(chat.locator(".family-chat-thread")).toHaveCSS("overflow", "hidden");
  await expect.poll(() => chat.locator(".family-chat-thread").evaluate(element => element.getBoundingClientRect().height <= 660)).toBe(true);
  await expect.poll(() => chat.locator(".family-chat-messages").evaluate(element => element.scrollHeight > element.clientHeight)).toBe(true);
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
      if (width === 390) {
        await chat.getByRole('button', { name: '返回家人快照' }).click();
        await expect(sonRoom).toBeVisible();
        await sonRoom.focus(); await page.keyboard.press('Enter');
      }
      await expect(chat.getByLabel('留言內容')).toBeVisible();
    }
  }
  await grant(senior, son, false);
  await expect(chat.getByRole('heading', { name: '合成家人甲（兒子）' })).toHaveCount(0);
  await expect(sonRoom).toHaveCount(0);
});

import AxeBuilder from "@axe-core/playwright";
import { test, expect, login } from "./fixtures";

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64");

const rgb = {
  paper: "rgba(255, 255, 255, 0.94)",
  mist: "rgb(240, 244, 245)",
  blue: "rgb(66, 122, 153)",
  blueHover: "rgb(53, 107, 136)",
  sage: "rgb(229, 239, 233)",
  ink: "rgb(36, 62, 82)",
};

test("memory moments uses a white surface and mist accents for browse, image states, add and manage modes", async ({ world }) => {
  const senior = await world.account();
  const page = senior.page;
  const records = [
    { id: 1, title: "窗邊時光", description: "等待載入失敗的測試照片", memory_date: "2026-10-25", image_width: 1600, image_height: 1200 },
    { id: 2, title: "一起散步", description: "正常顯示的測試照片", memory_date: "2026-10-24", image_width: 1600, image_height: 900 },
    { id: 3, title: "家庭聚會", description: "側邊與縮圖佔位測試", memory_date: "2026-10-23", image_width: 900, image_height: 1600 },
  ].map(record => ({
    ...record,
    senior_id: senior.id,
    created_by_account_id: senior.id,
    created_by_role: "senior",
    created_by_name: "測試長者",
    image_status: "ready",
    image_mime_type: "image/png",
    image_size_bytes: png.length,
    created_at: "2026-10-25T01:00:00Z",
    updated_at: "2026-10-25T01:00:00Z",
    image_url: `/api/v1/memory-moments/${record.id}/image`,
  }));

  await page.route(/\/api\/v1\/seniors\/\d+\/memory-moments\?limit=50$/, route => route.fulfill({
    status: 200,
    contentType: "application/json",
    body: JSON.stringify(records),
  }));
  await page.route(/\/api\/v1\/memory-moments\/(\d+)\/image$/, async route => {
    const id = Number(route.request().url().match(/memory-moments\/(\d+)\/image$/)?.[1]);
    if (id === 1) {
      await new Promise(resolve => setTimeout(resolve, 700));
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "isolated image failure" } }) });
      return;
    }
    if (id === 3) {
      await route.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: { message: "isolated thumbnail failure" } }) });
      return;
    }
    await route.fulfill({ status: 200, contentType: "image/png", body: png });
  });

  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();
  await page.getByRole("button", { name: "回憶時光", exact: true }).click();
  const memory = page.locator(".memory-moments");
  await expect(memory.getByRole("heading", { name: "回憶時光", exact: true })).toBeVisible();

  const currentFrame = memory.locator(".memory-carousel-card.is-current .memory-photo-frame");
  await expect(currentFrame).toHaveAttribute("data-image-status", "loading");
  expect(await currentFrame.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);
  expect(await currentFrame.locator(".memory-image-placeholder").evaluate(element => ({
    backgroundColor: getComputedStyle(element).backgroundColor,
    backgroundImage: getComputedStyle(element).backgroundImage,
  }))).toEqual({ backgroundColor: rgb.mist, backgroundImage: "none" });

  await expect(currentFrame).toHaveAttribute("data-image-status", "error");
  await expect(currentFrame.getByText("照片暫時無法載入", { exact: true })).toBeVisible();
  await expect(currentFrame.getByRole("button", { name: "重新載入照片", exact: true })).toBeVisible();
  expect(await currentFrame.locator(".memory-image-placeholder").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);

  const browseButton = memory.getByRole("button", { name: "瀏覽回憶", exact: true });
  expect(await browseButton.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.blue);
  expect(await memory.locator(".memory-card-meta time").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.sage);
  expect(await memory.locator(".memory-position i.active").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.blue);
  expect(await memory.locator(".memory-arrow-next").evaluate(element => getComputedStyle(element).color)).toBe(rgb.ink);
  expect(await memory.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.paper);

  await memory.getByRole("button", { name: "下一張回憶", exact: true }).click();
  const loadedImage = memory.locator(".memory-carousel-card.is-current img");
  await expect(loadedImage).toBeVisible();
  expect(await loadedImage.evaluate(element => ({ objectFit: getComputedStyle(element).objectFit, filter: getComputedStyle(element).filter }))).toEqual({ objectFit: "contain", filter: "none" });
  const sideFrame = memory.locator('.memory-carousel-card[data-memory-id="3"] .memory-photo-frame');
  await expect(sideFrame).toHaveAttribute("data-image-status", "error");
  expect(await sideFrame.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);
  expect(await sideFrame.locator(".memory-image-placeholder").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);

  await memory.getByRole("button", { name: "新增回憶", exact: true }).click();
  expect(await memory.locator(".memory-file-picker").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);
  expect(await memory.locator(".memory-add legend b").first().evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.sage);
  const addButton = memory.getByRole("button", { name: "新增回憶", exact: true });
  await page.mouse.move(0, 0);
  expect(await addButton.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.blue);
  await addButton.hover();
  expect(await addButton.evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.blueHover);
  await page.keyboard.press("Tab");
  await addButton.focus();
  expect(await addButton.evaluate(element => getComputedStyle(element).outlineStyle)).toBe("solid");

  await memory.getByRole("button", { name: "管理模式", exact: true }).click();
  await expect(memory.locator(".memory-manager")).toBeVisible();
  expect(await memory.locator(".memory-thumbnail-image").first().evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);
  expect(await memory.locator(".memory-thumbnail-image .memory-image-placeholder").first().evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);
  await memory.getByRole("button", { name: "編輯回憶：窗邊時光", exact: true }).click();
  expect(await memory.locator(".memory-edit-form").evaluate(element => getComputedStyle(element).backgroundColor)).toBe(rgb.mist);

  await memory.getByRole("button", { name: "瀏覽回憶", exact: true }).click();
  for (const viewport of [
    { width: 1536, height: 1024, scale: 1 },
    { width: 1440, height: 900, scale: 1 },
    { width: 1024, height: 768, scale: 1 },
    { width: 390, height: 844, scale: 1 },
    { width: 390, height: 844, scale: 2 },
  ]) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.evaluate(scale => {
      document.documentElement.style.fontSize = scale === 1 ? "" : `${scale * 100}%`;
      window.scrollTo(0, 0);
    }, viewport.scale);
    await expect(memory).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1)).toBe(true);
  }

  const result = await new AxeBuilder({ page }).include(".memory-moments").analyze();
  expect(result.violations.filter(violation => ["critical", "serious"].includes(violation.impact ?? ""))).toEqual([]);
});

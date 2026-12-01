import { test, expect, login, bind } from "./fixtures";

type TextStyle = { family: string; size: number; weight: string };

async function styleOf(locator: import("@playwright/test").Locator): Promise<TextStyle> {
  return locator.evaluate((element) => {
    const style = getComputedStyle(element);
    return {
      family: style.fontFamily,
      size: Number.parseFloat(style.fontSize),
      weight: style.fontWeight,
    };
  });
}

test("typography: dual Source Han fonts, shared senior titles and responsive readability", async ({ world }) => {
  const senior = await world.account();
  const family = await world.account("family");
  await bind(senior, family);
  const page = senior.page;

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "歡迎來到 VoCare", exact: true })).toBeVisible();
  await page.evaluate(async () => {
    await Promise.all([
      document.fonts.load('650 16px "Source Han Sans TW"', "歡迎來到 VoCare"),
      document.fonts.load('825 54px "Source Han Serif TW"', "今天過得好嗎？"),
    ]);
    await document.fonts.ready;
  });
  const loginHeading = await styleOf(page.getByRole("heading", { name: "歡迎來到 VoCare", exact: true }));
  const loginButton = await styleOf(page.getByRole("button", { name: "登入", exact: true }));
  expect(loginHeading.family).toContain("Source Han Sans TW");
  expect(loginButton.family).toContain("Source Han Sans TW");
  expect(loginHeading.weight).toBe("825");
  expect(loginButton.weight).toBe("750");

  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();

  const today = page.locator("#today-overview-title");
  await expect(today).toBeVisible();
  const todayDesktop = await styleOf(today);
  // 11-30: every senior and family page title uses the 家屬照護中心 type — sans, clamp(2rem, 2.6vw, 2.5rem).
  expect(todayDesktop.family).toContain("Source Han Sans TW");
  expect(todayDesktop.size).toBeCloseTo(37.44, 1);
  const sansSamples = await page.evaluate(() =>
    [".sidebar nav button", "#today-health-title", ".today-health-card small"].map((selector) => {
      const style = getComputedStyle(document.querySelector(selector)!);
      return { family: style.fontFamily, weight: style.fontWeight };
    }),
  );
  expect(sansSamples).toHaveLength(3);
  for (const sample of sansSamples) expect(sample.family).toContain("Source Han Sans TW");
  expect(sansSamples.map(sample => sample.weight)).toEqual(["750", "825", "650"]);

  const standardTitles = [
    "家人聯絡",
    "回憶時光",
    "行程與提醒",
    "安全與求助",
    "機器人與裝置",
    "設定與隱私",
  ];
  const desktopSizes: number[] = [];
  for (const title of standardTitles) {
    await page.getByRole("button", { name: title, exact: true }).click();
    const heading = page.getByRole("heading", { name: title, exact: true }).first();
    await expect(heading).toBeVisible();
    const style = await styleOf(heading);
    expect(style.family, title).toContain("Source Han Sans TW");
    expect(style.weight, title).toBe("825");
    desktopSizes.push(style.size);
  }
  expect(Math.max(...desktopSizes) - Math.min(...desktopSizes)).toBeLessThan(0.1);
  expect(desktopSizes[0]).toBeCloseTo(37.44, 1);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "今日總覽", exact: true }).click();
  const todayMobile = await styleOf(page.locator("#today-overview-title"));
  expect(todayMobile.family).toContain("Source Han Sans TW");
  expect(todayMobile.size).toBeCloseTo(32, 1);

  const mobileSizes: number[] = [];
  for (const title of standardTitles) {
    await page.getByRole("button", { name: title, exact: true }).evaluate((button) => (button as HTMLButtonElement).click());
    const heading = page.getByRole("heading", { name: title, exact: true }).first();
    await expect(heading).toBeVisible();
    const style = await styleOf(heading);
    mobileSizes.push(style.size);
    const bounds = await heading.boundingBox();
    expect(bounds, title).not.toBeNull();
    expect(bounds!.x, title).toBeGreaterThanOrEqual(0);
    expect(bounds!.x + bounds!.width, title).toBeLessThanOrEqual(390.5);
  }
  expect(Math.max(...mobileSizes) - Math.min(...mobileSizes)).toBeLessThan(0.1);
  expect(mobileSizes[0]).toBeCloseTo(32, 1);

  await page.evaluate(() => { document.documentElement.style.fontSize = "200%"; });
  for (const title of standardTitles) {
    await page.getByRole("button", { name: title, exact: true }).evaluate((button) => (button as HTMLButtonElement).click());
    const heading = page.getByRole("heading", { name: title, exact: true }).first();
    await expect(heading).toBeVisible();
    const fitsViewport = await heading.evaluate((element) => {
      const box = element.getBoundingClientRect();
      return box.left >= -0.5 && box.right <= document.documentElement.clientWidth + 0.5
        && document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1;
    });
    expect(fitsViewport, `${title} at 390px and 200% text`).toBe(true);
  }

  await login(family.page, family);
  const familyPortalHeading = family.page.getByRole("heading", { name: "家屬照護中心", exact: true });
  await expect(familyPortalHeading).toBeVisible();
  const familyPortalStyle = await styleOf(familyPortalHeading);
  expect(familyPortalStyle.family).toContain("Source Han Sans TW");
  expect(familyPortalStyle.weight).toBe("825");
  await family.page.getByRole("button", { name: "回憶時光", exact: true }).click();
  const familyMemoryStyle = await styleOf(family.page.getByRole("heading", { name: "回憶時光", exact: true }));
  expect(familyMemoryStyle.family).toContain("Source Han Sans TW");
});

test("typography: standard senior page headings align with the schedule section", async ({ world }) => {
  const senior = await world.account();
  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();

  const titles = [
    "家人聯絡",
    "回憶時光",
    "行程與提醒",
    "安全與求助",
    "機器人與裝置",
    "設定與隱私",
  ];
  const viewports = [
    { name: "1536x1024", width: 1536, height: 1024, textScale: 1, tolerance: 2 },
    { name: "1440x900", width: 1440, height: 900, textScale: 1, tolerance: 2 },
    { name: "390x844", width: 390, height: 844, textScale: 1, tolerance: 4 },
    { name: "390x844 at 200% text", width: 390, height: 844, textScale: 2, tolerance: 4 },
  ];

  for (const viewport of viewports) {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await page.evaluate((textScale) => {
      document.documentElement.style.fontSize = textScale === 1 ? "" : `${textScale * 100}%`;
      window.scrollTo(0, 0);
    }, viewport.textScale);

    const positions = new Map<string, { x: number; y: number }>();
    for (const title of titles) {
      await page.getByRole("button", { name: title, exact: true }).evaluate((button) => (button as HTMLButtonElement).click());
      const heading = page.getByRole("heading", { name: title, exact: true }).first();
      await expect(heading).toBeVisible();
      await page.evaluate(() => window.scrollTo(0, 0));
      await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
      const bounds = await heading.boundingBox();
      const headingBlock = await heading.locator("xpath=ancestor::*[contains(concat(' ', normalize-space(@class), ' '), ' senior-page-heading ')][1]").boundingBox();
      expect(bounds, `${title} bounds at ${viewport.name}`).not.toBeNull();
      expect(headingBlock, `${title} heading block at ${viewport.name}`).not.toBeNull();
      expect(bounds!.x, `${title} left edge at ${viewport.name}`).toBeGreaterThanOrEqual(0);
      expect(bounds!.x + bounds!.width, `${title} right edge at ${viewport.name}`).toBeLessThanOrEqual(viewport.width + .5);
      // Some pages place a date or kicker above the title. Compare the shared
      // header's top edge so those labels can keep their own line height.
      positions.set(title, { x: bounds!.x, y: headingBlock!.y });
    }

    const reference = positions.get("行程與提醒")!;
    for (const title of titles.filter((item) => item !== "行程與提醒")) {
      const position = positions.get(title)!;
      expect(Math.abs(position.x - reference.x), `${title} X vs schedule at ${viewport.name}`).toBeLessThanOrEqual(viewport.tolerance);
      expect(Math.abs(position.y - reference.y), `${title} header Y vs schedule at ${viewport.name}`).toBeLessThanOrEqual(viewport.tolerance);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1), `no horizontal overflow at ${viewport.name}`).toBe(true);
  }
});

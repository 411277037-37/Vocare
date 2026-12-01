import { test, expect, login } from "./fixtures";

type Geometry = {
  sidebar: DOMRect;
  frame: DOMRect;
  title: DOMRect;
  headingTop: number;
  titleInset: number;
  sidebarFrameGap: number;
  hasHorizontalOverflow: boolean;
};

test("senior layout: sidebar offset and expanded memory frame preserve title alignment", async ({ world }) => {
  const senior = await world.account();
  const page = senior.page;
  await login(page, senior);
  await page.getByRole("button", { name: "更多功能", exact: true }).click();

  const cases = [
    { name: "1536x1024", width: 1536, height: 1024, textScale: 1 },
    { name: "1440x900", width: 1440, height: 900, textScale: 1 },
    { name: "390x844", width: 390, height: 844, textScale: 1 },
    { name: "390x844-200", width: 390, height: 844, textScale: 2 },
  ];

  for (const item of cases) {
    await page.setViewportSize({ width: item.width, height: item.height });
    await page.evaluate((scale) => {
      document.documentElement.style.fontSize = scale === 1 ? "" : `${scale * 100}%`;
      window.scrollTo(0, 0);
    }, item.textScale);
    await page.getByRole("button", { name: "回憶時光", exact: true }).evaluate((button) => (button as HTMLButtonElement).click());
    await expect(page.locator("#memory-title")).toBeVisible();
    await page.evaluate(() => window.scrollTo(0, 0));
    const geometry = await page.evaluate<Geometry>(() => {
      const rect = (selector: string) => document.querySelector(selector)!.getBoundingClientRect().toJSON();
      const sidebar = rect(".senior-dashboard > .sidebar");
      const frame = rect(".memory-moments");
      const title = rect("#memory-title");
      return {
        sidebar,
        frame,
        title,
        headingTop: rect(".memory-topbar.senior-page-heading").top,
        titleInset: title.left - frame.left,
        sidebarFrameGap: frame.left - sidebar.right,
        hasHorizontalOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      };
    });

    expect(geometry.hasHorizontalOverflow, `horizontal overflow at ${item.name}`).toBe(false);
    if (item.width > 920) {
      expect(geometry.sidebar.left, `sidebar left at ${item.name}`).toBeGreaterThanOrEqual(52);
      expect(geometry.sidebar.left, `sidebar left at ${item.name}`).toBeLessThanOrEqual(56);
      expect(geometry.frame.width, `memory frame width at ${item.name}`).toBeGreaterThan(item.width === 1536 ? 1105 : 1025);
      expect(geometry.titleInset, `memory title inset at ${item.name}`).toBeGreaterThanOrEqual(24);
      expect(geometry.titleInset, `memory title inset at ${item.name}`).toBeLessThanOrEqual(32);
      expect(geometry.sidebarFrameGap, `sidebar-to-memory gap at ${item.name}`).toBeGreaterThanOrEqual(24);
      expect(geometry.frame.right, `memory frame right at ${item.name}`).toBeLessThanOrEqual(item.width);

      await page.getByRole("button", { name: "行程與提醒", exact: true }).evaluate((button) => (button as HTMLButtonElement).click());
      const scheduleTitle = await page.locator("#schedule-care-title").boundingBox();
      const scheduleHeading = await page.locator(".schedule-care-hero.senior-page-heading").boundingBox();
      expect(scheduleTitle, `schedule title bounds at ${item.name}`).not.toBeNull();
      expect(scheduleHeading, `schedule heading bounds at ${item.name}`).not.toBeNull();
      expect(Math.abs(geometry.title.left - scheduleTitle!.x), `memory title X alignment at ${item.name}`).toBeLessThanOrEqual(2);
      expect(Math.abs(geometry.headingTop - scheduleHeading!.y), `memory heading Y alignment at ${item.name}`).toBeLessThanOrEqual(2);
    } else {
      expect(geometry.sidebar.left, `mobile sidebar remains flush at ${item.name}`).toBe(0);
      expect(geometry.frame.left, `mobile memory frame left at ${item.name}`).toBeGreaterThanOrEqual(0);
      expect(geometry.frame.right, `mobile memory frame right at ${item.name}`).toBeLessThanOrEqual(item.width);
    }
  }
});

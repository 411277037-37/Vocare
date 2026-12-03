import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const developmentPreviewMeta =
  /<meta(?=[^>]*\bname=["']codex-preview["'])(?=[^>]*\bcontent=["']development["'])[^>]*>/i;

test("renders development preview metadata", async () => {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}`);
  const { default: worker } = await import(workerUrl.href);

  const response = await worker.fetch(
    new Request("http://localhost/", {
      headers: { accept: "text/html" },
    }),
    {
      ASSETS: {
        fetch: async () => new Response("Not found", { status: 404 }),
      },
    },
    {
      waitUntil() {},
      passThroughOnException() {},
    },
  );

  assert.equal(response.status, 200);
  assert.match(
    response.headers.get("content-type") ?? "",
    /^text\/html\b/i,
  );
  assert.match(await response.text(), developmentPreviewMeta);
});

test("medication and reminder status comes from backend APIs", async () => {
  const pageSource = await readFile(
    new URL("../app/page.tsx", import.meta.url),
    "utf8",
  );
  const apiSource = await readFile(
    new URL("../app/vocare-api.ts", import.meta.url),
    "utf8",
  );

  assert.doesNotMatch(pageSource, /const initialReminders/);
  assert.doesNotMatch(pageSource, /name: "血壓藥"/);
  assert.doesNotMatch(pageSource, /name: "維生素 D"/);
  assert.match(apiSource, /reminderNotifications:/);
  assert.match(apiSource, /updateReminderNotification:/);
  assert.match(pageSource, /medicationSchedule\.flatMap/);
  assert.match(apiSource, /updateMedication:/);
  assert.match(apiSource, /`\/medications\/\$\{medicationId\}`/);
  assert.match(pageSource, /setMedicationPlans\(backendMedications\.filter\(plan => plan\.active\)\)/);
  assert.match(pageSource, /過去已服用、略過與漏服紀錄會保留/);
});

test("permissions and access records come from backend APIs", async () => {
  const pageSource = await readFile(
    new URL("../app/page.tsx", import.meta.url),
    "utf8",
  );
  const familyHealthSource = await readFile(
    new URL("../app/family-health-center.tsx", import.meta.url),
    "utf8",
  );
  const apiSource = await readFile(
    new URL("../app/vocare-api.ts", import.meta.url),
    "utf8",
  );

  assert.match(apiSource, /familyLink:/);
  assert.match(apiSource, /updateFamilyLink:/);
  assert.match(apiSource, /accessLogs:/);
  assert.match(apiSource, /weeklyTrend:/);
  assert.match(pageSource, /permissions\.can_view_health/);
  assert.match(pageSource, /<FamilyHealthCenter/);
  assert.match(pageSource, /weeklyTrend=\{weeklyTrend\}/);
  assert.match(familyHealthSource, /<FamilyCareAnalytics trend=\{weeklyTrend\}/);
  const analyticsSource = await readFile(new URL("../app/family-care-analytics.tsx", import.meta.url), "utf8");
  assert.match(analyticsSource, /trend\.days\.map/);
  assert.match(pageSource, /尚無飲水紀錄/);
  assert.match(pageSource, /setMedicines\(/);
  assert.doesNotMatch(pageSource, /小美查看今日摘要/);
  assert.doesNotMatch(pageSource, /系統新增安全事件紀錄/);
  assert.doesNotMatch(pageSource, /今天 12:31・家屬端/);
  assert.doesNotMatch(pageSource, /const initialWeeklyTrend/);
});

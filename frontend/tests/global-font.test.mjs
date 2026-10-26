import assert from "node:assert/strict";
import { readFile, readdir, stat } from "node:fs/promises";
import test from "node:test";

const serifFontPath = new URL("../public/fonts/source-han-serif/SourceHanSerifTW-VF.woff2", import.meta.url);
const serifLicensePath = new URL("../public/fonts/source-han-serif/LICENSE.txt", import.meta.url);
const sansFontPath = new URL("../public/fonts/source-han-sans/SourceHanSansTW-VF.woff2", import.meta.url);
const sansLicensePath = new URL("../public/fonts/source-han-sans/LICENSE.txt", import.meta.url);
const globalsPath = new URL("../app/globals.css", import.meta.url);
const layoutPath = new URL("../app/layout.tsx", import.meta.url);
const pagePath = new URL("../app/page.tsx", import.meta.url);
const familyPath = new URL("../app/family-messaging.tsx", import.meta.url);
const memoryPath = new URL("../app/memory-moments.tsx", import.meta.url);
const stylesPath = new URL("../app/", import.meta.url);

test("ships the official Taiwan Source Han Sans and Serif variable webfonts", async () => {
  const [serifFont, serifStats, serifLicense, sansFont, sansStats, sansLicense, globals, layout] = await Promise.all([
    readFile(serifFontPath),
    stat(serifFontPath),
    readFile(serifLicensePath, "utf8"),
    readFile(sansFontPath),
    stat(sansFontPath),
    readFile(sansLicensePath, "utf8"),
    readFile(globalsPath, "utf8"),
    readFile(layoutPath, "utf8"),
  ]);

  assert.equal(serifFont.subarray(0, 4).toString("ascii"), "wOF2");
  assert.equal(serifStats.size, 7_234_064);
  assert.equal(sansFont.subarray(0, 4).toString("ascii"), "wOF2");
  assert.equal(sansStats.size, 5_396_172);
  assert.match(serifLicense, /SIL OPEN FONT LICENSE Version 1\.1/);
  assert.match(sansLicense, /SIL OPEN FONT LICENSE Version 1\.1/);
  assert.match(globals, /@font-face\s*\{[\s\S]*font-family: "Source Han Serif TW";[\s\S]*font-weight: 250 900;[\s\S]*font-display: swap;/);
  assert.match(globals, /@font-face\s*\{[\s\S]*font-family: "Source Han Sans TW";[\s\S]*font-weight: 250 900;[\s\S]*font-display: swap;/);
  assert.match(globals, /--font-vocare:\s*var\(--font-vocare-sans\);/);
  assert.match(globals, /html \{ font-family: var\(--font-vocare\); \}/);
  assert.match(globals, /body \{ font-family: inherit; font-weight: var\(--font-weight-body\);/);
  assert.match(globals, /button, input, textarea, select \{ font: inherit;/);
  assert.doesNotMatch(layout, /next\/font|Geist/);
  assert.match(layout, /<html lang="zh-Hant-TW">/);
});

test("keeps only the seven senior page titles on the shared serif title scale", async () => {
  const [globals, page, family, memory] = await Promise.all([
    readFile(globalsPath, "utf8"),
    readFile(pagePath, "utf8"),
    readFile(familyPath, "utf8"),
    readFile(memoryPath, "utf8"),
  ]);

  assert.match(globals, /--font-size-senior-page-title:\s*clamp\(2\.15rem, 4vw, 3\.4rem\);/);
  assert.match(globals, /\.senior-page-title \{ font-family: var\(--font-vocare-serif\); \}/);
  assert.match(globals, /h1\.senior-page-title\.senior-page-title-standard \{ font-size: var\(--font-size-senior-page-title\); \}/);
  assert.match(page, /id="today-overview-title" className="senior-page-title"/);
  assert.doesNotMatch(page, /id="today-overview-title" className="[^"]*senior-page-title-standard/);

  const standardTitles = [
    [family, "家人聯絡"],
    [page, "行程與提醒"],
    [page, "機器人與裝置"],
    [page, "設定與隱私"],
  ];
  for (const [source, title] of standardTitles) {
    assert.match(source, new RegExp(`senior-page-title senior-page-title-standard[^>]*>${title}<`));
  }
  assert.match(memory, /viewerRole === "senior" \? "senior-page-title senior-page-title-standard" : undefined/);
  assert.match(page, /id="safety-page-title" className="senior-page-title senior-page-title-standard"/);
  assert.match(page, /title: "安全與求助"/);
});

test("uses the shared readability scale instead of scattered numeric overrides", async () => {
  const entries = await readdir(stylesPath);
  const styles = (await Promise.all(
    entries.filter((entry) => entry.endsWith(".css")).map((entry) => readFile(new URL(entry, stylesPath), "utf8")),
  )).join("\n");
  const smallSizes = [...styles.matchAll(/font-size:\s*\.(\d+)rem/g)]
    .map((match) => Number(`0.${match[1]}`))
    .filter((size) => size < 0.8);

  assert.match(styles, /--font-weight-body:\s*650;/);
  assert.match(styles, /--font-weight-action:\s*750;/);
  assert.match(styles, /--font-weight-title:\s*825;/);
  assert.match(styles, /--font-size-helper:\s*\.8rem;/);
  assert.doesNotMatch(styles, /font-weight:\s*(?:720|750|800|820|850|880|900|950);/);
  assert.deepEqual(smallSizes, [0.55]);
  assert.match(styles, /:where\(h1,\s*h2,\s*h3\) \{ font-weight: var\(--font-weight-title\); \}/);
  assert.match(styles, /button,\s*summary \{ font-weight:\s*var\(--font-weight-action\); \}/);
  assert.match(styles, /small \{ min-width:\s*0; font-size:\s*max\(var\(--font-size-helper\),\s*\.8em\); font-weight:\s*var\(--font-weight-body\);/);
  assert.match(styles, /code, pre, kbd, samp \{ font-family: ui-monospace,/);
});

import assert from "node:assert/strict";
import { readFile, stat } from "node:fs/promises";
import test from "node:test";

const fontPath = new URL("../public/fonts/source-han-serif/SourceHanSerifTW-VF.woff2", import.meta.url);
const licensePath = new URL("../public/fonts/source-han-serif/LICENSE.txt", import.meta.url);
const globalsPath = new URL("../app/globals.css", import.meta.url);
const layoutPath = new URL("../app/layout.tsx", import.meta.url);

test("ships and globally applies the Source Han Serif Taiwan webfont", async () => {
  const [font, fontStats, license, globals, layout] = await Promise.all([
    readFile(fontPath),
    stat(fontPath),
    readFile(licensePath, "utf8"),
    readFile(globalsPath, "utf8"),
    readFile(layoutPath, "utf8"),
  ]);

  assert.equal(font.subarray(0, 4).toString("ascii"), "wOF2");
  assert.equal(fontStats.size, 7_234_064);
  assert.match(license, /SIL OPEN FONT LICENSE Version 1\.1/);
  assert.match(globals, /@font-face\s*\{[\s\S]*font-family: "Source Han Serif TW";[\s\S]*font-weight: 250 900;[\s\S]*font-display: swap;/);
  assert.match(globals, /html \{ font-family: var\(--font-vocare\); \}/);
  assert.match(globals, /button, input, textarea, select \{ font: inherit;/);
  assert.doesNotMatch(layout, /next\/font|Geist/);
  assert.match(layout, /<html lang="zh-Hant-TW">/);
});

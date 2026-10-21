import assert from "node:assert/strict";
import { readFile, readdir, stat } from "node:fs/promises";
import test from "node:test";

const fontPath = new URL("../public/fonts/source-han-serif/SourceHanSerifTW-VF.woff2", import.meta.url);
const licensePath = new URL("../public/fonts/source-han-serif/LICENSE.txt", import.meta.url);
const globalsPath = new URL("../app/globals.css", import.meta.url);
const layoutPath = new URL("../app/layout.tsx", import.meta.url);
const stylesPath = new URL("../app/", import.meta.url);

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
  assert.match(globals, /--font-weight-body:\s*650;/);
  assert.match(globals, /--font-weight-action:\s*750;/);
  assert.match(globals, /--font-weight-title:\s*825;/);
  assert.match(globals, /--font-size-helper:\s*\.8rem;/);
  assert.match(globals, /body \{ font-family: inherit; font-weight: var\(--font-weight-body\);/);
  assert.match(globals, /button, input, textarea, select \{ font: inherit;/);
  assert.doesNotMatch(layout, /next\/font|Geist/);
  assert.match(layout, /<html lang="zh-Hant-TW">/);
});

test("uses the shared readability scale instead of scattered numeric overrides", async () => {
  const entries = await readdir(stylesPath);
  const styles = (await Promise.all(
    entries.filter((entry) => entry.endsWith(".css")).map((entry) => readFile(new URL(entry, stylesPath), "utf8")),
  )).join("\n");
  const smallSizes = [...styles.matchAll(/font-size:\s*\.(\d+)rem/g)]
    .map((match) => Number(`0.${match[1]}`))
    .filter((size) => size < 0.8);

  assert.doesNotMatch(styles, /font-weight:\s*(?:720|750|800|820|850|880|900|950);/);
  assert.deepEqual(smallSizes, [0.55]);
  assert.match(styles, /:where\(h1,\s*h2,\s*h3\) \{ font-weight: var\(--font-weight-title\); \}/);
  assert.match(styles, /button,\s*summary \{ font-weight:\s*var\(--font-weight-action\); \}/);
  assert.match(styles, /small \{ min-width:\s*0; font-size:\s*max\(var\(--font-size-helper\),\s*\.8em\); font-weight:\s*var\(--font-weight-body\);/);
});

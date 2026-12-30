import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/desktop.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
});
const { findYoutubeUrls } = await import("data:text/javascript," + encodeURIComponent(outputText));

test("bare IDs require manual input and survive a second parsing pass", () => {
  const id = "12345678901";
  assert.deepEqual(findYoutubeUrls(id), []);
  const manual = findYoutubeUrls(id, { allowBareId: true });
  assert.deepEqual(manual, ["https://youtu.be/" + id]);
  assert.deepEqual(findYoutubeUrls(manual.join("\n")), manual);
});

test("playlist and video links can be pasted together with Chinese punctuation", () => {
  const playlist = "https://www.youtube.com/playlist?list=PL123";
  const video = "https://youtube.com/watch?v=12345678901";
  assert.deepEqual(findYoutubeUrls(`${playlist}，${video}。${video}`), [playlist, video]);
});

test("batches are limited to twenty unique links", () => {
  const urls = Array.from({ length: 22 }, (_, i) => "https://youtu.be/" + String(i).padStart(11, "0"));
  assert.deepEqual(findYoutubeUrls(urls.join("\n")), urls.slice(0, 20));
});

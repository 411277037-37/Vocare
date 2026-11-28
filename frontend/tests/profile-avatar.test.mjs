import test from "node:test";
import assert from "node:assert/strict";
import { Window } from "happy-dom";
import { clientModuleUrl } from "./client-modules.mjs";

const window = new Window();
Object.assign(globalThis, {
  window,
  document: window.document,
  HTMLElement: window.HTMLElement,
  Node: window.Node,
  File: window.File,
  CustomEvent: window.CustomEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { act, createElement } = await import("react");
const { createRoot } = await import("react-dom/client");
const { ProfileAvatar, ProfileAvatarEditor } = await import(await clientModuleUrl("../app/profile-avatar.tsx"));

const session = { role: "senior", profileId: 3, accessToken: "synthetic-token" };
let root, host, calls, hasAvatar, storedBlob, failUpload, created, revoked, cropDraws;

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
}
async function click(text, container = host) {
  const button = [...container.querySelectorAll("button")].find(item => item.textContent.includes(text));
  assert.ok(button, text);
  await act(async () => button.click());
}

async function choose(file) {
  const input = host.querySelector('input[type="file"]');
  Object.defineProperty(input, "files", { configurable: true, value: [file] });
  await act(async () => input.dispatchEvent(new window.Event("change", { bubbles: true })));
}

async function loadPreview() {
  const crop = document.querySelector(".profile-avatar-crop");
  assert.ok(crop);
  const preview = crop.querySelector("img");
  Object.defineProperties(preview, {
    naturalWidth: { value: 600 },
    naturalHeight: { value: 1200 },
  });
  await act(async () => preview.dispatchEvent(new window.Event("load")));
  return crop;
}

test.beforeEach(() => {
  calls = [];
  hasAvatar = false;
  storedBlob = null;
  failUpload = false;
  created = [];
  revoked = [];
  cropDraws = [];
  window.HTMLCanvasElement.prototype.getContext = () => ({ drawImage: (...args) => cropDraws.push(args.slice(1)) });
  window.HTMLCanvasElement.prototype.toBlob = function (callback, type) {
    callback(new Blob(["cropped image"], { type }));
  };
  URL.createObjectURL = blob => {
    const value = `blob:avatar-${created.length + 1}`;
    created.push({ value, blob });
    return value;
  };
  URL.revokeObjectURL = value => revoked.push(value);
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), options });
    if (String(url).endsWith("/me/avatar/image")) {
      return hasAvatar && storedBlob
        ? new Response(storedBlob, { headers: { "Content-Type": storedBlob.type } })
        : Response.json({ detail: "尚未設定頭貼" }, { status: 404 });
    }
    if (String(url).endsWith("/me/avatar") && options.method === "PUT") {
      if (failUpload) return Response.json({ detail: "頭貼暫時無法儲存" }, { status: 503 });
      storedBlob = options.body;
      hasAvatar = true;
      return Response.json({ has_avatar: true, updated_at: "2026-10-19T01:00:00Z" });
    }
    if (String(url).endsWith("/me/avatar") && options.method === "DELETE") {
      hasAvatar = false;
      storedBlob = null;
      return new Response(null, { status: 204 });
    }
    if (String(url).endsWith("/me/avatar")) {
      return Response.json({ has_avatar: hasAvatar, updated_at: hasAvatar ? "2026-10-19T01:00:00Z" : null });
    }
    if (String(url).includes("/family-avatars/8/image")) {
      return new Response(new Blob(["family-image"], { type: "image/png" }), { headers: { "Content-Type": "image/png" } });
    }
    return Response.json({ detail: "not found" }, { status: 404 });
  };
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

test.afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  await window.happyDOM.abort();
});

test("editor uploads, reloads and removes the authenticated user's real avatar", async () => {
  await act(async () => root.render(createElement(ProfileAvatarEditor, { session, name: "林奶奶" })));
  assert.equal(calls.length, 0);
  await click("我的頭貼");
  await settle();
  assert.match(host.textContent, /支援 JPEG、PNG、WebP，最大 8 MiB/);
  const maxSize = 8 * 1024 * 1024;
  const oversized = new File([new Uint8Array(maxSize + 1)], "oversized.png", { type: "image/png" });
  await choose(oversized);
  assert.match(host.textContent, /頭貼圖片不可超過 8 MiB/);
  assert.equal(calls.some(call => call.options.method === "PUT"), false);
  const file = new File([new Uint8Array(maxSize)], "avatar.png", { type: "image/png" });
  await choose(file);
  const crop = await loadPreview();
  assert.equal(crop.querySelector('input[type="range"]'), null);
  assert.equal(calls.some(call => call.options.method === "PUT"), false);
  await click("取消", crop);
  assert.equal(document.querySelector(".profile-avatar-crop"), null);
  assert.equal(calls.some(call => call.options.method === "PUT"), false);
  await choose(file);
  await click("儲存頭像", await loadPreview());
  await settle();
  assert.doesNotMatch(host.textContent, /頭貼已更新/);
  assert.equal(calls.filter(call => call.options.method === "PUT").length, 1);
  const upload = calls.find(call => call.options.method === "PUT").options.body;
  assert.equal(upload.type, "image/png");
  assert.equal(await upload.text(), "cropped image");
  assert.deepEqual(cropDraws, [[30, 330, 540, 540, 0, 0, 512, 512]]);
  assert.ok(host.querySelector(".profile-avatar img"));
  await click("移除照片");
  await settle();
  assert.match(host.textContent, /已移除頭貼/);
  assert.equal(calls.filter(call => call.options.method === "DELETE").length, 1);
  assert.equal(host.querySelector(".profile-avatar img"), null);
  assert.ok(revoked.length >= 1);
});

test("failed replacement preserves the current avatar and reports the server error", async () => {
  hasAvatar = true;
  storedBlob = new Blob(["old"], { type: "image/png" });
  await act(async () => root.render(createElement(ProfileAvatarEditor, { session, name: "林奶奶" })));
  await click("我的頭貼");
  await settle();
  assert.ok(host.querySelector(".profile-avatar img"));
  failUpload = true;
  const file = new File(["replacement"], "replacement.webp", { type: "image/webp" });
  await choose(file);
  const crop = await loadPreview();
  await click("儲存頭像", crop);
  await settle();
  assert.match(crop.textContent, /頭貼暫時無法儲存/);
  assert.ok(crop.querySelector("img"));
  assert.ok(host.querySelector(".profile-avatar img"));
});

test("authorized family image uses a private blob URL and stale identity cleanup revokes it", async () => {
  await act(async () => root.render(createElement(ProfileAvatar, {
    session,
    name: "王小明",
    source: { kind: "family", seniorId: 3, familyMemberId: 8 },
    hasAvatar: true,
    decorative: false,
  })));
  await settle();
  assert.equal(calls.filter(call => call.url.includes("/seniors/3/family-avatars/8/image")).length, 1);
  assert.equal(host.querySelector("img").getAttribute("alt"), "王小明的頭貼");
  await act(async () => root.render(createElement(ProfileAvatar, {
    session: { ...session, profileId: 4 },
    name: "新帳號",
    source: { kind: "self" },
    hasAvatar: false,
  })));
  assert.ok(revoked.includes("blob:avatar-1"));
  assert.equal(host.querySelector("img"), null);
  assert.match(host.textContent, /新/);
});

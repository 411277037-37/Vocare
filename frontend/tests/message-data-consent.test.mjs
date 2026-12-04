import assert from "node:assert/strict";
import test from "node:test";
import { Window } from "happy-dom";
import { clientModuleUrl } from "./client-modules.mjs";

const window = new Window({ url: "http://localhost/" });
Object.assign(globalThis, { window, document: window.document, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import("react");
const { createRoot } = await import("react-dom/client");
const { useMessageDataConsent } = await import(await clientModuleUrl("../app/message-data-consent.tsx"));
const session = { accessToken: "synthetic", profileId: 1, role: "senior" };

test("records only consented sent-message aggregates and excludes idle and blurred gaps", async () => {
  const host = document.createElement("div");
  const root = createRoot(host);
  const oldFetch = globalThis.fetch;
  const originalNow = Object.getOwnPropertyDescriptor(performance, "now");
  const flags = { history_retrieval: false, personalization_analysis: false, input_timing: false };
  let now = 0;
  let controller;
  let effective = false;
  Object.defineProperty(performance, "now", { configurable: true, value: () => now });
  globalThis.fetch = async (_url, options) => {
    const requested = options?.body && JSON.parse(options.body);
    if (requested?.input_timing !== undefined) effective = requested.input_timing;
    const state = { ...flags, input_timing: effective };
    return Response.json({ own: state, effective: state });
  };
  function Harness() {
    controller = useMessageDataConsent(session, 1, 3);
    return null;
  }
  function edit(at, inputType, method) {
    now = at;
    if (method === "keyboard") controller.editorEvents.onKeyDown?.();
    if (method === "paste") controller.editorEvents.onPaste?.();
    controller.observe({ currentTarget: { value: "虛構草稿" }, nativeEvent: { inputType } });
  }
  try {
    await act(async () => root.render(createElement(Harness)));
    edit(0, "insertText", "keyboard");
    assert.deepEqual(controller.snapshot(), {});
    await act(async () => controller.change("input_timing", true));
    edit(10, "insertText", "keyboard");
    edit(310, "insertText", "keyboard");
    edit(5000, "insertFromPaste", "paste");
    edit(5300, "insertFromDictation");
    controller.editorEvents.onBlur();
    edit(5600, "insertText", "keyboard");
    assert.equal(controller.snapshot().input_duration_ms, 600);
    assert.equal(controller.snapshot().input_method, "mixed");
    assert.deepEqual(Object.keys(controller.snapshot()).sort(), ["input_duration_ms", "input_method", "input_started_at"]);
    controller.reset();
    assert.deepEqual(controller.snapshot(), {});
    edit(6000, "insertFromDictation");
    assert.equal(controller.snapshot().input_method, "voice");
    await act(async () => controller.change("input_timing", false));
    assert.deepEqual(controller.snapshot(), {});
  } finally {
    await act(async () => root.unmount());
    globalThis.fetch = oldFetch;
    if (originalNow) Object.defineProperty(performance, "now", originalNow);
    else delete performance.now;
  }
});

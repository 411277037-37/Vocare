import assert from "node:assert/strict";
import test from "node:test";
import { Window } from "happy-dom";
import { clientModuleUrl } from "./client-modules.mjs";

const window = new Window({ url: "http://localhost:5173/" });
Object.assign(globalThis, {
  window,
  document: window.document,
  HTMLElement: window.HTMLElement,
  Node: window.Node,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { act, createElement } = await import("react");
const { createRoot } = await import("react-dom/client");
const {
  AgentMemoryDialog,
  classifyMemoryEntry,
  buildActiveMemorySummary,
} = await import(await clientModuleUrl("../app/agent-memory-dialog.tsx"));
const { default: Page } = await import(await clientModuleUrl("../app/page.tsx"));
const auth = await import(await clientModuleUrl("../app/auth-session.ts"));

const seniorSession = { accessToken: "senior-token", profileId: 3, role: "senior" };

function sampleEntries() {
  return [
    {
      id: 101,
      type: "fact",
      sensitive: "health",
      memory_category: "health",
      content: "使用者最近有點失眠",
      status: "active",
      source_kind: "user_statement",
      confirmation_status: "reported",
      observed_at: "2026-11-30T05:24:35+00:00",
      expires_at: "2026-12-30T05:24:35+00:00",
      updated_at: "2026-11-30T05:24:35+00:00",
      source_text: JSON.stringify({
        format: "memory_turns_v1",
        turns: [{ user_text: "我這幾天晚上都有點失眠", assistant_context: "AI 回覆不可顯示" }],
      }),
    },
    {
      id: 102,
      type: "fact",
      sensitive: "health",
      memory_category: "health",
      content: "使用者早上偶爾忘記吃血壓藥",
      status: "active",
      source_kind: "user_statement",
      confirmation_status: "user_confirmed",
      observed_at: "2026-11-29T01:10:00+00:00",
      expires_at: null,
      updated_at: "2026-11-29T01:10:00+00:00",
      source_text: "有時候早上忙起來會忘記吃血壓藥",
      first_source_text: "好像偶爾忘記吃藥",
    },
    {
      id: 103,
      type: "routine",
      sensitive: "none",
      memory_category: "core",
      content: "使用者每天早上六點半去公園散步",
      status: "active",
      source_kind: "user_statement",
      confirmation_status: "reported",
      observed_at: "2026-11-25T00:30:00+00:00",
      expires_at: null,
      updated_at: "2026-11-25T00:30:00+00:00",
      source_text: "我每天早上六點半都會去公園散步",
    },
    {
      id: 104,
      type: "relationship",
      sensitive: "family",
      memory_category: "core",
      content: "使用者的女兒雅萍住在台南",
      status: "active",
      source_kind: "user_confirmation",
      confirmation_status: "user_confirmed",
      observed_at: "2026-11-20T08:00:00+00:00",
      expires_at: null,
      updated_at: "2026-11-20T08:00:00+00:00",
      source_text: "對，女兒雅萍住在台南",
    },
    {
      id: 105,
      type: "preference",
      sensitive: "none",
      memory_category: "core",
      content: "使用者喜歡聽鄧麗君的老歌",
      status: "active",
      source_kind: "user_statement",
      confirmation_status: "reported",
      observed_at: "2026-11-18T03:00:00+00:00",
      expires_at: null,
      updated_at: "2026-11-18T03:00:00+00:00",
      source_text: "我一直都很喜歡聽鄧麗君的老歌",
    },
    {
      id: 106,
      type: "fact",
      sensitive: "health",
      memory_category: "health",
      content: "使用者上週覺得身體不舒服",
      status: "expired",
      source_kind: "user_statement",
      confirmation_status: "reported",
      observed_at: "2026-11-22T05:23:54+00:00",
      expires_at: "2026-11-29T05:23:54+00:00",
      updated_at: "2026-11-29T05:23:54+00:00",
      source_text: "今天覺得身體有點不舒服",
    },
    {
      id: 107,
      type: "routine",
      sensitive: "none",
      memory_category: "core",
      content: "使用者以前晚上九點散步",
      status: "superseded",
      source_kind: "user_statement",
      confirmation_status: "reported",
      observed_at: "2026-10-10T10:00:00+00:00",
      expires_at: null,
      updated_at: "2026-11-25T00:30:00+00:00",
      source_text: "我以前都晚上九點去散步",
    },
  ];
}

test("schema classification and active summary never invent categories or promote expired health items", () => {
  const entries = sampleEntries();
  assert.equal(classifyMemoryEntry(entries[0]), "health");
  assert.equal(classifyMemoryEntry(entries[1]), "medical");
  assert.equal(classifyMemoryEntry(entries[2]), "routine");
  assert.equal(classifyMemoryEntry(entries[3]), "relationship");
  assert.equal(classifyMemoryEntry(entries[4]), "preference");

  const summary = buildActiveMemorySummary(entries);
  assert.equal(summary.activeCount, 5);
  assert.equal(summary.historicalCount, 2);
  const allSummaryTexts = summary.groups.flatMap((group) => group.items.map((item) => item.content));
  assert.ok(!allSummaryTexts.includes("使用者上週覺得身體不舒服"));
  assert.ok(!allSummaryTexts.includes("使用者以前晚上九點散步"));
  const eventGroup = summary.groups.find((group) => group.id === "event");
  assert.equal(eventGroup.items.length, 0);
});

test("Personal Memory Center supports scroll lock, category cards, search, status filter, summary tab, source expansion, edit, pause and delete", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  document.body.style.overflow = "auto";
  const root = createRoot(host);

  let entries = sampleEntries();
  let enabled = true;
  let pendingCount = 2;
  const patches = [];
  let getCount = 0;
  let closed = 0;

  globalThis.fetch = async (url, options = {}) => {
    if (options.method === "PATCH") {
      const body = JSON.parse(options.body);
      patches.push(body);
      if (typeof body.enabled === "boolean") {
        enabled = body.enabled;
        if (!enabled) pendingCount = 0;
      }
      if (body.content !== undefined) {
        entries = entries.map((item) =>
          item.id === body.memory_id
            ? {
                ...item,
                content: body.content.trim(),
                source_kind: "user_edit",
                confirmation_status: "user_confirmed",
                updated_at: "2026-11-30T10:00:00+00:00",
              }
            : item,
        );
      }
      if (body.delete) {
        entries = entries.filter((item) => item.id !== body.memory_id);
        pendingCount = 0;
        if (body.pause_after_delete) enabled = false;
      }
      return Response.json({
        committed: true,
        pause_applied: Boolean(body.delete && body.pause_after_delete),
      });
    }
    getCount += 1;
    return Response.json({
      entries,
      total: entries.length,
      enabled,
      pending_count: pendingCount,
      offset: 0,
      limit: 50,
    });
  };

  try {
    await act(async () =>
      root.render(
        createElement(AgentMemoryDialog, {
          session: seniorSession,
          seniorId: 3,
          onClose: () => {
            closed += 1;
          },
        }),
      ),
    );

    // 1. Scroll lock + header + counts + privacy rules
    assert.equal(document.body.style.overflow, "hidden");
    assert.match(host.textContent, /VoCare 記得的事/);
    assert.match(host.textContent, /每一次陪伴，都讓 VoCare 更了解您的生活與需求。/);
    assert.match(host.textContent, /共 7 筆記憶/);
    assert.match(host.textContent, /2 輪對話等待整理/);
    assert.match(host.textContent, /您的記憶由您管理。家人僅能依照您的授權查看相關健康摘要。/);
    assert.match(host.textContent, /家屬不能查看完整私人對話/);

    // 2. Six category cards with truthful counts (生活事件 has 0, 健康與身體 has 2)
    const categoryCards = [...host.querySelectorAll(".memory-category-card")];
    assert.equal(categoryCards.length, 6);
    assert.match(categoryCards[0].textContent, /健康與身體/);
    assert.match(categoryCards[0].textContent, /2 筆/);
    assert.match(categoryCards[1].textContent, /用藥與醫療/);
    assert.match(categoryCards[1].textContent, /1 筆/);
    assert.match(categoryCards[5].textContent, /生活事件/);
    assert.match(categoryCards[5].textContent, /0 筆/);

    // Click 健康與身體 -> shows only the 2 health entries, then return to all
    await act(async () => categoryCards[0].click());
    assert.equal(host.querySelectorAll(".memory-item-card").length, 2);
    const resetBtn = [...host.querySelectorAll("button")].find((b) =>
      b.textContent.includes("返回全部記憶"),
    );
    assert.ok(resetBtn);
    await act(async () => resetBtn.click());
    assert.equal(host.querySelectorAll(".memory-item-card").length, 7);

    // 3. Status filter & Search filter & Reload
    const statusSelect = host.querySelector('select[aria-label="篩選記憶狀態"]');
    await act(async () => {
      statusSelect.value = "expired";
      statusSelect.dispatchEvent(new window.Event("change", { bubbles: true }));
    });
    assert.equal(host.querySelectorAll(".memory-item-card").length, 1);
    assert.match(host.querySelector(".memory-item-card").textContent, /已到期/);
    await act(async () => {
      statusSelect.value = "all";
      statusSelect.dispatchEvent(new window.Event("change", { bubbles: true }));
    });

    const searchInput = host.querySelector('input[aria-label="搜尋記憶內容"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set.call(
        searchInput,
        "鄧麗君",
      );
      searchInput.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    assert.equal(host.querySelectorAll(".memory-item-card").length, 1);
    assert.match(host.querySelector(".memory-item-card").textContent, /鄧麗君/);
    await act(async () =>
      host.querySelector('button[aria-label="清除搜尋文字"]').click(),
    );
    assert.equal(host.querySelectorAll(".memory-item-card").length, 7);

    const beforeReload = getCount;
    await act(async () =>
      [...host.querySelectorAll("button")].find((b) => b.textContent === "重新載入").click(),
    );
    assert.equal(getCount, beforeReload + 1);

    // 4. Source provenance disclosure inside card (shows user_text & first_source_text, hides AI reply)
    const firstCard = host.querySelector(".memory-item-card");
    const sourceDetails = firstCard.querySelector("details.memory-source-details");
    assert.ok(sourceDetails);
    assert.match(sourceDetails.textContent, /查看記憶來源/);
    assert.match(sourceDetails.textContent, /我這幾天晚上都有點失眠/);
    assert.doesNotMatch(sourceDetails.textContent, /AI 回覆不可顯示/);
    // Second card has distinct first_source_text
    assert.match(host.querySelectorAll(".memory-item-card")[1].textContent, /最初提及紀錄/);

    // 5. Summary tab shows only active memories, never expired/superseded
    await act(async () =>
      host.querySelector('#memory-tab-summary').click(),
    );
    const summaryPanel = host.querySelector("#memory-panel-summary");
    assert.match(summaryPanel.textContent, /共 5 筆/);
    assert.match(summaryPanel.textContent, /另有 2 筆已到期或已被更新的歷史紀錄/);
    assert.doesNotMatch(summaryPanel.textContent, /使用者上週覺得身體不舒服/);
    await act(async () =>
      host.querySelector('#memory-tab-records').click(),
    );

    // 6. Edit sub-modal: Escape closes sub-modal first, then Save commits PATCH & reloads
    const editButtons = () =>
      [...host.querySelectorAll(".memory-btn-edit")];
    await act(async () => editButtons()[0].click());
    assert.ok(host.querySelector('[aria-labelledby="memory-edit-title"]'));
    assert.match(host.textContent, /原本記憶內容/);
    await act(async () =>
      document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })),
    );
    assert.equal(host.querySelector('[aria-labelledby="memory-edit-title"]'), null);
    assert.equal(closed, 0);

    await act(async () => editButtons()[0].click());
    const textarea = host.querySelector('textarea[aria-label="修正記憶內容"]');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, "value").set.call(
        textarea,
        "使用者最近偶爾比較晚入睡",
      );
      textarea.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await act(async () =>
      [...host.querySelectorAll(".memory-submodal button")]
        .find((b) => b.textContent === "儲存")
        .click(),
    );
    assert.equal(patches.at(-1).content, "使用者最近偶爾比較晚入睡");
    assert.match(host.textContent, /使用者最近偶爾比較晚入睡/);
    assert.match(host.textContent, /本人在記憶管理修正/);

    // 7. Pause saving via Apple switch preserves existing memories without deleting them
    const toggleSwitch = host.querySelector('.memory-apple-switch input[type="checkbox"]');
    assert.equal(toggleSwitch.checked, true);
    await act(async () => toggleSwitch.click());
    assert.equal(patches.at(-1).enabled, false);
    assert.equal(toggleSwitch.checked, false);
    assert.equal(host.querySelectorAll(".memory-item-card").length, 7);
    assert.match(host.textContent, /既有記憶仍會保留，不會自動刪除/);

    // 8. Delete confirmation explains AI & family summary impacts and deletes via backend
    const deleteButtons = () => [...host.querySelectorAll(".memory-btn-delete")];
    await act(async () => deleteButtons()[0].click());
    const deleteModal = host.querySelector('[role="alertdialog"]');
    assert.ok(deleteModal);
    assert.match(deleteModal.textContent, /AI 個人化影響/);
    assert.match(deleteModal.textContent, /家屬可見摘要影響/);
    await act(async () =>
      [...deleteModal.querySelectorAll("button")].find((b) => b.textContent === "確定刪除").click(),
    );
    assert.equal(patches.at(-1).delete, true);
    assert.equal(host.querySelectorAll(".memory-item-card").length, 6);

    // 9. Close button invokes onClose, and unmount restores body scroll
    await act(async () =>
      host.querySelector('button[aria-label="關閉"]').click(),
    );
    assert.equal(closed, 1);
  } finally {
    await act(async () => root.unmount());
    assert.equal(document.body.style.overflow, "auto");
    host.remove();
  }
});

test("settings entry opens Personal Memory Center for senior only; family role never accesses raw personal memories", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  let currentRole = "senior";
  const requestedUrls = [];

  globalThis.fetch = async (input) => {
    const url = String(input);
    requestedUrls.push(url);
    if (url.endsWith("/auth/config")) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: "token" });
    if (url.endsWith("/auth/me")) {
      return Response.json({
        account_id: currentRole === "senior" ? 1 : 2,
        profile_id: currentRole === "senior" ? 3 : 8,
        role: currentRole,
        email: "user@example.com",
        name: currentRole === "senior" ? "測試長者" : "測試家屬",
        email_verified: true,
      });
    }
    if (url.endsWith("/seniors")) return Response.json([{ id: 3, name: "測試長者" }]);
    if (url.includes("/family-members?")) return Response.json([{ id: 8, name: "測試家屬" }]);
    if (url.includes("/family-links/")) return Response.json({ can_view_health: false });
    if (url.includes("/assistant/memories")) {
      return Response.json({
        entries: sampleEntries().slice(0, 1),
        total: 1,
        enabled: true,
        pending_count: 0,
        offset: 0,
        limit: 50,
      });
    }
    if (url.endsWith("/settings")) {
      return Response.json({
        senior_id: 3,
        height_cm: 170,
        weight_kg: 60,
        water_cup_ml: 200,
        camera_enabled: true,
        microphone_enabled: true,
        updated_at: "2026-11-30T00:00:00Z",
      });
    }
    if (/daily-summary|weekly-trend|device-status|apple-health/.test(url)) return Response.json(null);
    return Response.json([]);
  };

  const clickButton = async (label) => {
    const target = [...host.querySelectorAll("button")].find(
      (b) => b.getAttribute("aria-label") === label || b.textContent.includes(label),
    );
    assert.ok(target, `Missing button: ${label}`);
    await act(async () => target.click());
  };

  try {
    // Senior opens 設定與隱私 -> 查看個人記憶 -> modal opens without leaving settings page
    await auth.loginAccount("senior@example.com", "pw");
    await act(async () => root.render(createElement(Page)));
    await clickButton("更多功能");
    await clickButton("設定與隱私");
    await clickButton("查看個人記憶");
    assert.ok(host.querySelector('[aria-label="VoCare 記得的事"]'));
    await clickButton("關閉");
    assert.equal(host.querySelector('[aria-label="VoCare 記得的事"]'), null);
    assert.ok(host.querySelector(".settings-overview-page"));

    // Switch to unauthorized family member -> never shows 查看個人記憶 or calls /assistant/memories
    requestedUrls.length = 0;
    currentRole = "family";
    await act(async () => auth.loginAccount("family@example.com", "pw"));
    assert.equal(
      [...host.querySelectorAll("button")].some((b) => b.textContent.includes("查看個人記憶")),
      false,
    );
    assert.equal(
      requestedUrls.some((url) => url.includes("/assistant/memories")),
      false,
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

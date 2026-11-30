import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { KeyboardShortcutsModal } from "./KeyboardShortcutsModal";
import {
  PERSONAL_NOTES_STORAGE_KEY,
  readPersonalNote,
  renamePersonalTag,
  savePersonalNote,
} from "./personalNotes";
import { ReaderPersonalNoteCard } from "./ReaderPersonalNoteCard";
import {
  buildResearchDossierMarkdown,
  buildResearchSynthesisMarkdown,
  classifyResearchSessionTrust,
  researchTrustLabel,
} from "./researchExport";
import { clearSavedContentViews, readSavedContentViews, saveContentView } from "./savedViews";
import {
  buildStudySnapshotPartFilename,
  computeTextFingerprint,
  exportStudyWorkspaceSnapshotJson,
  exportStudyWorkspaceSnapshotParts,
  formatExportBatchTag,
  importStudyWorkspaceSnapshotJson,
  importStudyWorkspaceSnapshotPayloads,
  SnapshotImportFileError,
} from "./studyWorkspaceSnapshot";
import { UiLanguageProvider } from "./uiLanguage";
import {
  type AiResearchSession,
  formatPlainTextResearchBrief,
  WeeklyAiBriefPanel,
  WorkspaceAiResearchPanel,
  WorkspaceAiSettingsPanel,
} from "./WorkspaceAiWidgets";

function okJson(payload: unknown): Promise<Response> {
  return Promise.resolve(
    new Response(JSON.stringify(payload), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

describe("Codex PR #59 Remediation (P1-01..P1-04, P2-01..P2-09, P3-01)", () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem("yia.ui-language", "zh-CN");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it("P1-01 & P2-02: syncs cross-tab edits cleanly, never overwrites on untouched blur, protects concurrent drafts, and flushes on quick unmount", async () => {
    savePersonalNote("vidTab", { text: "Note A", tags: ["初始"] });

    render(
      <UiLanguageProvider>
        <div>
          <ReaderPersonalNoteCard videoId="vidTab" />
          <ReaderPersonalNoteCard videoId="vidTab" />
        </div>
      </UiLanguageProvider>,
    );

    const textareas = screen.getAllByLabelText("我的思考与批注内容") as HTMLTextAreaElement[];
    expect(textareas[0].value).toBe("Note A");
    expect(textareas[1].value).toBe("Note A");

    // Tab 1 writes and blurs -> Note B saved
    fireEvent.change(textareas[0], { target: { value: "Note B" } });
    fireEvent.blur(textareas[0]);
    expect(readPersonalNote("vidTab")?.text).toBe("Note B");

    // Simulate Tab 2 receiving Chrome cross-tab storage event
    fireEvent(
      window,
      new StorageEvent("storage", { key: PERSONAL_NOTES_STORAGE_KEY }),
    );
    expect(textareas[1].value).toBe("Note B");

    // Untouched focus + blur on Tab 2 must perform zero overwrite
    fireEvent.focus(textareas[1]);
    fireEvent.blur(textareas[1]);
    expect(readPersonalNote("vidTab")?.text).toBe("Note B");

    // Concurrent dirty draft on Tab 2 vs external save -> conflict banner instead of silent overwrite
    fireEvent.change(textareas[1], { target: { value: "Tab2 Concurrent Draft" } });
    expect(screen.getByText("正在保存…")).toBeTruthy();

    savePersonalNote("vidTab", { text: "Tab1 Remote Edit", tags: ["远端标签"] });
    fireEvent(
      window,
      new StorageEvent("storage", { key: PERSONAL_NOTES_STORAGE_KEY }),
    );
    expect(screen.getByRole("alert").textContent).toContain("检测到其他标签页已更新此笔记");

    fireEvent.blur(textareas[1]);
    expect(readPersonalNote("vidTab")?.text).toBe("Tab1 Remote Edit");

    fireEvent.click(screen.getByRole("button", { name: "合并并保留两边" }));
    const merged = readPersonalNote("vidTab");
    expect(merged?.text).toContain("Tab1 Remote Edit");
    expect(merged?.text).toContain("Tab2 Concurrent Draft");
    expect(merged?.tags).toContain("远端标签");

    // P2-02: Unmount inside 280ms debounce window flushes draft synchronously
    cleanup();
    localStorage.clear();
    localStorage.setItem("yia.ui-language", "zh-CN");
    const { unmount } = render(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vidQuickNav" />
      </UiLanguageProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "写笔记" }));
    const quickBox = screen.getByLabelText("我的思考与批注内容");
    fireEvent.change(quickBox, { target: { value: "Fast typed before unmount" } });
    expect(screen.getByText("正在保存…")).toBeTruthy();
    unmount();
    expect(readPersonalNote("vidQuickNav")?.text).toBe("Fast typed before unmount");
  });

  it("P1-02 & P1-03: round-trips 501-note v2 snapshots cleanly and blocks undated/malformed/equal-ts v1 overwrites", () => {
    for (let i = 1; i <= 501; i += 1) {
      savePersonalNote(`vid_${i}`, {
        text: `Short note #${i}`,
        tags: [i % 2 === 0 ? "偶数" : "奇数"],
      });
    }
    saveContentView({
      name: "501视图",
      searchQuery: "",
      providerFilter: "ALL",
      bucketFilter: "STARRED",
      topicFilter: "ALL",
      channelFilter: "ALL",
      tagFilter: "ALL",
    });

    const raw501 = exportStudyWorkspaceSnapshotJson();
    expect(raw501.length).toBeGreaterThan(40000);

    localStorage.clear();
    clearSavedContentViews();

    const restored = importStudyWorkspaceSnapshotJson(raw501);
    expect(restored.notesPersisted).toBe(true);
    expect(restored.importedNotes).toBe(501);
    expect(restored.totalNotes).toBe(501);
    expect(restored.importedViews).toBe(1);
    expect(readPersonalNote("vid_501")?.text).toBe("Short note #501");

    // P1-03: undated / malformed / identical-ts different-content v1 notes never overwrite newer local record
    localStorage.clear();
    localStorage.setItem(
      PERSONAL_NOTES_STORAGE_KEY,
      JSON.stringify({
        vidConflict: {
          text: "Current Newer Note",
          tags: ["核心", "本地"],
          updatedAt: "2026-11-27T12:00:00Z",
        },
      }),
    );

    const undatedV1 = JSON.stringify({
      version: 1,
      notes: {
        vidConflict: { text: "Old Undated Text", tags: [] },
        vidBrandNewUndated: { text: "Fresh undated import", tags: ["历史"] },
      },
    });
    const rUndated = importStudyWorkspaceSnapshotJson(undatedV1);
    expect(rUndated.noteConflicts).toBe(1);
    expect(readPersonalNote("vidConflict")?.text).toBe("Current Newer Note");
    expect(readPersonalNote("vidConflict")?.tags).toEqual(["核心", "本地"]);
    expect(readPersonalNote("vidBrandNewUndated")?.updatedAt).toBe(new Date(0).toISOString());

    const malformedV1 = JSON.stringify({
      version: 1,
      notes: {
        vidConflict: { text: "Broken TS", tags: [], updatedAt: "not-a-timestamp" },
      },
    });
    expect(importStudyWorkspaceSnapshotJson(malformedV1).noteConflicts).toBe(1);
    expect(readPersonalNote("vidConflict")?.text).toBe("Current Newer Note");

    const equalTsDiffV1 = JSON.stringify({
      version: 1,
      notes: {
        vidConflict: {
          text: "Different Text Same TS",
          tags: [],
          updatedAt: "2026-11-27T12:00:00Z",
        },
      },
    });
    expect(importStudyWorkspaceSnapshotJson(equalTsDiffV1).noteConflicts).toBe(1);
    expect(readPersonalNote("vidConflict")?.text).toBe("Current Newer Note");

    // Round 2 P1-03 counterexamples:
    // 1) All 6 permutations of (Jan 1 A, Mar 1 A, Feb 1 B) converge to Mar 1 A with tags intact
    const janA = JSON.stringify({
      version: 1,
      notes: { vidPerm: { text: "A", tags: ["core"], updatedAt: "2026-01-01T00:00:00Z" } },
    });
    const marA = JSON.stringify({
      version: 1,
      notes: { vidPerm: { text: "A", tags: ["core"], updatedAt: "2026-03-01T00:00:00Z" } },
    });
    const febB = JSON.stringify({
      version: 1,
      notes: { vidPerm: { text: "B", tags: ["core"], updatedAt: "2026-02-01T00:00:00Z" } },
    });
    const permutations = [
      [janA, marA, febB],
      [janA, febB, marA],
      [marA, janA, febB],
      [marA, febB, janA],
      [febB, janA, marA],
      [febB, marA, janA],
    ];
    for (const order of permutations) {
      localStorage.clear();
      for (const snap of order) {
        importStudyWorkspaceSnapshotJson(snap);
      }
      const settled = readPersonalNote("vidPerm");
      expect(settled?.text).toBe("A");
      expect(settled?.tags).toEqual(["core"]);
      expect(settled?.updatedAt).toBe("2026-03-01T00:00:00Z");
    }

    // 2) Invalid Gregorian calendar dates (2030-02-30, 2026-02-29 non-leap, 2026-04-31) never overwrite
    localStorage.clear();
    importStudyWorkspaceSnapshotJson(janA);
    for (const badIso of [
      "2030-02-30T00:00:00Z",
      "2026-02-29T00:00:00Z",
      "2026-04-31T00:00:00Z",
    ]) {
      const badDateSnap = JSON.stringify({
        version: 1,
        notes: { vidPerm: { text: "Corrupted Bad Date", tags: [], updatedAt: badIso } },
      });
      const resBad = importStudyWorkspaceSnapshotJson(badDateSnap);
      expect(resBad.noteConflicts).toBe(1);
      expect(readPersonalNote("vidPerm")?.text).toBe("A");
    }
    // Valid leap-year date (2028-02-29) is accepted cleanly
    const leapValidSnap = JSON.stringify({
      version: 1,
      notes: { vidPerm: { text: "Leap Updated", tags: ["leap"], updatedAt: "2028-02-29T00:00:00Z" } },
    });
    expect(importStudyWorkspaceSnapshotJson(leapValidSnap).importedNotes).toBe(1);
    expect(readPersonalNote("vidPerm")?.text).toBe("Leap Updated");
  });

  it("P1-02 multi-volume sharding: splits 10,001 notes and two 5.4 MiB UTF-8 Chinese notes cleanly and round-trips 100% without truncation", () => {
    // 1) Sequential 6,000 + 4,000 + 1 import -> 10,001 notes in store
    const makeBatch = (start: number, count: number) => {
      const notes: Record<string, { text: string; tags: string[]; updatedAt: string }> = {};
      for (let i = start; i < start + count; i += 1) {
        notes[`n_${i}`] = {
          text: `Short #${i}`,
          tags: ["b"],
          updatedAt: "2026-11-27T08:00:00Z",
        };
      }
      return JSON.stringify({ version: 2, notes });
    };
    expect(importStudyWorkspaceSnapshotJson(makeBatch(1, 6000)).totalNotes).toBe(6000);
    expect(importStudyWorkspaceSnapshotJson(makeBatch(6001, 4000)).totalNotes).toBe(10000);
    expect(importStudyWorkspaceSnapshotJson(makeBatch(10001, 1)).totalNotes).toBe(10001);
    saveContentView({
      name: "万条视图",
      searchQuery: "",
      providerFilter: "ALL",
      bucketFilter: "NOTED",
      topicFilter: "ALL",
      channelFilter: "ALL",
      tagFilter: "ALL",
    });

    const parts10001 = exportStudyWorkspaceSnapshotParts();
    expect(parts10001).toHaveLength(2);
    expect(parts10001[0].noteCount).toBe(10000);
    expect(parts10001[1].noteCount).toBe(1);
    expect(parts10001[0].byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);
    expect(parts10001[1].byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);

    localStorage.clear();
    clearSavedContentViews();
    const res10001 = importStudyWorkspaceSnapshotPayloads(
      parts10001.map((part) => ({ name: `part-${part.partIndex}.json`, rawJson: part.json })),
    );
    expect(res10001.missingPartIndices).toEqual([]);
    expect(readPersonalNote("n_1")?.text).toBe("Short #1");
    expect(readPersonalNote("n_10001")?.text).toBe("Short #10001");

    // 2) Two long Chinese notes whose combined UTF-8 JSON exceeds 10 MiB (> 5.4 MB UTF-8 each)
    localStorage.clear();
    clearSavedContentViews();
    const chinese1800k = "测".repeat(1800000); // ~5.4 MB UTF-8 for only 1.8M JS UTF-16 chars!
    const f1 = JSON.stringify({
      version: 2,
      notes: { zh_1: { text: chinese1800k, tags: ["中文"], updatedAt: "2026-11-27T08:00:00Z" } },
    });
    const f2 = JSON.stringify({
      version: 2,
      notes: { zh_2: { text: chinese1800k, tags: ["中文"], updatedAt: "2026-11-27T09:00:00Z" } },
    });
    expect(importStudyWorkspaceSnapshotJson(f1).totalNotes).toBe(1);
    expect(importStudyWorkspaceSnapshotJson(f2).totalNotes).toBe(2);

    const zhParts = exportStudyWorkspaceSnapshotParts();
    expect(zhParts).toHaveLength(2);
    expect(zhParts[0].byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);
    expect(zhParts[1].byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);

    localStorage.clear();
    importStudyWorkspaceSnapshotPayloads(
      zhParts.map((part) => ({ name: `zh-${part.partIndex}.json`, rawJson: part.json })),
    );
    expect(readPersonalNote("zh_1")?.text.length).toBe(1800000);
    expect(readPersonalNote("zh_2")?.text.length).toBe(1800000);
  });

  it("P1-02 quota matrix: Settings backup UI accurately reports notesPersisted=false even when viewsPersisted=true (0 views or 1 view) and notes+views both failing", async () => {
    vi.stubGlobal("fetch", () => okJson({}));
    savePersonalNote("vSeed", { text: "Seed", tags: [] });

    let failNotesWrite = true;
    let failViewsWrite = false;
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    const origSetItem = storageProto.setItem;
    vi.spyOn(storageProto, "setItem").mockImplementation(function (
      this: Storage,
      key: string,
      value: string,
    ) {
      if (failNotesWrite && key === PERSONAL_NOTES_STORAGE_KEY) {
        throw new Error("QuotaExceededError");
      }
      if (failViewsWrite && key === "yia.content_saved_views.v1") {
        throw new Error("QuotaExceededError");
      }
      return origSetItem.call(this, key, value);
    });

    render(
      <UiLanguageProvider>
        <WorkspaceAiSettingsPanel />
      </UiLanguageProvider>,
    );
    const fileInput = screen.getByLabelText("选择个人笔记 JSON 文件") as HTMLInputElement;

    // Case A: notesPersisted=false, viewsPersisted=true (no views in snapshot)
    const notesOnlyPayload = JSON.stringify({
      version: 2,
      notes: { vBig: { text: "Too large for quota", tags: [], updatedAt: "2026-11-27T12:00:00Z" } },
    });
    const fileA = new File([notesOnlyPayload], "notes-only.json", { type: "application/json" });
    Object.defineProperty(fileA, "text", { value: async () => notesOnlyPayload });
    fireEvent.change(fileInput, { target: { files: [fileA] } });
    await waitFor(() => {
      expect(screen.getByText(/未能保存个人笔记：浏览器本地存储空间不足/)).toBeTruthy();
    });
    expect(screen.queryByText(/已合并导入/)).toBeNull();

    // Case B: notesPersisted=false, viewsPersisted=true (1 saved view succeeds)
    const mixedPayload = JSON.stringify({
      version: 2,
      notes: { vBig: { text: "Too large for quota", tags: [], updatedAt: "2026-11-27T12:00:00Z" } },
      saved_views: [
        {
          id: "view-ok",
          name: "小视图",
          searchQuery: "",
          providerFilter: "ALL",
          bucketFilter: "STARRED",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-27T12:00:00Z",
        },
      ],
    });
    const fileB = new File([mixedPayload], "mixed.json", { type: "application/json" });
    Object.defineProperty(fileB, "text", { value: async () => mixedPayload });
    fireEvent.change(fileInput, { target: { files: [fileB] } });
    await waitFor(() => {
      expect(
        screen.getByText(/未能保存个人笔记：浏览器本地存储空间不足.*仅合并了 1 个常用视图/),
      ).toBeTruthy();
    });

    // Case C: both notesPersisted=false and viewsPersisted=false (distinct new view triggers view write)
    failViewsWrite = true;
    const bothFailPayload = JSON.stringify({
      version: 2,
      notes: { vBig2: { text: "Too large too", tags: [], updatedAt: "2026-11-27T12:00:00Z" } },
      saved_views: [
        {
          id: "view-fail-both",
          name: "另一个视图",
          searchQuery: "agent",
          providerFilter: "ALL",
          bucketFilter: "NOTED",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-27T12:00:00Z",
        },
      ],
    });
    const fileC = new File([bothFailPayload], "both-fail.json", { type: "application/json" });
    Object.defineProperty(fileC, "text", { value: async () => bothFailPayload });
    fireEvent.change(fileInput, { target: { files: [fileC] } });
    await waitFor(() => {
      expect(
        screen.getByText(/未能导入个人笔记与常用视图：浏览器本地存储空间不足/),
      ).toBeTruthy();
    });
  });

  it("P2-01 & P2-04: verifies saved-view quota partial persistence honestly and rejects oversized files before reading", async () => {
    vi.stubGlobal("fetch", () => okJson({}));
    savePersonalNote("vSeed", { text: "Seed", tags: [] });

    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    const origSetItem = storageProto.setItem;
    vi.spyOn(storageProto, "setItem").mockImplementation(function (
      this: Storage,
      key: string,
      value: string,
    ) {
      if (key === "yia.content_saved_views.v1") {
        throw new Error("QuotaExceededError");
      }
      return origSetItem.call(this, key, value);
    });

    render(
      <UiLanguageProvider>
        <WorkspaceAiSettingsPanel />
      </UiLanguageProvider>,
    );

    const fileInput = screen.getByLabelText("选择个人笔记 JSON 文件") as HTMLInputElement;
    const payload = JSON.stringify({
      version: 2,
      notes: { vOk: { text: "Persisted note", tags: [], updatedAt: "2026-11-27T12:00:00Z" } },
      saved_views: [
        {
          id: "view-quota-fail",
          name: "配额不足视图",
          searchQuery: "",
          providerFilter: "ALL",
          bucketFilter: "STARRED",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-27T12:00:00Z",
        },
      ],
    });
    const okFile = new File([payload], "snap.json", { type: "application/json" });
    Object.defineProperty(okFile, "text", { value: async () => payload });
    fireEvent.change(fileInput, { target: { files: [okFile] } });

    await waitFor(() => {
      expect(
        screen.getByText(/但因存储空间限制未能保存 1 个常用视图/),
      ).toBeTruthy();
    });

    // P2-04: Oversized file is rejected by File.size before file.text() runs
    const textSpy = vi.fn(async () => "{}");
    const bigFile = new File(["{}"], "huge.json", { type: "application/json" });
    Object.defineProperty(bigFile, "size", { value: 11 * 1024 * 1024 });
    Object.defineProperty(bigFile, "text", { value: textSpy });
    fireEvent.change(fileInput, { target: { files: [bigFile] } });

    await waitFor(() => {
      expect(screen.getByText(/超过 10 MiB 限制/)).toBeTruthy();
    });
    expect(textSpy).not.toHaveBeenCalled();
  });

  it("P1-04 & P3-01: preserves Demo PARTIAL_PRUNED_HEURISTIC posture, attributes all cited sources, excludes NEEDS_REVERIFICATION/verified:false, and fixes YAML frontmatter heading hierarchy", async () => {
    const demoHeuristicSession: AiResearchSession = {
      session_id: "sess-demo-heuristic",
      question: "为什么必须确定性审计？",
      answer_status: "GROUNDED",
      source_integrity_status: "VERIFIED",
      fact_verification_state: "PARTIAL_PRUNED_HEURISTIC",
      contains_heuristic_claims: true,
      pinned: true,
      refused: false,
      scope_label_zh: "全库对比",
      answer_zh: "先把字幕锁死再做引用绑定 [E1][E2]。",
      key_takeaways_zh: ["时间轴锁死来源"],
      action_items_zh: [],
      citations: [
        {
          ref_label: "E1",
          video_id: "vidOne",
          video_title: "Deterministic Agents",
          channel_name: "Atlas",
          evidence_id: "ev1",
          start_ms: 18000,
          end_ms: 25000,
          timestamp_label: "00:18",
          excerpt: "Lock transcripts first.",
          verified: true,
        },
        {
          ref_label: "E2",
          video_id: "vidTwo",
          video_title: "Bilibili Evidence Chain",
          channel_name: "Geek",
          evidence_id: "ev2",
          start_ms: 42000,
          end_ms: 50000,
          timestamp_label: "00:42",
          excerpt: "Bind hashes cleanly.",
          verified: true,
        },
      ],
      obsidian_markdown:
        "---\ntitle: 测试笔记\ntags: [agent]\n---\n# 为什么必须确定性审计？\n\n## 核心结论\n内容正文。",
      provider: "demo-replay",
      model: "demo-replay",
      created_at: "2026-11-27T09:00:00Z",
    };

    const staleSession: AiResearchSession = {
      ...demoHeuristicSession,
      session_id: "sess-stale",
      question: "Stale Session",
      answer_status: "NEEDS_REVERIFICATION",
      source_integrity_status: "NEEDS_REVERIFICATION",
      fact_verification_state: "NEEDS_REVERIFICATION",
      contains_heuristic_claims: false,
      pinned: false,
    };

    const falseCitedSession: AiResearchSession = {
      ...demoHeuristicSession,
      session_id: "sess-unverified-cites",
      question: "Unverified Cites",
      fact_verification_state: "SUPPORTED",
      contains_heuristic_claims: false,
      citations: demoHeuristicSession.citations.map((c) => ({ ...c, verified: false })),
    };

    const verifiedSession: AiResearchSession = {
      ...demoHeuristicSession,
      session_id: "sess-verified",
      question: "Verified Question?",
      fact_verification_state: "SUPPORTED",
      source_integrity_status: "VERIFIED",
      contains_heuristic_claims: false,
      pinned: false,
      obsidian_markdown: "# Verified Question?\n\n正文已严格核验。",
    };

    expect(classifyResearchSessionTrust(demoHeuristicSession)).toBe("PARTIAL_OR_HEURISTIC");
    expect(classifyResearchSessionTrust(verifiedSession)).toBe("VERIFIED_EXACT");
    expect(classifyResearchSessionTrust(staleSession)).toBe("NEEDS_REVERIFICATION");
    expect(classifyResearchSessionTrust(falseCitedSession)).toBe("REFUSED");
    expect(buildResearchSynthesisMarkdown(staleSession, true)).toBe("");
    expect(formatPlainTextResearchBrief(staleSession, true)).toBe("");
    expect(formatPlainTextResearchBrief(falseCitedSession, true)).toBe("");

    const heuristicPlainZh = formatPlainTextResearchBrief(demoHeuristicSession, true);
    const heuristicPlainEn = formatPlainTextResearchBrief(demoHeuristicSession, false);
    expect(heuristicPlainZh).toContain("证据等级：部分未支持内容已裁剪 · 含启发式关联（请核对原话）");
    expect(heuristicPlainZh).toContain("原话时间轴出处（请对照核验）：");
    expect(heuristicPlainEn).toContain("Trust posture: Unsupported parts pruned");
    expect(heuristicPlainEn).not.toContain("Verified citations:");

    const verifiedPlainEn = formatPlainTextResearchBrief(verifiedSession, false);
    expect(verifiedPlainEn).toContain("Trust posture: Strictly verified");
    expect(verifiedPlainEn).toContain("Verified citations:");

    const dossier = buildResearchDossierMarkdown(
      [demoHeuristicSession, staleSession, falseCitedSession],
      true,
    );
    expect(dossier.includedCount).toBe(1);
    expect(dossier.verifiedCount).toBe(0);
    expect(dossier.heuristicCount).toBe(1);
    expect(dossier.skippedCount).toBe(2);
    expect(dossier.markdown).not.toContain("Stale Session");
    expect(dossier.markdown).not.toContain("Unverified Cites");
    expect(dossier.markdown).not.toContain("严格已核验问答：1");
    expect(dossier.markdown).toContain("## 1. [置顶] 为什么必须确定性审计？ [含启发式/部分裁剪]");
    expect(dossier.markdown).toContain("### 核心结论");
    expect(dossier.markdown.match(/^# /gm)).toHaveLength(1);
    expect(dossier.markdown).toContain("证据等级：部分未支持内容已裁剪");

    vi.stubGlobal("fetch", (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/workspace-ai/research/sessions")) {
        return okJson({
          sessions: [demoHeuristicSession, staleSession],
          suggested_questions: [],
          scope_options: { starred_count: 0, channels: [], topic_clusters: [], videos: [] },
        });
      }
      return okJson({});
    });

    render(
      <UiLanguageProvider>
        <WorkspaceAiResearchPanel onOpen={vi.fn()} />
      </UiLanguageProvider>,
    );

    const saveBtn = await screen.findByRole("button", {
      name: "摘录进来源批注（含启发式提示）",
    });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      expect(
        screen.getByText(/已将跨来源研究结论（综合 2 篇出处 · 含启发式提示）/),
      ).toBeTruthy();
    });
    const note = readPersonalNote("vidOne");
    expect(note?.text).toContain("Deterministic Agents");
    expect(note?.text).toContain("Bilibili Evidence Chain");
    expect(note?.text).toContain("部分未支持内容已裁剪");

    // Heuristic session single-item copy/download carry trust posture notice
    const copiedTexts: string[] = [];
    Object.assign(navigator, {
      clipboard: {
        writeText: vi.fn(async (text: string) => {
          copiedTexts.push(text);
        }),
      },
    });
    const downloadedBlobs: Blob[] = [];
    const origCreateObjectUrl = URL.createObjectURL;
    const origRevokeObjectUrl = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn((blob: Blob | MediaSource) => {
      downloadedBlobs.push(blob as Blob);
      return "blob:research-single";
    });
    URL.revokeObjectURL = vi.fn();
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

    try {
      fireEvent.click(screen.getByRole("button", { name: "复制纯文本提纲" }));
      fireEvent.click(screen.getByRole("button", { name: "复制双链问答" }));
      fireEvent.click(screen.getByRole("button", { name: "下载 .md" }));
      await waitFor(() => expect(copiedTexts).toHaveLength(2));
      expect(copiedTexts[0]).toContain("证据等级：部分未支持内容已裁剪");
      expect(copiedTexts[1]).toContain("证据等级：部分未支持内容已裁剪");
      expect(downloadedBlobs).toHaveLength(1);
      const mdText = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result ?? ""));
        reader.onerror = () => reject(reader.error ?? new Error("FileReader error"));
        reader.readAsText(downloadedBlobs[0]);
      });
      expect(mdText).toContain("证据等级：部分未支持内容已裁剪");
      expect(clickSpy).toHaveBeenCalled();
    } finally {
      URL.createObjectURL = origCreateObjectUrl;
      URL.revokeObjectURL = origRevokeObjectUrl;
    }

    // Switching to NEEDS_REVERIFICATION session blocks ALL 5 single-session export & save exits
    fireEvent.click(screen.getByRole("button", { name: /Stale Session/ }));
    expect(screen.queryByRole("button", { name: "复制纯文本提纲" })).toBeNull();
    expect(screen.queryByRole("button", { name: "复制双链问答" })).toBeNull();
    expect(screen.queryByRole("button", { name: "下载 .md" })).toBeNull();
    expect(screen.queryByRole("button", { name: /沉淀为本地研究笔记/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /摘录进来源批注/ })).toBeNull();
    expect(screen.getByText(/已暂停复制、下载与入库/)).toBeTruthy();
  });

  it("P2-05, P2-06 & P2-09: blocks multi-word tag truncation, traps Tab focus inside KeyboardShortcutsModal, and starts WeeklyAiBriefPanel compact", async () => {
    savePersonalNote("vTag", { text: "Body", tags: ["old"] });
    const badRename = renamePersonalTag("old", "new tag");
    expect(badRename.error).toBe("MULTI_TOKEN");
    expect(readPersonalNote("vTag")?.tags).toEqual(["old"]);

    const user = userEvent.setup();
    render(
      <UiLanguageProvider>
        <>
          <button type="button">Outside Background Button</button>
          <KeyboardShortcutsModal
            open
            onClose={vi.fn()}
            onOpenCommandPalette={vi.fn()}
          />
        </>
      </UiLanguageProvider>,
    );

    const closeBtn = screen.getByRole("button", { name: "关闭快捷键指南" });
    const paletteBtn = screen.getByRole("button", { name: "打开 ⌘K 命令面板" });
    closeBtn.focus();
    expect(document.activeElement).toBe(closeBtn);
    await user.tab();
    expect(document.activeElement).toBe(paletteBtn);
    await user.tab();
    expect(document.activeElement).toBe(closeBtn);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(paletteBtn);

    cleanup();
    render(
      <UiLanguageProvider>
        <WeeklyAiBriefPanel
          initialBrief={{
            brief_id: "wk-1",
            title_zh: "本周工程简报",
            week_label: "11/20-11/27",
            funnel_stats: {
              total_videos: 6,
              shorts_filtered_count: 1,
              must_watch_count: 5,
            },
            executive_summary_zh: "一句话高信号摘要。",
            core_trends_zh: ["趋势一"],
            product_opportunities_zh: ["启发一"],
            business_opportunities_zh: ["切口一"],
            must_watch_picks: [
              {
                video_id: "v1",
                title: "精选长视频一",
                channel_name: "Atlas",
                score: 9.2,
                reason_zh: "原因",
              },
            ],
            obsidian_markdown: "# Weekly",
            provider: "demo-replay",
            model: "demo-replay",
            created_at: "2026-11-27T08:00:00Z",
          }}
          onOpenContent={vi.fn()}
          onOpenResearch={vi.fn()}
        />
      </UiLanguageProvider>,
    );

    expect(screen.getByText("一句话高信号摘要。")).toBeTruthy();
    expect(screen.queryByText("精选长视频一")).toBeNull();
    const expandBtn = screen.getByRole("button", { name: /展开完整周报详情/ });
    expect(expandBtn.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(expandBtn);
    expect(screen.getByText("精选长视频一")).toBeTruthy();
  });

  it("Round 4 P1-02 boundary 1: exact 10 MiB compact v1 single note exports in lossless parts (<= 10 MiB each) and round-trips 100% in forward & reverse order", () => {
    // jsdom caps built-in localStorage at 5,000,000 chars whereas Chrome stores 10+ MB Latin1;
    // back localStorage with a roomy in-memory store here to exercise the exact 10,485,760-byte production limit.
    const backing = new Map<string, string>();
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    vi.spyOn(storageProto, "getItem").mockImplementation((k: string) => backing.get(k) ?? null);
    vi.spyOn(storageProto, "setItem").mockImplementation((k: string, v: string) => {
      backing.set(k, String(v));
    });
    vi.spyOn(storageProto, "removeItem").mockImplementation((k: string) => {
      backing.delete(k);
    });
    vi.spyOn(storageProto, "clear").mockImplementation(() => {
      backing.clear();
    });

    const prefix = '{"version":1,"notes":{"r":{"text":"';
    const suffix = '"}}}';
    const maxBytes = 10 * 1024 * 1024;
    const textLen = maxBytes - prefix.length - suffix.length;
    const expectedText = "a".repeat(textLen);
    const expectedFp = computeTextFingerprint(expectedText);
    const singleMaxV1 = `${prefix}${expectedText}${suffix}`;
    expect(singleMaxV1.length).toBe(maxBytes);

    const impRes = importStudyWorkspaceSnapshotJson(singleMaxV1);
    expect(impRes.notesPersisted).toBe(true);
    expect(impRes.importedNotes).toBe(1);
    expect(impRes.totalNotes).toBe(1);

    const parts = exportStudyWorkspaceSnapshotParts();
    expect(parts.length).toBeGreaterThanOrEqual(2);
    for (const p of parts) {
      expect(p.byteLength).toBeLessThanOrEqual(maxBytes);
    }

    // Forward order restore
    localStorage.clear();
    const restoredForward = importStudyWorkspaceSnapshotPayloads(
      parts.map((p) => ({ name: `part-${p.partIndex}.json`, rawJson: p.json })),
    );
    expect(restoredForward.importedNotes).toBe(1);
    expect(restoredForward.totalNotes).toBe(1);
    expect(restoredForward.missingPartIndices).toEqual([]);
    expect(restoredForward.incompleteSegmentedNotes).toBe(0);
    const noteForward = readPersonalNote("r");
    expect(noteForward?.text.length).toBe(textLen);
    expect(computeTextFingerprint(noteForward?.text ?? "")).toBe(expectedFp);
    expect(noteForward?.tags).toEqual([]);
    expect(noteForward?.updatedAt).toBe(new Date(0).toISOString());

    // Reverse order restore
    localStorage.clear();
    const restoredReverse = importStudyWorkspaceSnapshotPayloads(
      [...parts].reverse().map((p) => ({ name: `part-${p.partIndex}.json`, rawJson: p.json })),
    );
    expect(restoredReverse.importedNotes).toBe(1);
    const noteReverse = readPersonalNote("r");
    expect(computeTextFingerprint(noteReverse?.text ?? "")).toBe(expectedFp);
  });

  it("Round 4 P1-02 boundary 2: two ~5.4 MB UTF-8 saved views + 1 note export completely without dropping views and restore 1/1 note + 2/2 views", () => {
    const queryA = "甲".repeat(1_800_000);
    const queryB = "乙".repeat(1_800_000);
    const fpA = computeTextFingerprint(queryA);
    const fpB = computeTextFingerprint(queryB);
    const fileA = JSON.stringify({
      version: 2,
      notes: { vidShared: { text: "Note", tags: ["t"], updatedAt: "2026-11-27T08:00:00Z" } },
      saved_views: [
        {
          id: "view-a",
          name: "视图甲",
          searchQuery: queryA,
          providerFilter: "ALL",
          bucketFilter: "ALL",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-27T08:00:00Z",
        },
      ],
    });
    const fileB = JSON.stringify({
      version: 2,
      notes: { vidShared: { text: "Note", tags: ["t"], updatedAt: "2026-11-27T08:00:00Z" } },
      saved_views: [
        {
          id: "view-b",
          name: "视图乙",
          searchQuery: queryB,
          providerFilter: "ALL",
          bucketFilter: "ALL",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-27T09:00:00Z",
        },
      ],
    });
    expect(importStudyWorkspaceSnapshotJson(fileA).totalViews).toBe(1);
    expect(importStudyWorkspaceSnapshotJson(fileB).totalViews).toBe(2);

    const parts = exportStudyWorkspaceSnapshotParts();
    expect(parts.length).toBeGreaterThanOrEqual(2);
    for (const p of parts) {
      expect(p.byteLength).toBeLessThanOrEqual(10 * 1024 * 1024);
    }

    localStorage.clear();
    clearSavedContentViews();
    const restored = importStudyWorkspaceSnapshotPayloads(
      parts.map((p) => ({ name: `part-${p.partIndex}.json`, rawJson: p.json })),
    );
    expect(restored.totalNotes).toBe(1);
    expect(restored.importedViews).toBe(2);
    expect(restored.totalViews).toBe(2);
    const views = readSavedContentViews();
    expect(views).toHaveLength(2);
    expect(computeTextFingerprint(views.find((v) => v.id === "view-a")?.searchQuery ?? "")).toBe(fpA);
    expect(computeTextFingerprint(views.find((v) => v.id === "view-b")?.searchQuery ?? "")).toBe(fpB);
  });

  it("Round 4 P2 multi-volume UI: warns on partial volume selection and aborts atomically without partial writes if one selected file is corrupt", async () => {
    vi.stubGlobal("fetch", () => okJson({}));
    render(
      <UiLanguageProvider>
        <WorkspaceAiSettingsPanel />
      </UiLanguageProvider>,
    );
    const fileInput = screen.getByLabelText("选择个人笔记 JSON 文件") as HTMLInputElement;

    const part1Json = JSON.stringify({
      version: 2,
      part_index: 1,
      total_parts: 2,
      notes: { v1: { text: "Part 1 note", tags: [], updatedAt: "2026-11-27T08:00:00Z" } },
      saved_views: [],
    });
    const part2Json = JSON.stringify({
      version: 2,
      part_index: 2,
      total_parts: 2,
      notes: { v2: { text: "Part 2 note", tags: [], updatedAt: "2026-11-27T08:00:00Z" } },
      saved_views: [],
    });

    // 1) Uploading only part 2 of 2 atomically aborts with explicit missing volume alert & 0 writes
    const part2File = new File([part2Json], "part-2-of-2.json", { type: "application/json" });
    Object.defineProperty(part2File, "text", { value: async () => part2Json });
    fireEvent.change(fileInput, { target: { files: [part2File] } });
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toMatch(/缺少第 1 卷（共 2 卷）/);
    });
    expect(readPersonalNote("v2")).toBeNull();

    // 2) Atomic validation: uploading valid part 1 + corrupt `{` part 2 writes NOTHING new and names corrupt file
    localStorage.clear();
    const part1File = new File([part1Json], "part-1-of-2.json", { type: "application/json" });
    Object.defineProperty(part1File, "text", { value: async () => part1Json });
    const badFile = new File(["{"], "corrupt-part-2.json", { type: "application/json" });
    Object.defineProperty(badFile, "text", { value: async () => "{" });
    fireEvent.change(fileInput, { target: { files: [part1File, badFile] } });
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("corrupt-part-2.json");
    });
    expect(readPersonalNote("v1")).toBeNull();
  });

  it("Round 4 P2 clipboard & P3 label: reports clipboard write rejection instead of false 'Copied' and never labels HEURISTIC_ONLY+contains_heuristic_claims as pruned", async () => {
    const pureHeuristic: AiResearchSession = {
      session_id: "sess-heu-only",
      question: "启发式测试？",
      answer_status: "GROUNDED",
      source_integrity_status: "VERIFIED",
      fact_verification_state: "HEURISTIC_ONLY",
      contains_heuristic_claims: true,
      pinned: false,
      refused: false,
      scope_label_zh: "全库",
      answer_zh: "纯启发式关联结论 [E1]。",
      key_takeaways_zh: [],
      action_items_zh: [],
      citations: [
        {
          ref_label: "E1",
          video_id: "vid1",
          video_title: "Doc 1",
          channel_name: "Ch",
          evidence_id: "ev1",
          start_ms: 1000,
          end_ms: 2000,
          timestamp_label: "00:01",
          excerpt: "Excerpt",
          verified: true,
        },
      ],
      obsidian_markdown: "# 启发式",
      provider: "demo-replay",
      model: "demo-replay",
      created_at: "2026-11-27T09:00:00Z",
    };

    const labelZh = researchTrustLabel("PARTIAL_OR_HEURISTIC", pureHeuristic, true);
    const labelEn = researchTrustLabel("PARTIAL_OR_HEURISTIC", pureHeuristic, false);
    expect(labelZh).toBe("启发式相关 · 请核对原话");
    expect(labelZh).not.toContain("已裁剪");
    expect(labelEn).toBe("Heuristic match · Verify sources");
    expect(labelEn.toLowerCase()).not.toContain("pruned");

    // Clipboard write rejection does NOT show Copied and shows alert
    const origClipDesc = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: vi.fn(async () => {
          throw new DOMException("Clipboard blocked", "NotAllowedError");
        }),
      },
    });
    vi.stubGlobal("fetch", (input: RequestInfo | URL) => {
      if (String(input).includes("/api/v1/workspace-ai/research/sessions")) {
        return okJson({
          sessions: [pureHeuristic],
          suggested_questions: [],
          scope_options: { channels: [], topic_clusters: [], videos: [] },
        });
      }
      return okJson({});
    });

    try {
      render(
        <UiLanguageProvider>
          <WorkspaceAiResearchPanel onOpen={vi.fn()} />
        </UiLanguageProvider>,
      );

      const copyPlainBtn = await screen.findByRole("button", { name: "复制纯文本提纲" });
      fireEvent.click(copyPlainBtn);
      await waitFor(() => {
        expect(screen.getByRole("alert").textContent).toContain("未能写入系统剪贴板");
      });
      expect(screen.queryByRole("button", { name: "已复制纯文本提纲" })).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: "复制双链问答" }));
      await waitFor(() => {
        expect(screen.getByRole("alert").textContent).toContain("未能写入系统剪贴板");
      });
      expect(screen.queryByRole("button", { name: "已复制双链问答" })).toBeNull();
    } finally {
      if (origClipDesc) {
        Object.defineProperty(navigator, "clipboard", origClipDesc);
      } else {
        Reflect.deleteProperty(navigator, "clipboard");
      }
    }
  });

  it("Round 5 P1 cross-batch guard: isolates export batches (even in same millisecond), rejects mixing A1+B2 (fresh or legacy) with 0 writes, and detects tampered segments", async () => {
    const backing = new Map<string, string>();
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    vi.spyOn(storageProto, "getItem").mockImplementation((k: string) => backing.get(k) ?? null);
    vi.spyOn(storageProto, "setItem").mockImplementation((k: string, v: string) => {
      backing.set(k, String(v));
    });
    vi.spyOn(storageProto, "removeItem").mockImplementation((k: string) => {
      backing.delete(k);
    });
    vi.spyOn(storageProto, "clear").mockImplementation(() => {
      backing.clear();
    });

    const fixedIso = "2026-11-28T14:35:00.000Z";
    vi.spyOn(Date.prototype, "toISOString").mockReturnValue(fixedIso);

    const prefix = '{"version":1,"notes":{"r":{"text":"';
    const suffix = '"}}}';
    const maxBytes = 10 * 1024 * 1024;
    const textLen = maxBytes - prefix.length - suffix.length;
    const textA = `${"a".repeat(textLen - 99)}${"文".repeat(33)}${"x".repeat(66)}`; // exact length === textLen? Wait: make ASCII length match
    const revBodyB = `${"a".repeat(textLen - 99)}${"z".repeat(99)}`;
    const bodyA = `${"a".repeat(textLen - 99)}${"w".repeat(99)}`;
    expect(bodyA.length).toBe(textLen);
    expect(revBodyB.length).toBe(textLen);

    // Export batch A
    importStudyWorkspaceSnapshotJson(`${prefix}${bodyA}${suffix}`);
    const partsA = exportStudyWorkspaceSnapshotParts();
    expect(partsA.length).toBe(2);

    // Export batch B at the EXACT same millisecond timestamp
    localStorage.clear();
    importStudyWorkspaceSnapshotJson(`${prefix}${revBodyB}${suffix}`);
    const partsB = exportStudyWorkspaceSnapshotParts();
    expect(partsB.length).toBe(2);
    expect(partsA[0].exportBatchId).not.toBe(partsB[0].exportBatchId);

    // 1) A1+A2 (reverse) -> exact A; B1+B2 (reverse) -> exact B
    localStorage.clear();
    importStudyWorkspaceSnapshotPayloads([
      { name: "A2.json", rawJson: partsA[1].json },
      { name: "A1.json", rawJson: partsA[0].json },
    ]);
    expect(computeTextFingerprint(readPersonalNote("r")?.text ?? "")).toBe(
      computeTextFingerprint(bodyA),
    );

    localStorage.clear();
    importStudyWorkspaceSnapshotPayloads([
      { name: "B2.json", rawJson: partsB[1].json },
      { name: "B1.json", rawJson: partsB[0].json },
    ]);
    expect(computeTextFingerprint(readPersonalNote("r")?.text ?? "")).toBe(
      computeTextFingerprint(revBodyB),
    );

    // 2) Mixing A1 + B2 is rejected atomically with 0 notes persisted
    localStorage.clear();
    let mixedErr: unknown = null;
    try {
      importStudyWorkspaceSnapshotPayloads([
        { name: "A1.json", rawJson: partsA[0].json },
        { name: "B2.json", rawJson: partsB[1].json },
      ]);
    } catch (err) {
      mixedErr = err;
    }
    expect(mixedErr).toBeInstanceOf(SnapshotImportFileError);
    expect((mixedErr as SnapshotImportFileError).code).toBe("MIXED_SNAPSHOT_EXPORT_BATCHES");
    expect(readPersonalNote("r")).toBeNull();

    // 3) Legacy Round 4 format (no export_batch_id, differing only in exported_at) ALSO rejected
    const stripBatch = (raw: string, ts: string) => {
      const parsed = JSON.parse(raw) as Record<string, unknown>;
      delete parsed.export_batch_id;
      parsed.exported_at = ts;
      return JSON.stringify(parsed);
    };
    expect(() =>
      importStudyWorkspaceSnapshotPayloads([
        { name: "legacyA1.json", rawJson: stripBatch(partsA[0].json, "2026-11-28T14:35:00.741Z") },
        { name: "legacyB2.json", rawJson: stripBatch(partsB[1].json, "2026-11-28T14:35:08.861Z") },
      ]),
    ).toThrow("MIXED_SNAPSHOT_EXPORT_BATCHES");
    expect(readPersonalNote("r")).toBeNull();

    // 4) Tampered segment text within same batch triggers checksum error with 0 writes
    const tamperedB2Obj = JSON.parse(partsB[1].json) as {
      note_segments: Array<{ text_segment: string }>;
    };
    tamperedB2Obj.note_segments[0].text_segment =
      "Q" + tamperedB2Obj.note_segments[0].text_segment.slice(1);
    expect(() =>
      importStudyWorkspaceSnapshotPayloads([
        { name: "B1.json", rawJson: partsB[0].json },
        { name: "B2-tampered.json", rawJson: JSON.stringify(tamperedB2Obj) },
      ]),
    ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
    expect(readPersonalNote("r")).toBeNull();

    // 5) Settings UI surfaces explicit cross-batch alert and preserves empty store
    vi.stubGlobal("fetch", () => okJson({}));
    backing.set("yia.ui-language", "zh-CN");
    render(
      <UiLanguageProvider>
        <WorkspaceAiSettingsPanel />
      </UiLanguageProvider>,
    );
    const fileInput = screen.getByLabelText("选择个人笔记 JSON 文件") as HTMLInputElement;
    const fA1 = new File([partsA[0].json], "A1.json", { type: "application/json" });
    const fB2 = new File([partsB[1].json], "B2.json", { type: "application/json" });
    Object.defineProperty(fA1, "text", { value: async () => partsA[0].json });
    Object.defineProperty(fB2, "text", { value: async () => partsB[1].json });
    fireEvent.change(fileInput, { target: { files: [fA1, fB2] } });
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("来自 2 个不同的导出批次");
    });
    expect(readPersonalNote("r")).toBeNull();
    void textA;
  });

  it("Round 6 R5-P1-01: atomically rejects missing volumes, incomplete/invalid/conflicting segments across empty and non-empty stores without mutating any localStorage key", async () => {
    const backing = new Map<string, string>();
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    vi.spyOn(storageProto, "getItem").mockImplementation((k: string) => backing.get(k) ?? null);
    vi.spyOn(storageProto, "setItem").mockImplementation((k: string, v: string) => {
      backing.set(k, String(v));
    });
    vi.spyOn(storageProto, "removeItem").mockImplementation((k: string) => {
      backing.delete(k);
    });
    vi.spyOn(storageProto, "clear").mockImplementation(() => {
      backing.clear();
    });

    const snapEntries = () =>
      Array.from(backing.entries()).sort(([a], [b]) => a.localeCompare(b));

    const mixedIncompleteNotePayload = JSON.stringify({
      version: 2,
      export_batch_id: "r6-batch-incomplete-1",
      exported_at: "2026-11-28T16:00:00Z",
      part_index: 1,
      total_parts: 1,
      notes: {
        normalNote: { text: "Normal note should NOT persist", tags: ["safe"], updatedAt: "2026-11-28T15:00:00Z" },
      },
      saved_views: [
        {
          id: "normal-view-1",
          name: "Normal view should NOT persist",
          searchQuery: "agent",
          providerFilter: "ALL",
          bucketFilter: "ALL",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-28T15:00:00Z",
        },
      ],
      note_segments: [
        {
          video_id: "long_incomplete_note",
          tags: ["long"],
          updatedAt: "2026-11-28T15:00:00Z",
          segment_index: 1,
          total_segments: 2,
          text_segment: "First half only",
          full_length: 30,
          full_fingerprint: computeTextFingerprint("First half onlySecond half!!"),
        },
      ],
    });

    const mixedIncompleteViewPayload = JSON.stringify({
      version: 2,
      export_batch_id: "r6-batch-incomplete-view",
      exported_at: "2026-11-28T16:01:00Z",
      part_index: 1,
      total_parts: 1,
      notes: {
        normalNote2: { text: "Another normal note", tags: [], updatedAt: "2026-11-28T15:00:00Z" },
      },
      saved_views: [
        {
          id: "normal-view-2",
          name: "Another normal view",
          searchQuery: "",
          providerFilter: "ALL",
          bucketFilter: "ALL",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-28T15:00:00Z",
        },
      ],
      saved_view_segments: [
        {
          view: {
            id: "long-view-incomplete",
            name: "Incomplete View",
            providerFilter: "ALL",
            bucketFilter: "ALL",
            topicFilter: "ALL",
            channelFilter: "ALL",
            tagFilter: "ALL",
            createdAt: "2026-11-28T15:00:00Z",
          },
          segment_index: 1,
          total_segments: 2,
          search_query_segment: "part1",
          full_length: 10,
          full_fingerprint: computeTextFingerprint("part1part2"),
        },
      ],
    });

    const declaredMissingVolumePayload = JSON.stringify({
      version: 2,
      export_batch_id: "r6-batch-missing-vol",
      exported_at: "2026-11-28T16:02:00Z",
      part_index: 1,
      total_parts: 2,
      notes: { normalInVol1: { text: "Vol 1 normal", tags: [], updatedAt: "2026-11-28T15:00:00Z" } },
      saved_views: [
        {
          id: "view-in-vol1",
          name: "Vol 1 view",
          searchQuery: "",
          providerFilter: "ALL",
          bucketFilter: "ALL",
          topicFilter: "ALL",
          channelFilter: "ALL",
          tagFilter: "ALL",
          createdAt: "2026-11-28T15:00:00Z",
        },
      ],
    });

    const invalidSegmentStructurePayload = JSON.stringify({
      version: 2,
      export_batch_id: "r6-batch-bad-seg",
      notes: { normalWithBadSeg: { text: "Normal", tags: [], updatedAt: "2026-11-28T15:00:00Z" } },
      saved_views: [],
      note_segments: [null],
    });

    const conflictingMetaPayload = JSON.stringify({
      version: 2,
      export_batch_id: "r6-batch-conflict-meta",
      notes: {},
      saved_views: [],
      note_segments: [
        {
          video_id: "c1",
          tags: ["a"],
          updatedAt: "2026-11-28T15:00:00Z",
          segment_index: 1,
          total_segments: 2,
          text_segment: "abc",
          full_length: 6,
          full_fingerprint: computeTextFingerprint("abcdef"),
        },
        {
          video_id: "c1",
          tags: ["b"],
          updatedAt: "2026-11-28T15:00:00Z",
          segment_index: 2,
          total_segments: 2,
          text_segment: "def",
          full_length: 6,
          full_fingerprint: computeTextFingerprint("abcdef"),
        },
      ],
    });

    const runAllFailureCasesAndAssertUnchanged = () => {
      const before = snapEntries();
      expect(() =>
        importStudyWorkspaceSnapshotPayloads([
          { name: "incomplete-note.json", rawJson: mixedIncompleteNotePayload },
        ]),
      ).toThrow("INCOMPLETE_SEGMENTED_ENTRY");
      expect(snapEntries()).toEqual(before);

      expect(() =>
        importStudyWorkspaceSnapshotPayloads([
          { name: "incomplete-view.json", rawJson: mixedIncompleteViewPayload },
        ]),
      ).toThrow("INCOMPLETE_SEGMENTED_ENTRY");
      expect(snapEntries()).toEqual(before);

      expect(() =>
        importStudyWorkspaceSnapshotPayloads([
          { name: "missing-vol-2.json", rawJson: declaredMissingVolumePayload },
        ]),
      ).toThrow("MISSING_SNAPSHOT_PARTS");
      expect(snapEntries()).toEqual(before);

      expect(() =>
        importStudyWorkspaceSnapshotPayloads([
          { name: "bad-seg.json", rawJson: invalidSegmentStructurePayload },
        ]),
      ).toThrow("INVALID_SEGMENT_STRUCTURE");
      expect(snapEntries()).toEqual(before);

      expect(() =>
        importStudyWorkspaceSnapshotPayloads([
          { name: "conflict-meta.json", rawJson: conflictingMetaPayload },
        ]),
      ).toThrow("CONFLICTING_SEGMENT_METADATA");
      expect(snapEntries()).toEqual(before);
    };

    // 1) Empty store
    localStorage.clear();
    runAllFailureCasesAndAssertUnchanged();

    // 2) Non-empty store: byte-for-byte invariant on every key
    backing.set("yia.ui-language", "zh-CN");
    savePersonalNote("existing-note", { text: "Keep this exact existing note", tags: ["keep"] });
    saveContentView({
      name: "Existing View",
      searchQuery: "keep",
      providerFilter: "ALL",
      bucketFilter: "STARRED",
      topicFilter: "ALL",
      channelFilter: "ALL",
      tagFilter: "ALL",
    });
    const seededBaseline = snapEntries();
    runAllFailureCasesAndAssertUnchanged();
    expect(snapEntries()).toEqual(seededBaseline);

    // 3) Independent standalone single-file backups can still be multi-selected & merged cleanly
    const standaloneA = JSON.stringify({
      version: 2,
      export_batch_id: "standalone-a",
      notes: { sa: { text: "Standalone A", tags: [], updatedAt: "2026-11-28T16:10:00Z" } },
      saved_views: [],
    });
    const standaloneB = JSON.stringify({
      version: 2,
      export_batch_id: "standalone-b",
      notes: { sb: { text: "Standalone B", tags: [], updatedAt: "2026-11-28T16:11:00Z" } },
      saved_views: [],
    });
    const standaloneRes = importStudyWorkspaceSnapshotPayloads([
      { name: "standalone-a.json", rawJson: standaloneA },
      { name: "standalone-b.json", rawJson: standaloneB },
    ]);
    expect(standaloneRes.importedNotes).toBe(2);
    expect(readPersonalNote("sa")?.text).toBe("Standalone A");
    expect(readPersonalNote("sb")?.text).toBe("Standalone B");

    // 4) Settings UI rejects normal+incomplete batch atomically without partial-success banner & preserves non-empty store
    const preUiBaseline = snapEntries();
    vi.stubGlobal("fetch", () => okJson({}));
    render(
      <UiLanguageProvider>
        <WorkspaceAiSettingsPanel />
      </UiLanguageProvider>,
    );
    const fileInput = screen.getByLabelText("选择个人笔记 JSON 文件") as HTMLInputElement;
    const fIncomplete = new File([mixedIncompleteNotePayload], "mixed-incomplete.json", {
      type: "application/json",
    });
    Object.defineProperty(fIncomplete, "text", { value: async () => mixedIncompleteNotePayload });
    fireEvent.change(fileInput, { target: { files: [fIncomplete] } });
    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("分段长记录缺少必要片段");
    });
    expect(screen.queryByText(/已合并导入/)).toBeNull();
    expect(snapEntries()).toEqual(preUiBaseline);
  });

  it("Round 6 R5-P1-02: blocks integrity downgrade on both notes and saved views when segment-1/any/all checksum fields are stripped or invalid, while preserving pure legacy Round 4 restore", () => {
    const backing = new Map<string, string>();
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    vi.spyOn(storageProto, "getItem").mockImplementation((k: string) => backing.get(k) ?? null);
    vi.spyOn(storageProto, "setItem").mockImplementation((k: string, v: string) => {
      backing.set(k, String(v));
    });
    vi.spyOn(storageProto, "removeItem").mockImplementation((k: string) => {
      backing.delete(k);
    });
    vi.spyOn(storageProto, "clear").mockImplementation(() => {
      backing.clear();
    });

    const snapEntries = () =>
      Array.from(backing.entries()).sort(([a], [b]) => a.localeCompare(b));

    const longBody = "N".repeat(200_000);
    const longQuery = "Q".repeat(200_000);
    savePersonalNote("big-note", { text: longBody, tags: ["n1"] });
    saveContentView({
      name: "Big Query View",
      searchQuery: longQuery,
      providerFilter: "ALL",
      bucketFilter: "ALL",
      topicFilter: "ALL",
      channelFilter: "ALL",
      tagFilter: "ALL",
    });

    const parts = exportStudyWorkspaceSnapshotParts({ maxBytes: 120_000 });
    expect(parts.length).toBeGreaterThanOrEqual(4);

    localStorage.clear();
    const seededBefore = (() => {
      backing.set("yia.ui-language", "en");
      savePersonalNote("keep", { text: "Untouched", tags: [] });
      return snapEntries();
    })();

    const mutatePayloads = (
      mutator: (parsedParts: Array<Record<string, unknown>>) => void,
    ) => {
      const cloned = parts.map((p) => JSON.parse(p.json) as Record<string, unknown>);
      mutator(cloned);
      return cloned.map((obj, idx) => ({
        name: `part-${idx + 1}.json`,
        rawJson: JSON.stringify(obj),
      }));
    };

    type SegLike = Record<string, unknown>;
    const mutateFirstSegment = (
      cloned: Array<Record<string, unknown>>,
      key: "note_segments" | "saved_view_segments",
      fn: (seg: SegLike, indexInList: number) => void,
    ) => {
      let seen = 0;
      for (const obj of cloned) {
        const list = obj[key] as SegLike[] | undefined;
        if (!Array.isArray(list)) continue;
        for (const seg of list) {
          fn(seg, seen);
          seen += 1;
        }
      }
    };

    for (const segKey of ["note_segments", "saved_view_segments"] as const) {
      // Case A: strip full_length + full_fingerprint ONLY from segment 1 (new format with export_batch_id)
      expect(() =>
        importStudyWorkspaceSnapshotPayloads(
          mutatePayloads((cloned) =>
            mutateFirstSegment(cloned, segKey, (seg, idx) => {
              if (idx === 0) {
                delete seg.full_length;
                delete seg.full_fingerprint;
              }
            }),
          ),
        ),
      ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
      expect(snapEntries()).toEqual(seededBefore);

      // Case B: strip full_length + full_fingerprint from ALL segments in new-format batch (export_batch_id present)
      expect(() =>
        importStudyWorkspaceSnapshotPayloads(
          mutatePayloads((cloned) =>
            mutateFirstSegment(cloned, segKey, (seg) => {
              delete seg.full_length;
              delete seg.full_fingerprint;
            }),
          ),
        ),
      ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
      expect(snapEntries()).toEqual(seededBefore);

      // Case C: strip export_batch_id AND strip segment 1 checksum while leaving segment 2 checksum intact (mixed downgrade attempt)
      expect(() =>
        importStudyWorkspaceSnapshotPayloads(
          mutatePayloads((cloned) => {
            for (const obj of cloned) {
              delete obj.export_batch_id;
            }
            mutateFirstSegment(cloned, segKey, (seg, idx) => {
              if (idx === 0) {
                delete seg.full_length;
                delete seg.full_fingerprint;
              }
            });
          }),
        ),
      ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
      expect(snapEntries()).toEqual(seededBefore);

      // Case D: invalid full_length type / negative value / bad full_fingerprint format
      expect(() =>
        importStudyWorkspaceSnapshotPayloads(
          mutatePayloads((cloned) =>
            mutateFirstSegment(cloned, segKey, (seg, idx) => {
              if (idx === 0) {
                seg.full_length = "200000";
              }
            }),
          ),
        ),
      ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
      expect(() =>
        importStudyWorkspaceSnapshotPayloads(
          mutatePayloads((cloned) =>
            mutateFirstSegment(cloned, segKey, (seg, idx) => {
              if (idx === 0) {
                seg.full_fingerprint = "not-a-valid-fp";
              }
            }),
          ),
        ),
      ).toThrow("CORRUPTED_SEGMENT_CHECKSUM");
      expect(snapEntries()).toEqual(seededBefore);
    }

    // Pure legacy Round 4 format (no export_batch_id AND no full_length / full_fingerprint anywhere) restores forward & reverse cleanly
    const pureLegacyPayloads = mutatePayloads((cloned) => {
      for (const obj of cloned) {
        delete obj.export_batch_id;
      }
      for (const segKey of ["note_segments", "saved_view_segments"] as const) {
        mutateFirstSegment(cloned, segKey, (seg) => {
          delete seg.full_length;
          delete seg.full_fingerprint;
        });
      }
    });
    localStorage.clear();
    const legacyFwd = importStudyWorkspaceSnapshotPayloads(pureLegacyPayloads);
    expect(legacyFwd.importedNotes).toBe(1);
    expect(legacyFwd.importedViews).toBe(1);
    expect(computeTextFingerprint(readPersonalNote("big-note")?.text ?? "")).toBe(
      computeTextFingerprint(longBody),
    );
    expect(computeTextFingerprint(readSavedContentViews()[0]?.searchQuery ?? "")).toBe(
      computeTextFingerprint(longQuery),
    );

    localStorage.clear();
    const legacyRev = importStudyWorkspaceSnapshotPayloads([...pureLegacyPayloads].reverse());
    expect(legacyRev.importedNotes).toBe(1);
    expect(legacyRev.importedViews).toBe(1);
    expect(computeTextFingerprint(readPersonalNote("big-note")?.text ?? "")).toBe(
      computeTextFingerprint(longBody),
    );
  });

  it("Round 6 R5-P2-01: generates unique non-colliding batch tags and unified filenames across Settings and Command Palette even when Date.now is frozen and crypto.randomUUID is unavailable", () => {
    const fixedIso = "2026-11-28T16:00:00.000Z";
    vi.spyOn(Date.prototype, "toISOString").mockReturnValue(fixedIso);
    vi.spyOn(Date, "now").mockReturnValue(1795881600000);

    expect(formatExportBatchTag("batch_m3xyz_aaaa1111")).not.toBe(
      formatExportBatchTag("batch_m3xyz_bbbb2222"),
    );

    const origCryptoDesc = Object.getOwnPropertyDescriptor(globalThis, "crypto");
    try {
      // 1) Fallback with crypto.getRandomValues only (randomUUID unavailable)
      Object.defineProperty(globalThis, "crypto", {
        configurable: true,
        value: {
          getRandomValues: (arr: Uint8Array) => {
            for (let i = 0; i < arr.length; i += 1) arr[i] = (i * 37 + 11) & 0xff;
            return arr;
          },
        },
      });
      savePersonalNote("n-tag-1", { text: "Small", tags: [] });
      const batch1 = exportStudyWorkspaceSnapshotParts();
      const batch2 = exportStudyWorkspaceSnapshotParts();
      expect(batch1[0].exportBatchId).not.toBe(batch2[0].exportBatchId);
      const fnNotes1 = buildStudySnapshotPartFilename(
        { partIndex: 1, totalParts: 2, exportBatchId: batch1[0].exportBatchId },
        { prefix: "intelligence-personal-notes", dateStamp: "2026-11-28" },
      );
      const fnNotes2 = buildStudySnapshotPartFilename(
        { partIndex: 1, totalParts: 2, exportBatchId: batch2[0].exportBatchId },
        { prefix: "intelligence-personal-notes", dateStamp: "2026-11-28" },
      );
      const fnStudy1 = buildStudySnapshotPartFilename(
        { partIndex: 1, totalParts: 2, exportBatchId: batch1[0].exportBatchId },
        { prefix: "intelligence-study-snapshot", dateStamp: "2026-11-28" },
      );
      expect(fnNotes1).not.toBe(fnNotes2);
      expect(fnNotes1).toMatch(/^intelligence-personal-notes-2026-11-28-[0-9a-f]{8}-part-1-of-2\.json$/);
      expect(fnStudy1).toMatch(/^intelligence-study-snapshot-2026-11-28-[0-9a-f]{8}-part-1-of-2\.json$/);

      // 2) Fallback with crypto completely unavailable + identical Date.now
      Object.defineProperty(globalThis, "crypto", {
        configurable: true,
        value: undefined,
      });
      const batch3 = exportStudyWorkspaceSnapshotParts();
      const batch4 = exportStudyWorkspaceSnapshotParts();
      expect(batch3[0].exportBatchId).not.toBe(batch4[0].exportBatchId);
      expect(formatExportBatchTag(batch3[0].exportBatchId)).not.toBe(
        formatExportBatchTag(batch4[0].exportBatchId),
      );
    } finally {
      if (origCryptoDesc) {
        Object.defineProperty(globalThis, "crypto", origCryptoDesc);
      }
    }
  });

  it("Round 7 R6-P1-01: enforces requiresIntegrity at batchKey level across all note/view segment groups in the same batch while keeping pure legacy restore & standalone multi-file merge intact", () => {
    const backing = new Map<string, string>();
    const storageProto = Object.getPrototypeOf(window.localStorage) as Storage;
    vi.spyOn(storageProto, "getItem").mockImplementation((k: string) => backing.get(k) ?? null);
    vi.spyOn(storageProto, "setItem").mockImplementation((k: string, v: string) => {
      backing.set(k, String(v));
    });
    vi.spyOn(storageProto, "removeItem").mockImplementation((k: string) => {
      backing.delete(k);
    });
    vi.spyOn(storageProto, "clear").mockImplementation(() => {
      backing.clear();
    });

    const snapEntries = () =>
      Array.from(backing.entries()).sort(([a], [b]) => a.localeCompare(b));

    const noteA = "A".repeat(200_000);
    const noteB = "B".repeat(200_000);
    const viewQ = "Q".repeat(200_000);
    savePersonalNote("note-a", { text: noteA, tags: ["alpha"] });
    savePersonalNote("note-b", { text: noteB, tags: ["beta"] });
    saveContentView({
      name: "Segmented View",
      searchQuery: viewQ,
      providerFilter: "ALL",
      bucketFilter: "ALL",
      topicFilter: "ALL",
      channelFilter: "ALL",
      tagFilter: "ALL",
    });

    const parts = exportStudyWorkspaceSnapshotParts({ maxBytes: 120_000 });
    expect(parts.length).toBeGreaterThanOrEqual(6);

    const buildMutatedPayloads = (
      mutator: (parsedParts: Array<Record<string, unknown>>) => void,
    ) => {
      const cloned = parts.map((p) => JSON.parse(p.json) as Record<string, unknown>);
      for (const obj of cloned) {
        delete obj.export_batch_id;
      }
      mutator(cloned);
      return cloned.map((obj, idx) => ({
        name: `r7-part-${idx + 1}.json`,
        rawJson: JSON.stringify(obj),
      }));
    };

    const assertRejectsUnchanged = (payloads: Array<{ name: string; rawJson: string }>) => {
      // 1) Empty store stays completely empty
      localStorage.clear();
      expect(() => importStudyWorkspaceSnapshotPayloads(payloads)).toThrow(
        "CORRUPTED_SEGMENT_CHECKSUM",
      );
      expect(snapEntries()).toEqual([]);

      // 2) Pre-seeded non-empty store stays byte-for-byte identical
      backing.set("yia.ui-language", "zh-CN");
      savePersonalNote("existing-r7", { text: "Original untouched note", tags: ["keep"] });
      saveContentView({
        name: "Original View",
        searchQuery: "keep-me",
        providerFilter: "ALL",
        bucketFilter: "STARRED",
        topicFilter: "ALL",
        channelFilter: "ALL",
        tagFilter: "ALL",
      });
      const before = snapEntries();
      expect(() => importStudyWorkspaceSnapshotPayloads(payloads)).toThrow(
        "CORRUPTED_SEGMENT_CHECKSUM",
      );
      expect(snapEntries()).toEqual(before);
    };

    // Counterexample 1: All note segments stripped & note-a tampered, while view segments retain integrity fields (export_batch_id deleted everywhere)
    assertRejectsUnchanged(
      buildMutatedPayloads((cloned) => {
        for (const obj of cloned) {
          const segs = obj.note_segments as Array<Record<string, unknown>> | undefined;
          if (!Array.isArray(segs)) continue;
          for (const seg of segs) {
            delete seg.full_length;
            delete seg.full_fingerprint;
            if (seg.video_id === "note-a" && seg.segment_index === 1) {
              seg.text_segment = `TAMPERED!${String(seg.text_segment).slice(9)}`;
            }
          }
        }
      }),
    );

    // Counterexample 2: All view segments stripped & view search_query tampered, while note segments retain integrity fields (export_batch_id deleted everywhere)
    assertRejectsUnchanged(
      buildMutatedPayloads((cloned) => {
        for (const obj of cloned) {
          const vSegs = obj.saved_view_segments as Array<Record<string, unknown>> | undefined;
          if (!Array.isArray(vSegs)) continue;
          for (const seg of vSegs) {
            delete seg.full_length;
            delete seg.full_fingerprint;
            if (seg.segment_index === 1) {
              seg.search_query_segment = `TAMPERED!${String(seg.search_query_segment).slice(9)}`;
            }
          }
        }
      }),
    );

    // Counterexample 3: Two note groups in same batch — strip ONLY note-a (and tamper it) while note-b retains integrity fields (also strip views -> only note-b keeps integrity)
    assertRejectsUnchanged(
      buildMutatedPayloads((cloned) => {
        for (const obj of cloned) {
          const segs = obj.note_segments as Array<Record<string, unknown>> | undefined;
          if (Array.isArray(segs)) {
            for (const seg of segs) {
              if (seg.video_id === "note-a") {
                delete seg.full_length;
                delete seg.full_fingerprint;
                if (seg.segment_index === 1) {
                  seg.text_segment = `TAMPERED!${String(seg.text_segment).slice(9)}`;
                }
              }
            }
          }
          const vSegs = obj.saved_view_segments as Array<Record<string, unknown>> | undefined;
          if (Array.isArray(vSegs)) {
            for (const seg of vSegs) {
              delete seg.full_length;
              delete seg.full_fingerprint;
            }
          }
        }
      }),
    );

    // Regression 4: Pure legacy Round 4 format (zero export_batch_id and zero full_length/full_fingerprint across entire batch) restores fwd & rev cleanly
    const pureLegacy = buildMutatedPayloads((cloned) => {
      for (const obj of cloned) {
        const segs = obj.note_segments as Array<Record<string, unknown>> | undefined;
        if (Array.isArray(segs)) {
          for (const seg of segs) {
            delete seg.full_length;
            delete seg.full_fingerprint;
          }
        }
        const vSegs = obj.saved_view_segments as Array<Record<string, unknown>> | undefined;
        if (Array.isArray(vSegs)) {
          for (const seg of vSegs) {
            delete seg.full_length;
            delete seg.full_fingerprint;
          }
        }
      }
    });

    for (const ordered of [pureLegacy, [...pureLegacy].reverse()]) {
      localStorage.clear();
      const restored = importStudyWorkspaceSnapshotPayloads(ordered);
      expect(restored.importedNotes).toBe(2);
      expect(restored.importedViews).toBe(1);
      expect(computeTextFingerprint(readPersonalNote("note-a")?.text ?? "")).toBe(
        computeTextFingerprint(noteA),
      );
      expect(computeTextFingerprint(readPersonalNote("note-b")?.text ?? "")).toBe(
        computeTextFingerprint(noteB),
      );
      expect(computeTextFingerprint(readSavedContentViews()[0]?.searchQuery ?? "")).toBe(
        computeTextFingerprint(viewQ),
      );
    }

    // Regression 5: Independent standalone single-file backups merge cleanly without regression
    localStorage.clear();
    const standaloneOne = JSON.stringify({
      version: 2,
      export_batch_id: "r7-standalone-1",
      notes: { s1: { text: "S1", tags: [], updatedAt: "2026-11-28T10:00:00Z" } },
      saved_views: [],
    });
    const standaloneTwo = JSON.stringify({
      version: 2,
      export_batch_id: "r7-standalone-2",
      notes: { s2: { text: "S2", tags: [], updatedAt: "2026-11-28T10:05:00Z" } },
      saved_views: [],
    });
    const mergedStandalone = importStudyWorkspaceSnapshotPayloads([
      { name: "s1.json", rawJson: standaloneOne },
      { name: "s2.json", rawJson: standaloneTwo },
    ]);
    expect(mergedStandalone.importedNotes).toBe(2);
    expect(readPersonalNote("s1")?.text).toBe("S1");
    expect(readPersonalNote("s2")?.text).toBe("S2");
  });
});

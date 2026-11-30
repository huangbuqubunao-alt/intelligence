import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readPersonalNote, savePersonalNote } from "./personalNotes";
import { ReaderPersonalNoteCard } from "./ReaderPersonalNoteCard";
import { UiLanguageProvider } from "./uiLanguage";
import { exportObsidianVaultBundle } from "./WorkspaceAiWidgets";
import { App } from "./App";

function okJson(payload: unknown): Promise<Response> {
  return Promise.resolve(
    new Response(JSON.stringify(payload), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

describe("UX Audit Remediation (2026-11-30 Chrome User Trial)", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem("yia.ui-language", "zh-CN");
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
  });

  it("P1-01 & P2-08: flushes dirty note draft synchronously on beforeunload/pagehide, pauses autosave during conflict, and merges shared prefixes & todos without duplication", () => {
    savePersonalNote("vid-p101", {
      text: "第一行公共正文\n- [ ] 共有待办",
      tags: ["研究"],
    });

    const { rerender } = render(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-p101" />
      </UiLanguageProvider>,
    );

    const textarea = screen.getByLabelText("我的思考与批注内容") as HTMLTextAreaElement;
    // Type immediately (status shows "正在保存…") and dispatch beforeunload BEFORE 280ms debounce expires
    fireEvent.change(textarea, {
      target: { value: "第一行公共正文\n- [ ] 共有待办\nSAVE-MARK-20" },
    });
    expect(screen.getByRole("status").textContent).toContain("正在保存");
    window.dispatchEvent(new Event("beforeunload"));
    expect(readPersonalNote("vid-p101")?.text).toContain("SAVE-MARK-20");

    // Simulate pagehide flush as well
    fireEvent.change(textarea, {
      target: { value: "第一行公共正文\n- [ ] 共有待办\nSAVE-MARK-20\nSAVE-MARK-21" },
    });
    window.dispatchEvent(new Event("pagehide"));
    expect(readPersonalNote("vid-p101")?.text).toContain("SAVE-MARK-21");

    // Cross-tab conflict: user starts local edit (dirty) while remote tab saves a different tail
    fireEvent.change(textarea, {
      target: { value: "第一行公共正文\n- [ ] 共有待办\nSAVE-MARK-20\nSAVE-MARK-21\n本地新增句B" },
    });
    savePersonalNote("vid-p101", {
      text: "第一行公共正文\n- [ ] 共有待办\nSAVE-MARK-20\nSAVE-MARK-21\n远端新增句A",
      tags: ["研究"],
    });
    window.dispatchEvent(
      new StorageEvent("storage", { key: "yia.personal-notes.v1" }),
    );
    rerender(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-p101" />
      </UiLanguageProvider>,
    );

    // Header must NOT say "正在保存…" during an active conflict
    expect(screen.getByRole("status").textContent).toContain("暂停自动保存");
    expect(screen.getByRole("alert").textContent).toContain("已暂停自动覆写");

    // Merge & keep both must preserve shared prefix & todo ONCE + keep both unique additions
    fireEvent.click(screen.getByRole("button", { name: "合并并保留两边" }));
    const merged = readPersonalNote("vid-p101")?.text ?? "";
    expect(merged).toContain("远端新增句A");
    expect(merged).toContain("本地新增句B");
    expect(merged.match(/第一行公共正文/g)).toHaveLength(1);
    expect(merged.match(/- \[ \] 共有待办/g)).toHaveLength(1);
  });

  it("P1-03: exportObsidianVaultBundle sends local personal_notes via POST so Obsidian vault ZIP includes user notes & todos", async () => {
    savePersonalNote("doc-temp-1", {
      text: "实测结论\n- [ ] 核对上午温差 8°C",
      tags: ["温度"],
    });
    const requests: Array<{ url: string; method?: string; body?: string }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
        requests.push({
          url: String(input),
          method: init?.method,
          body: typeof init?.body === "string" ? init.body : undefined,
        });
        return okJson({
          filename: "Obsidian-AI情报知识库-all-2026-11-30.zip",
          scope: "all",
          counts: { total_files: 4, video_notes: 1, topic_mocs: 1, personal_notes: 1 },
          archive_base64: "",
        });
      }),
    );

    const out = await exportObsidianVaultBundle("all");
    expect(out.totalFiles).toBe(4);
    expect(requests).toHaveLength(1);
    expect(requests[0].url).toContain("/workspace-ai/obsidian-bundle?scope=all");
    expect(requests[0].method).toBe("POST");
    const parsedBody = JSON.parse(requests[0].body ?? "{}") as {
      scope: string;
      personal_notes: Record<string, { text: string; tags: string[] }>;
    };
    expect(parsedBody.scope).toBe("all");
    expect(parsedBody.personal_notes["doc-temp-1"]?.text).toContain("- [ ] 核对上午温差 8°C");
    await waitFor(() => {
      expect(requests).toHaveLength(1);
    });
  });

  it("P2-10: Topics renders distilled local ai_topic_clusters even when native Intelligence topics are empty", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string) => {
        if (input.endsWith("/topics")) {
          return okJson({
            topics: [],
            ai_topic_clusters: [
              {
                name: "城市微气候测温",
                video_count: 2,
                avg_score: 8.4,
                latest_headline_zh: "树荫与日照表面温差达 8°C–9°C",
                latest_published_at: "2026-11-30T10:00:00Z",
                source_channels: ["本地文档"],
                video_ids: ["v1", "v2"],
              },
            ],
          });
        }
        if (input.endsWith("/research")) {
          return okJson({ research: [], total: 0, offset: 0, limit: 25 });
        }
        if (input.includes("/creator-following")) {
          return okJson({ available: false, reason_code: "DISABLED" });
        }
        return okJson({});
      }),
    );

    location.hash = "#Topics";
    render(<App />);

    expect(await screen.findByText("城市微气候测温")).toBeTruthy();
    expect(screen.getByText(/树荫与日照表面温差达 8°C–9°C/)).toBeTruthy();
    expect(screen.queryByText(/No Topics yet/i)).toBeNull();
  });
});

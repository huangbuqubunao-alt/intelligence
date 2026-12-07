import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { readPersonalNote, savePersonalNote } from "./personalNotes";
import { ReaderPersonalNoteCard } from "./ReaderPersonalNoteCard";
import { UiLanguageProvider, savedLanguage, useUiLanguage } from "./uiLanguage";
import {
  exportObsidianVaultBundle,
  WhisperQuickDownloadPanel,
  WorkspaceAiResearchPanel,
  WorkspaceVisualKeyframePanel,
} from "./WorkspaceAiWidgets";
import { ReaderMediaStage } from "./ReaderMediaStage";
import { FirstRunOnboarding, getOnboardingReturnStep } from "./Onboarding";
import { NativeLocalImport } from "./NativeLocalImport";
import { App, LIBRARY_CHANGED_STORAGE_KEY } from "./App";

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

  it("R2 P1-06: conflict merge preserves identical todos added under different headings while still deduping within same section", () => {
    savePersonalNote("vid-heading-conflict", {
      text: "公共标题",
      tags: [],
    });
    const { rerender } = render(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-conflict" />
      </UiLanguageProvider>,
    );
    const textarea = screen.getByLabelText("我的思考与批注内容") as HTMLTextAreaElement;
    fireEvent.change(textarea, {
      target: {
        value: "公共标题\n## 上午组\n- [ ] 各组校准\n## 午间组\n- [ ] 各组校准\n- [ ] 午间专有记录",
      },
    });
    savePersonalNote("vid-heading-conflict", {
      text: "公共标题\n## 上午组\n- [ ] 各组校准",
      tags: [],
    });
    window.dispatchEvent(new StorageEvent("storage", { key: "yia.personal-notes.v1" }));
    rerender(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-conflict" />
      </UiLanguageProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "合并并保留两边" }));
    const merged = readPersonalNote("vid-heading-conflict")?.text ?? "";
    expect(merged).toContain("## 上午组");
    expect(merged).toContain("## 午间组");
    expect(merged).toContain("- [ ] 午间专有记录");
    expect(merged.match(/- \[ \] 各组校准/g)).toHaveLength(2);

    // Also verify diverging branches where remote only has ## 上午组 and local only has ## 午间组
    cleanup();
    savePersonalNote("vid-heading-diverge", { text: "公共标题", tags: [] });
    const divergeRender = render(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-diverge" />
      </UiLanguageProvider>,
    );
    const ta2 = divergeRender.getByLabelText("我的思考与批注内容") as HTMLTextAreaElement;
    fireEvent.change(ta2, { target: { value: "公共标题\n## 午间组\n- [ ] 各组校准" } });
    savePersonalNote("vid-heading-diverge", {
      text: "公共标题\n## 上午组\n- [ ] 各组校准",
      tags: [],
    });
    window.dispatchEvent(new StorageEvent("storage", { key: "yia.personal-notes.v1" }));
    divergeRender.rerender(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-diverge" />
      </UiLanguageProvider>,
    );
    fireEvent.click(divergeRender.getByRole("button", { name: "合并并保留两边" }));
    const divergedMerged = readPersonalNote("vid-heading-diverge")?.text ?? "";
    expect(divergedMerged).toContain("## 上午组");
    expect(divergedMerged).toContain("## 午间组");
    expect(divergedMerged.match(/- \[ \] 各组校准/g)).toHaveLength(2);

    // Pre-seeded empty heading skeleton edited in reverse order: Tab B fills ## 午间组, Tab A fills ## 上午组
    cleanup();
    savePersonalNote("vid-heading-template-reverse", {
      text: "## 上午组\n## 午间组",
      tags: [],
    });
    const reverseRender = render(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-template-reverse" />
      </UiLanguageProvider>,
    );
    const ta3 = reverseRender.getByLabelText("我的思考与批注内容") as HTMLTextAreaElement;
    fireEvent.change(ta3, {
      target: { value: "## 上午组\n- [ ] 各组校准\n## 午间组" },
    });
    savePersonalNote("vid-heading-template-reverse", {
      text: "## 上午组\n## 午间组\n- [ ] 各组校准",
      tags: [],
    });
    window.dispatchEvent(new StorageEvent("storage", { key: "yia.personal-notes.v1" }));
    reverseRender.rerender(
      <UiLanguageProvider>
        <ReaderPersonalNoteCard videoId="vid-heading-template-reverse" />
      </UiLanguageProvider>,
    );
    fireEvent.click(reverseRender.getByRole("button", { name: "合并并保留两边" }));
    const templateMerged = readPersonalNote("vid-heading-template-reverse")?.text ?? "";
    expect(templateMerged.match(/^## 上午组$/gm)).toHaveLength(1);
    expect(templateMerged.match(/^## 午间组$/gm)).toHaveLength(1);
    expect(templateMerged.match(/- \[ \] 各组校准/g)).toHaveLength(2);
    expect(templateMerged).toBe("## 上午组\n- [ ] 各组校准\n## 午间组\n- [ ] 各组校准");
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

  it("P2-09: hides audio-visual fusion labels when transcript is empty and seeks video player on keyframe jump", () => {
    const onSeekSeconds = vi.fn();
    render(
      <UiLanguageProvider>
        <WorkspaceVisualKeyframePanel
          videoId="vid-local-1"
          isLocalVideo={true}
          ffmpegAvailable={true}
          onCompleted={vi.fn()}
          onSeekSeconds={onSeekSeconds}
          visualAnalysis={{
            video_id: "vid-local-1",
            visual_summary_zh: "仅基于关键画面可见结构整理。",
            visual_takeaways_zh: ["折线图展示 26°C 与 35°C。"],
            frame_count: 1,
            informative_frame_count: 1,
            provider: "ollama",
            model: "qwen3.5:9b",
            updated_at: "2026-11-30T10:00:00Z",
            frames: [
              {
                frame_index: 1,
                frame_id: "f01-5000",
                filename: "frame_01_00005000.jpg",
                timestamp_ms: 5000,
                timestamp_label: "00:05",
                selection_reason: "SCENE_CHANGE",
                frame_kind: "CHART",
                has_visual_info: true,
                title_zh: "午间温度折线图",
                visual_detail_zh: "显示 26°C 与 35°C。",
                transcript_fusion_zh: "无字幕，仅描述图表数值。",
                nearby_transcript: "",
                image_available: true,
                image_url: "/api/v1/workspace-ai/videos/vid-local-1/keyframes/f01-5000",
              },
            ],
          }}
        />
      </UiLanguageProvider>,
    );

    expect(screen.getByText("关键画面视觉解读（无字幕）")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /跳至 00:05 播放/ }));
    expect(onSeekSeconds).toHaveBeenCalledWith(5);

    fireEvent.click(screen.getByRole("button", { name: /午间温度折线图/ }));
    expect(screen.queryByText("音画融合：")).toBeNull();
    expect(screen.getByText("画面补充说明：")).toBeTruthy();

    const { container } = render(
      <ReaderMediaStage
        zhReader={true}
        provider="LOCAL"
        heroPosterUrl={null}
        isLocalMedia={true}
        isBilibili={false}
        isPlayableLocalVideo={true}
        isPlayableLocalAudio={false}
        localMediaSrc="/api/v1/videos/vid-local-1/media"
        playing={true}
        mediaErrorCode={null}
        seekTarget={{ seconds: 5, nonce: 1 }}
        onPlayStart={vi.fn()}
        onHidePlayer={vi.fn()}
        onMediaError={vi.fn()}
        onRetryMedia={vi.fn()}
      />,
    );
    const videoEl = container.querySelector("video") as HTMLVideoElement;
    expect(videoEl).toBeTruthy();
    Object.defineProperty(videoEl, "readyState", { value: 2, configurable: true });
    videoEl.play = vi.fn(() => Promise.resolve());
    fireEvent(videoEl, new Event("loadedmetadata"));
    expect(videoEl.currentTime).toBe(5);
  });

  it("P2-01 & P2-02: persists onboarding step across Continue and shows honest browser upload copy without contradictory alert", () => {
    render(
      <UiLanguageProvider>
        <FirstRunOnboarding
          onAddFollowing={vi.fn()}
          onSkip={vi.fn()}
          onOpenSetup={vi.fn()}
        />
      </UiLanguageProvider>,
    );
    expect(getOnboardingReturnStep()).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "继续" }));
    expect(getOnboardingReturnStep()).toBe(1);
    fireEvent.click(screen.getByRole("button", { name: "继续" }));
    expect(getOnboardingReturnStep()).toBe(2);

    cleanup();
    render(
      <UiLanguageProvider>
        <NativeLocalImport
          available={false}
          onClose={vi.fn()}
          onSaved={vi.fn()}
          onYouTube={vi.fn()}
          onUseBrowserUpload={vi.fn()}
          errors={{}}
        />
      </UiLanguageProvider>,
    );
    expect(screen.getByText(/当前为浏览器工作区模式/)).toBeTruthy();
    expect(screen.queryByText(/file contents are not uploaded through the browser/i)).toBeNull();
    expect(screen.queryByText(/请使用当前启动器重新打开/)).toBeNull();
  });

  it("P2-04 & R2 P1-05: shows Cancel button while asking across sources, aborts request, and notifies server cancellation", async () => {
    const cancelCalls: Array<{ url: string; headers?: HeadersInit }> = [];
    let sentClientRequestId = "";
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (input.includes("/workspace-ai/research/sessions")) {
          return okJson({
            sessions: [],
            can_ask: true,
            scope_options: {
              channels: [{ channel_key: "local", channel_name: "本地文档", count: 1 }],
              providers: ["LOCAL"],
              topic_clusters: [],
              videos: [
                {
                  video_id: "v1",
                  title: "上午温差测试记录",
                  channel_name: "本地文档",
                  provider: "LOCAL",
                  has_timed_transcript: false,
                },
              ],
            },
          });
        }
        if (input.endsWith("/workspace-ai/research/ask")) {
          const parsed = JSON.parse(String(init?.body ?? "{}"));
          sentClientRequestId = String(parsed.client_request_id ?? "");
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          });
        }
        if (input.includes("/workspace-ai/requests/") && input.endsWith("/cancel")) {
          cancelCalls.push({ url: input, headers: init?.headers });
          return okJson({ cancelled: true });
        }
        return okJson({});
      }),
    );

    render(
      <UiLanguageProvider>
        <WorkspaceAiResearchPanel onOpen={vi.fn()} />
      </UiLanguageProvider>,
    );

    const textarea = await screen.findByLabelText("跨视频提问") as HTMLTextAreaElement;
    await waitFor(() => expect(textarea.disabled).toBe(false));
    fireEvent.change(textarea, { target: { value: "上午和午间的温差对比？" } });
    fireEvent.click(screen.getByRole("button", { name: "AI 提问" }));

    const cancelBtn = await screen.findByRole("button", { name: "取消" });
    fireEvent.click(cancelBtn);
    expect(await screen.findByText("已取消本次跨来源提问。")).toBeTruthy();
    expect(sentClientRequestId).toMatch(/^qa-/);
    const matched = cancelCalls.find((c) => c.url.includes(sentClientRequestId));
    expect(matched).toBeTruthy();
    expect((matched?.headers as Record<string, string>)?.["X-YIA-Request"]).toBe("local-ui");
  });

  it("R2 P1-04 & P2-04b: WhisperQuickDownloadPanel syncs live progress on mount and reports missing runtime honestly", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string) => {
        if (input.endsWith("/workspace-ai/whisper/download-status")) {
          return okJson({
            state: "runtime_missing",
            model_id: "mlx-community/whisper-small-mlx",
            slug: "whisper-small-mlx",
            mirror: "cn_mirror",
            mirror_used: "https://hf-mirror.com",
            current_file: "权重已校验保存，但缺少 mlx-whisper 运行时",
            completed_files: 3,
            total_files: 3,
            completed_bytes: 1024,
            total_bytes: 1024,
            percent: 100,
            error: "语音模型权重已完整保存，但当前 Python 环境缺少 mlx-whisper 运行时，暂不可直接转写本地音视频。",
          });
        }
        return okJson({});
      }),
    );

    render(
      <UiLanguageProvider>
        <WhisperQuickDownloadPanel
          ready={false}
          runtimeInstalled={false}
          weightsReady={true}
          activeSlug="whisper-small-mlx"
        />
      </UiLanguageProvider>,
    );

    expect(await screen.findByText(/缺少运行时（仅已存权重/)).toBeTruthy();
    expect(screen.queryByText(/✅ 已就绪/)).toBeNull();
    expect(screen.getByRole("alert").textContent).toContain("缺少 mlx-whisper 运行时");
  });

  it("P2-06 & P2-07: Home shows personal study momentum even without Intelligence cards, and cross-tab storage triggers library reload", async () => {
    savePersonalNote("local-md-1", {
      text: "户外温差观察\n- [ ] 测量下午两点",
      tags: ["实验"],
    });
    let videosFetchCount = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string) => {
        if (input.endsWith("/dashboard")) {
          return okJson({
            intelligence: [],
            pinned_topics: [],
            needs_attention: [],
            weekly_v1: [],
            operations: { source_count: 1 },
          });
        }
        if (input.includes("/videos")) {
          videosFetchCount += 1;
          return okJson({ videos: [] });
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

    location.hash = "#Home";
    render(<App />);
    expect(await screen.findByText("知识沉淀进度")).toBeTruthy();
    expect(screen.getByText("测量下午两点")).toBeTruthy();

    const beforeCount = videosFetchCount;
    window.dispatchEvent(new StorageEvent("storage", { key: LIBRARY_CHANGED_STORAGE_KEY }));
    await waitFor(() => {
      expect(videosFetchCount).toBeGreaterThan(beforeCount);
    });
  });

  it("R2 P2-09: WorkspaceVisualKeyframePanel uses no-subtitle aria-label and supports Visual Cancel notification", async () => {
    render(
      <UiLanguageProvider>
        <WorkspaceVisualKeyframePanel
          videoId="vid-nosub-aria"
          isLocalVideo={true}
          ffmpegAvailable={true}
          onCompleted={vi.fn()}
          visualAnalysis={{
            video_id: "vid-nosub-aria",
            visual_summary_zh: "仅基于关键画面可见结构整理。",
            visual_takeaways_zh: ["包含图表"],
            frame_count: 1,
            informative_frame_count: 1,
            provider: "ollama",
            model: "qwen3.5:9b",
            updated_at: "2026-12-01T00:00:00Z",
            frames: [
              {
                frame_index: 1,
                frame_id: "f01-2000",
                filename: "frame_01.jpg",
                timestamp_ms: 2000,
                timestamp_label: "00:02",
                selection_reason: "SCENE_CHANGE",
                frame_kind: "CHART",
                has_visual_info: true,
                title_zh: "无字幕图表",
                visual_detail_zh: "包含温度曲线",
                transcript_fusion_zh: "无字幕画面补充说明",
                nearby_transcript: "",
                image_available: true,
                image_url: "/api/v1/workspace-ai/videos/vid-nosub-aria/keyframes/f01-2000",
              },
            ],
          }}
        />
      </UiLanguageProvider>,
    );
    expect(screen.getByRole("region", { name: "关键画面视觉分析（无字幕）" })).toBeTruthy();

    cleanup();
    const cancelCalls: string[] = [];
    let visReqId = "";
    vi.stubGlobal(
      "fetch",
      vi.fn((input: string, init?: RequestInit) => {
        if (input.includes("/visual-analysis") && init?.method === "POST") {
          const parsed = JSON.parse(String(init.body ?? "{}"));
          visReqId = String(parsed.client_request_id ?? "");
          return new Promise<Response>((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () => {
              reject(new DOMException("Aborted", "AbortError"));
            });
          });
        }
        if (input.includes("/workspace-ai/requests/") && input.endsWith("/cancel")) {
          cancelCalls.push(input);
          return okJson({ cancelled: true });
        }
        return okJson({});
      }),
    );

    render(
      <UiLanguageProvider>
        <WorkspaceVisualKeyframePanel
          videoId="vid-cancel-vis"
          isLocalVideo={true}
          ffmpegAvailable={true}
          onCompleted={vi.fn()}
          visualAnalysis={null}
        />
      </UiLanguageProvider>,
    );
    fireEvent.click(screen.getByRole("button", { name: "结合画面分析关键帧" }));
    const cancelBtn = await screen.findByRole("button", { name: "取消" });
    fireEvent.click(cancelBtn);
    expect(await screen.findByText("已取消本次关键画面分析。")).toBeTruthy();
    expect(visReqId).toMatch(/^vis-/);
    expect(cancelCalls.some((u) => u.includes(visReqId))).toBe(true);
  });

  it("Default UI language is English when localStorage has no saved preference, while respecting explicit zh-CN", () => {
    localStorage.clear();
    expect(savedLanguage()).toBe("en");

    function LanguageProbe() {
      const { language, t } = useUiLanguage();
      return (
        <div>
          <span data-testid="lang-code">{language}</span>
          <span>{t("Continue")}</span>
        </div>
      );
    }

    render(
      <UiLanguageProvider>
        <LanguageProbe />
      </UiLanguageProvider>,
    );
    expect(screen.getByTestId("lang-code").textContent).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(screen.getByText("Continue")).toBeTruthy();

    cleanup();
    localStorage.setItem("yia.ui-language", "zh-CN");
    expect(savedLanguage()).toBe("zh-CN");
    render(
      <UiLanguageProvider>
        <LanguageProbe />
      </UiLanguageProvider>,
    );
    expect(screen.getByTestId("lang-code").textContent).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(screen.getByText("继续")).toBeTruthy();
  });
});

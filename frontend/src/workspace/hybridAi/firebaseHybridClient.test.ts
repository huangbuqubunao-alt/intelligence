import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_CLOUD_MODEL,
  HYBRID_ON_DEVICE_CHAR_LIMIT,
  answerCrossVideoResearchHybrid,
  auditLocalNotePrivacyHybrid,
  chooseHybridModeForTask,
  clearHybridConfig,
  clearHybridTelemetry,
  getDefaultHybridConfig,
  isHybridConfigReady,
  loadHybridConfig,
  loadHybridTelemetry,
  parseChromeMajorVersion,
  parseFirebaseConfigSnippet,
  probeOnDeviceCapability,
  saveHybridConfig,
  summarizeHybridTelemetry,
  verifyVideoEvidenceHybrid,
  type FirebaseHybridConfig,
  type HybridSdkAdapter,
} from "./index";

function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.get(key) ?? null;
    },
    key(index: number) {
      return [...store.keys()][index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, value);
    },
  };
}

function makeReadyConfig(
  overrides: Partial<FirebaseHybridConfig> = {},
): FirebaseHybridConfig {
  return {
    enabled: true,
    apiKey: "AIzaSyTestKey123",
    projectId: "intelligence-hybrid-test",
    appId: "1:123456:web:abcdef",
    cloudModel: DEFAULT_CLOUD_MODEL,
    defaultMode: "prefer_on_device",
    ...overrides,
  };
}

describe("hybridAi storage & snippet parser", () => {
  let storage: Storage;

  beforeEach(() => {
    storage = createMemoryStorage();
    clearHybridConfig(storage);
    clearHybridTelemetry(storage);
  });

  it("defaults to disabled opt-in configuration", () => {
    const cfg = getDefaultHybridConfig();
    expect(cfg.enabled).toBe(false);
    expect(cfg.defaultMode).toBe("prefer_on_device");
    expect(cfg.cloudModel).toBe(DEFAULT_CLOUD_MODEL);
    expect(isHybridConfigReady(cfg)).toBe(false);
  });

  it("saves, loads, and clears hybrid config in storage", () => {
    const saved = saveHybridConfig(
      makeReadyConfig({
        apiKey: "  AIzaTrimmed  ",
        authDomain: "  demo.firebaseapp.com  ",
      }),
      storage,
    );
    expect(saved.apiKey).toBe("AIzaTrimmed");
    expect(isHybridConfigReady(saved)).toBe(true);

    const loaded = loadHybridConfig(storage);
    expect(loaded).toEqual(saved);

    clearHybridConfig(storage);
    expect(loadHybridConfig(storage).enabled).toBe(false);
  });

  it("parses both JSON and Firebase Console JS snippet without eval", () => {
    const fromJson = parseFirebaseConfigSnippet(
      '{"apiKey":"k1","projectId":"p1","appId":"a1","authDomain":"p1.firebaseapp.com"}',
    );
    expect(fromJson).toEqual({
      apiKey: "k1",
      projectId: "p1",
      appId: "a1",
      authDomain: "p1.firebaseapp.com",
    });

    const fromJs = parseFirebaseConfigSnippet(`
      // For Firebase JS SDK v7.20.0 and later
      const firebaseConfig = {
        apiKey: "AIzaConsoleKey",
        authDomain: "intel-demo.firebaseapp.com",
        projectId: "intel-demo",
        storageBucket: "intel-demo.firebasestorage.app",
        appId: "1:999:web:xyz"
      };
    `);
    expect(fromJs).toEqual({
      apiKey: "AIzaConsoleKey",
      authDomain: "intel-demo.firebaseapp.com",
      projectId: "intel-demo",
      appId: "1:999:web:xyz",
    });

    expect(parseFirebaseConfigSnippet("const x = 1;")).toBeNull();
  });
});

describe("probeOnDeviceCapability", () => {
  it("normalizes LanguageModel.availability states and Chrome major version", async () => {
    expect(
      parseChromeMajorVersion(
        "Mozilla/5.0 AppleWebKit/537.36 Chrome/157.0.8103.79 Safari/537.36",
      ),
    ).toBe(157);

    const available = await probeOnDeviceCapability({
      globalObj: { LanguageModel: { availability: async () => "available" } },
      navigatorObj: { userAgent: "Chrome/157.0.0.0", onLine: false },
    });
    expect(available.availability).toBe("available");
    expect(available.chromeVersion).toBe(157);
    expect(available.online).toBe(false);

    const downloadable = await probeOnDeviceCapability({
      globalObj: { LanguageModel: { availability: async () => "after-download" } },
      navigatorObj: { userAgent: "Chrome/140.0.0.0", onLine: true },
    });
    expect(downloadable.availability).toBe("downloadable");

    const downloading = await probeOnDeviceCapability({
      globalObj: { LanguageModel: { availability: async () => "downloading" } },
      navigatorObj: { userAgent: "Chrome/140.0.0.0", onLine: true },
    });
    expect(downloading.availability).toBe("downloading");
  });

  it("supports legacy ai.languageModel.capabilities and never throws when absent", async () => {
    const legacy = await probeOnDeviceCapability({
      globalObj: { ai: { languageModel: { capabilities: async () => ({ available: "readily" }) } } },
      navigatorObj: { userAgent: "Chrome/139.0.0.0", onLine: true },
    });
    expect(legacy.availability).toBe("available");

    const missing = await probeOnDeviceCapability({
      globalObj: {},
      navigatorObj: { userAgent: "Firefox/135.0", onLine: true },
    });
    expect(missing.availability).toBe("unavailable");
    expect(missing.chromeVersion).toBeNull();
  });
});

describe("chooseHybridModeForTask", () => {
  it("always locks privacy_audit to only_on_device regardless of override", () => {
    const decision = chooseHybridModeForTask({
      taskKind: "privacy_audit",
      totalChars: 500,
      sourceCount: 1,
      defaultMode: "only_in_cloud",
      modeOverride: "only_in_cloud",
    });
    expect(decision.mode).toBe("only_on_device");
  });

  it("prefers on-device for evidence_verify within limit and escalates multi-source cross_video_qa", () => {
    const evidence = chooseHybridModeForTask({
      taskKind: "evidence_verify",
      totalChars: 1200,
      sourceCount: 1,
      defaultMode: "prefer_on_device",
    });
    expect(evidence.mode).toBe("prefer_on_device");

    const multiVideo = chooseHybridModeForTask({
      taskKind: "cross_video_qa",
      totalChars: 2400,
      sourceCount: 3,
      defaultMode: "prefer_on_device",
    });
    expect(multiVideo.mode).toBe("prefer_in_cloud");

    const longContext = chooseHybridModeForTask({
      taskKind: "cross_video_qa",
      totalChars: HYBRID_ON_DEVICE_CHAR_LIMIT + 100,
      sourceCount: 2,
      defaultMode: "prefer_on_device",
    });
    expect(longContext.mode).toBe("prefer_in_cloud");
  });
});

describe("hybrid inference workflows & telemetry", () => {
  let storage: Storage;

  beforeEach(() => {
    storage = createMemoryStorage();
  });

  it("verifies fenced JSON evidence on-device and records cloud tokens saved", async () => {
    const adapter: HybridSdkAdapter = {
      generate: vi.fn().mockResolvedValue({
        inferenceSource: "on_device",
        text: [
          "```json",
          JSON.stringify({
            summary: "Speaker recommends local WAL caching [E1].",
            claims: [
              {
                claim: "SQLite WAL avoids blocking fast reads.",
                evidenceIds: ["E1", "E99"],
                verdict: "supported",
                quoteSnippet: "WAL mode keeps readers unblocked",
              },
            ],
          }),
          "```",
        ].join("\n"),
      }),
    };

    const result = await verifyVideoEvidenceHybrid({
      config: makeReadyConfig(),
      videoTitle: "Local-First Architecture",
      chunks: [
        { id: "E1", timestamp: "02:14", text: "WAL mode keeps readers unblocked." },
      ],
      adapter,
      storage,
    });

    expect(result.inferenceSource).toBe("on_device");
    expect(result.claims).toHaveLength(1);
    expect(result.claims[0].evidenceIds).toEqual(["E1"]);

    const summary = summarizeHybridTelemetry(loadHybridTelemetry(storage));
    expect(summary.totalRuns).toBe(1);
    expect(summary.onDeviceRuns).toBe(1);
    expect(summary.onDeviceHitRate).toBe(1);
    expect(summary.totalCloudTokensSaved).toBeGreaterThan(0);
  });

  it("gracefully falls back when on-device model returns plain non-JSON text", async () => {
    const adapter: HybridSdkAdapter = {
      generate: vi.fn().mockResolvedValue({
        inferenceSource: "on_device",
        text: "The claim matches [E1] directly.",
      }),
    };

    const result = await verifyVideoEvidenceHybrid({
      config: makeReadyConfig(),
      videoTitle: "Plain Fallback Test",
      chunks: [{ id: "E1", text: "Local models reduce API bills." }],
      adapter,
      storage,
    });

    expect(result.summary).toBe("The claim matches [E1] directly.");
    expect(result.claims[0].evidenceIds).toEqual(["E1"]);
    expect(result.claims[0].verdict).toBe("partial");
  });

  it("enforces only_on_device for privacy audit and refuses cloud fallback on failure", async () => {
    const generateSpy = vi.fn().mockRejectedValue(new Error("Nano not downloaded"));
    const failingAdapter: HybridSdkAdapter = { generate: generateSpy };

    await expect(
      auditLocalNotePrivacyHybrid({
        config: makeReadyConfig({ defaultMode: "only_in_cloud" }),
        noteTitle: "secrets.md",
        noteText: "OPENAI_API_KEY=sk-secret",
        adapter: failingAdapter,
        storage,
      }),
    ).rejects.toThrow(/ON_DEVICE_REQUIRED_ERROR/);

    expect(generateSpy).toHaveBeenCalledTimes(1);
    expect(generateSpy.mock.calls[0][0].mode).toBe("only_on_device");
  });

  it("escalates cross-video research to cloud, filters hallucinated citations, and aggregates telemetry", async () => {
    const generateSpy = vi
      .fn()
      .mockResolvedValueOnce({
        inferenceSource: "on_device",
        text: '{"summary":"Checked [E1]","claims":[]}',
      })
      .mockResolvedValueOnce({
        inferenceSource: "in_cloud",
        text: "Video A confirms zero telemetry [E1] while Video C covers WAL isolation [E3]. Ignore [E99].",
      });
    const adapter: HybridSdkAdapter = { generate: generateSpy };
    const cfg = makeReadyConfig();

    await verifyVideoEvidenceHybrid({
      config: cfg,
      videoTitle: "Video A",
      chunks: [{ id: "E1", text: "Zero telemetry by default." }],
      adapter,
      storage,
    });

    const crossRes = await answerCrossVideoResearchHybrid({
      config: cfg,
      question: "How do these videos cover privacy and storage?",
      chunks: [
        { id: "E1", videoTitle: "Video A", timestamp: "01:10", text: "Zero telemetry by default." },
        { id: "E2", videoTitle: "Video B", timestamp: "04:05", text: "Local Ollama keeps keys private." },
        { id: "E3", videoTitle: "Video C", timestamp: "09:30", text: "WAL isolation supports fast reads." },
      ],
      adapter,
      storage,
    });

    expect(crossRes.requestedMode).toBe("prefer_in_cloud");
    expect(crossRes.inferenceSource).toBe("in_cloud");
    expect(crossRes.citedEvidenceIds).toEqual(["E1", "E3"]);

    const summary = summarizeHybridTelemetry(loadHybridTelemetry(storage));
    expect(summary.totalRuns).toBe(2);
    expect(summary.onDeviceRuns).toBe(1);
    expect(summary.inCloudRuns).toBe(1);
    expect(summary.onDeviceHitRate).toBe(0.5);
  });
});

import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  DEFAULT_CLOUD_MODEL,
  HYBRID_ON_DEVICE_CHAR_LIMIT,
  answerCrossVideoResearchHybrid,
  appendHybridTelemetry,
  auditLocalNotePrivacyHybrid,
  chooseHybridModeForTask,
  clearHybridConfig,
  clearHybridTelemetry,
  configureAppCheckGlobals,
  ensureFirebaseAppCheck,
  getDefaultHybridConfig,
  isHybridConfigReady,
  loadHybridConfig,
  loadHybridTelemetry,
  parseChromeMajorVersion,
  parseFirebaseConfigSnippet,
  probeOnDeviceCapability,
  runHybridConnectionTest,
  saveHybridConfig,
  subscribeHybridConfigChange,
  subscribeHybridTelemetryChange,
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
    expect(DEFAULT_CLOUD_MODEL).toBe("gemini-3.5-flash-lite");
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

describe("App Check configuration & live event subscriptions", () => {
  let storage: Storage;

  beforeEach(() => {
    storage = createMemoryStorage();
    clearHybridConfig(storage);
    clearHybridTelemetry(storage);
  });

  it("defaults appCheckMode to disabled and persists sanitized App Check fields", () => {
    expect(getDefaultHybridConfig().appCheckMode).toBe("disabled");

    const saved = saveHybridConfig(
      makeReadyConfig({
        appCheckMode: "debug",
        appCheckDebugToken: "  debug-uuid-123  ",
        appCheckSiteKey: "  6LcTestSiteKey  ",
      }),
      storage,
    );
    expect(saved.appCheckMode).toBe("debug");
    expect(saved.appCheckDebugToken).toBe("debug-uuid-123");
    expect(saved.appCheckSiteKey).toBe("6LcTestSiteKey");

    const reloaded = loadHybridConfig(storage);
    expect(reloaded.appCheckMode).toBe("debug");
    expect(reloaded.appCheckDebugToken).toBe("debug-uuid-123");
    expect(reloaded.appCheckSiteKey).toBe("6LcTestSiteKey");
  });

  it("notifies config and telemetry subscribers on save/clear/append and unsubscribes cleanly", () => {
    const configSpy = vi.fn();
    const telemetrySpy = vi.fn();
    const unsubCfg = subscribeHybridConfigChange(configSpy);
    const unsubTel = subscribeHybridTelemetryChange(telemetrySpy);

    saveHybridConfig(makeReadyConfig(), storage);
    clearHybridConfig(storage);
    appendHybridTelemetry(
      {
        id: "t1",
        taskKind: "connection_test",
        requestedMode: "prefer_on_device",
        actualSource: "on_device",
        latencyMs: 42,
        estimatedCloudTokensSaved: 18,
        timestamp: new Date().toISOString(),
      },
      storage,
    );
    clearHybridTelemetry(storage);

    expect(configSpy).toHaveBeenCalledTimes(2);
    expect(telemetrySpy).toHaveBeenCalledTimes(2);

    unsubCfg();
    unsubTel();
    saveHybridConfig(makeReadyConfig(), storage);
    clearHybridTelemetry(storage);
    expect(configSpy).toHaveBeenCalledTimes(2);
    expect(telemetrySpy).toHaveBeenCalledTimes(2);
  });

  it("configures FIREBASE_APPCHECK_DEBUG_TOKEN global safely by mode", () => {
    const fakeGlobal: Record<string, unknown> = {};

    configureAppCheckGlobals(
      makeReadyConfig({ appCheckMode: "debug", appCheckDebugToken: "token-abc" }),
      fakeGlobal,
    );
    expect(fakeGlobal.FIREBASE_APPCHECK_DEBUG_TOKEN).toBe("token-abc");

    configureAppCheckGlobals(
      makeReadyConfig({ appCheckMode: "debug", appCheckDebugToken: "   " }),
      fakeGlobal,
    );
    expect(fakeGlobal.FIREBASE_APPCHECK_DEBUG_TOKEN).toBe(true);

    configureAppCheckGlobals(
      makeReadyConfig({ appCheckMode: "recaptcha_v3", appCheckSiteKey: "site-key" }),
      fakeGlobal,
    );
    expect("FIREBASE_APPCHECK_DEBUG_TOKEN" in fakeGlobal).toBe(false);
  });

  it("initializes App Check with CustomProvider in tokenless debug mode and ReCaptchaV3Provider when siteKey is provided", async () => {
    const initMock = vi.fn().mockReturnValue({ app: { name: "app-1" } });
    class FakeCustomProvider {
      options: unknown;
      constructor(options: unknown) {
        this.options = options;
      }
    }
    class FakeReCaptchaV3Provider {
      siteKey: string;
      constructor(siteKey: string) {
        this.siteKey = siteKey;
      }
    }
    const fakeMod = {
      initializeAppCheck: initMock,
      CustomProvider: FakeCustomProvider,
      ReCaptchaV3Provider: FakeReCaptchaV3Provider,
    };

    const disabledRes = await ensureFirebaseAppCheck(
      { name: "app-disabled" },
      makeReadyConfig({ appCheckMode: "disabled" }),
      fakeMod,
      {},
    );
    expect(disabledRes).toBe(false);
    expect(initMock).not.toHaveBeenCalled();

    const debugGlobal: Record<string, unknown> = {};
    const debugRes = await ensureFirebaseAppCheck(
      { name: "app-debug-only" },
      makeReadyConfig({ appCheckMode: "debug", appCheckDebugToken: "dbg-123" }),
      fakeMod,
      debugGlobal,
    );
    expect(debugRes).toBe(true);
    expect(debugGlobal.FIREBASE_APPCHECK_DEBUG_TOKEN).toBe("dbg-123");
    expect(initMock).toHaveBeenCalledTimes(1);
    expect(initMock.mock.calls[0][1].provider).toBeInstanceOf(FakeCustomProvider);
    expect(initMock.mock.calls[0][1].isTokenAutoRefreshEnabled).toBe(true);

    await expect(
      ensureFirebaseAppCheck(
        { name: "app-missing-key" },
        makeReadyConfig({ appCheckMode: "recaptcha_v3", appCheckSiteKey: "" }),
        fakeMod,
        {},
      ),
    ).rejects.toThrow(/APP_CHECK_SITE_KEY_MISSING/);

    const recaptchaRes = await ensureFirebaseAppCheck(
      { name: "app-recaptcha" },
      makeReadyConfig({ appCheckMode: "recaptcha_v3", appCheckSiteKey: "site-xyz" }),
      fakeMod,
      {},
    );
    expect(recaptchaRes).toBe(true);
    expect(initMock).toHaveBeenCalledTimes(2);
    expect(initMock.mock.calls[1][1].provider).toBeInstanceOf(FakeReCaptchaV3Provider);
    expect((initMock.mock.calls[1][1].provider as FakeReCaptchaV3Provider).siteKey).toBe("site-xyz");
  });

  it("runs a live hybrid connection probe and records connection_test telemetry", async () => {
    await expect(
      runHybridConnectionTest({
        config: getDefaultHybridConfig(),
        storage,
      }),
    ).rejects.toThrow(/HYBRID_AI_DISABLED/);

    const adapter: HybridSdkAdapter = {
      generate: vi.fn().mockResolvedValue({
        inferenceSource: "on_device",
        text: "HYBRID_OK",
      }),
    };

    const result = await runHybridConnectionTest({
      config: makeReadyConfig({ appCheckMode: "debug", appCheckDebugToken: "dbg-1" }),
      adapter,
      storage,
    });

    expect(result.ok).toBe(true);
    expect(result.inferenceSource).toBe("on_device");
    expect(result.replyPreview).toBe("HYBRID_OK");
    expect(result.appCheckMode).toBe("debug");

    const records = loadHybridTelemetry(storage);
    expect(records).toHaveLength(1);
    expect(records[0].taskKind).toBe("connection_test");
  });
});

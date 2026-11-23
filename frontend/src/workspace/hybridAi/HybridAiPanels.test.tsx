import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { UiLanguageProvider } from "../uiLanguage";
import {
  DEFAULT_CLOUD_MODEL,
  clearHybridConfig,
  clearHybridTelemetry,
  loadHybridConfig,
  saveHybridConfig,
  type HybridCapabilityReport,
  type HybridSdkAdapter,
  type ResearchHybridChunk,
} from "./index";
import {
  ContentHybridAiPanel,
  HybridAiSettingsPanel,
  HybridTelemetryBadge,
  HybridTelemetryStrip,
  ResearchHybridAiPanel,
} from "./index";

function renderWithLang(ui: React.ReactElement, lang: "en" | "zh-CN" = "en") {
  window.localStorage.setItem("yia.ui-language", lang);
  return render(<UiLanguageProvider>{ui}</UiLanguageProvider>);
}

const readyConfig = {
  enabled: true,
  apiKey: "AIzaReadyKey123",
  projectId: "intelligence-hybrid-2026",
  appId: "1:123456:web:abcdef",
  cloudModel: DEFAULT_CLOUD_MODEL,
  defaultMode: "prefer_on_device" as const,
  appCheckMode: "debug" as const,
  appCheckDebugToken: "dbg-token-001",
};

describe("HybridTelemetryBadge & HybridTelemetryStrip", () => {
  afterEach(() => {
    cleanup();
    window.localStorage.clear();
  });

  it("renders distinct badges for on_device and in_cloud execution with latency and App Check", () => {
    const { rerender } = renderWithLang(
      <HybridTelemetryBadge
        source="on_device"
        requestedMode="prefer_on_device"
        latencyMs={42}
        appCheckMode="debug"
      />,
    );
    expect(screen.getByText(/ON-DEVICE · Gemini Nano/)).toBeTruthy();
    expect(screen.getByText(/42 ms/)).toBeTruthy();
    expect(screen.getByText(/App Check: Debug/i)).toBeTruthy();

    rerender(
      <UiLanguageProvider>
        <HybridTelemetryBadge
          source="in_cloud"
          requestedMode="prefer_on_device"
          latencyMs={380}
          appCheckMode="recaptcha_v3"
          fallbackNote="Escalated to cloud Gemini."
        />
      </UiLanguageProvider>,
    );
    expect(screen.getByText(/IN-CLOUD · Gemini/)).toBeTruthy();
    expect(screen.getByText(/380 ms/)).toBeTruthy();
    expect(screen.getByText(/Escalated to cloud Gemini\./)).toBeTruthy();
  });

  it("renders summary telemetry metrics and clears on click", () => {
    const onClear = vi.fn();
    renderWithLang(
      <HybridTelemetryStrip
        summary={{
          totalRuns: 4,
          onDeviceRuns: 3,
          inCloudRuns: 1,
          onDeviceHitRate: 0.75,
          totalCloudTokensSaved: 1840,
          avgOnDeviceLatencyMs: 55,
          avgInCloudLatencyMs: 410,
          recent: [
            {
              id: "r1",
              taskKind: "evidence_verify",
              requestedMode: "prefer_on_device",
              actualSource: "on_device",
              latencyMs: 55,
              estimatedCloudTokensSaved: 620,
              timestamp: "2026-11-23T05:00:00.000Z",
            },
          ],
        }}
        onClear={onClear}
      />,
    );

    expect(screen.getByText("75%")).toBeTruthy();
    expect(screen.getByText("1,840")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Clear telemetry/i }));
    expect(onClear).toHaveBeenCalledTimes(1);
  });
});

describe("HybridAiSettingsPanel", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearHybridConfig();
    clearHybridTelemetry();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("probes on-device capability, parses console snippet, saves App Check config, and runs a live test", async () => {
    const probeMock = vi.fn<() => Promise<HybridCapabilityReport>>().mockResolvedValue({
      availability: "available",
      chromeVersion: 157,
      online: true,
      checkedAt: "2026-11-23T05:00:00.000Z",
      reason: "Chrome 157 W3C LanguageModel API reports Gemini Nano is ready on-device.",
    });
    const adapter: HybridSdkAdapter = {
      generate: vi.fn().mockResolvedValue({
        inferenceSource: "on_device",
        text: "HYBRID_OK",
      }),
    };

    renderWithLang(<HybridAiSettingsPanel probeFn={probeMock} adapter={adapter} />);

    expect(await screen.findByText(/Gemini Nano is ready/i)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Configure Hybrid AI/i }));

    const snippetInput = screen.getByLabelText(/Paste Firebase Console config snippet/i);
    fireEvent.change(snippetInput, {
      target: {
        value: `const firebaseConfig = {
          apiKey: "AIzaPasteKey",
          projectId: "p-hybrid-2026",
          appId: "1:777:web:888",
          authDomain: "p-hybrid-2026.firebaseapp.com"
        };`,
      },
    });
    fireEvent.click(screen.getByRole("button", { name: /Parse snippet/i }));

    expect((screen.getByLabelText(/Firebase API Key/i) as HTMLInputElement).value).toBe(
      "AIzaPasteKey",
    );

    const enableCheckbox = screen.getByRole("checkbox", {
      name: /Enable Firebase AI Logic Hybrid Inference/i,
    });
    fireEvent.click(enableCheckbox);

    fireEvent.change(screen.getByLabelText(/App Check protection/i), {
      target: { value: "debug" },
    });
    fireEvent.change(screen.getByLabelText(/App Check debug token/i), {
      target: { value: "dbg-token-999" },
    });

    fireEvent.click(screen.getByRole("button", { name: /Save Hybrid AI config/i }));

    const saved = loadHybridConfig();
    expect(saved.enabled).toBe(true);
    expect(saved.apiKey).toBe("AIzaPasteKey");
    expect(saved.projectId).toBe("p-hybrid-2026");
    expect(saved.appCheckMode).toBe("debug");
    expect(saved.appCheckDebugToken).toBe("dbg-token-999");

    fireEvent.click(screen.getByRole("button", { name: /Run live hybrid test/i }));

    await waitFor(() => {
      expect(screen.getByText(/HYBRID_OK/)).toBeTruthy();
    });
    expect(screen.getAllByText(/ON-DEVICE · Gemini Nano/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("100%")).toBeTruthy();
  });
});

describe("ContentHybridAiPanel", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearHybridConfig();
    clearHybridTelemetry();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("shows compact opt-in cue with #Settings link and no active actions when disabled", () => {
    renderWithLang(
      <ContentHybridAiPanel
        videoId="vid-1"
        videoTitle="SQLite WAL Deep Dive"
        evidenceChunks={[{ id: "E1", timestamp: "01:00", text: "WAL unblocks readers." }]}
      />,
    );

    const settingsLink = screen.getByRole("link", { name: /Enable in Settings/i });
    expect(settingsLink.getAttribute("href")).toBe("#Settings");
    expect(screen.queryByRole("button", { name: /Verify evidence/i })).toBeNull();
  });

  it("verifies grounded claims and enforces strict on-device privacy audit refusal", async () => {
    saveHybridConfig(readyConfig);
    const generateSpy = vi
      .fn()
      .mockResolvedValueOnce({
        inferenceSource: "on_device",
        text: JSON.stringify({
          summary: "Speaker endorses WAL isolation [E1].",
          claims: [
            {
              claim: "WAL keeps readers unblocked",
              evidenceIds: ["E1", "E99"],
              verdict: "supported",
              quoteSnippet: "WAL unblocks readers.",
            },
          ],
        }),
      })
      .mockRejectedValueOnce(new Error("Nano offline unavailable"));

    renderWithLang(
      <ContentHybridAiPanel
        videoId="vid-1"
        videoTitle="SQLite WAL Deep Dive"
        evidenceChunks={[{ id: "E1", timestamp: "01:00", text: "WAL unblocks readers." }]}
        defaultNoteText="Private token AIzaSecretXYZ inside draft note"
        adapter={{ generate: generateSpy }}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: /Verify evidence/i }));

    await waitFor(() => {
      expect(screen.getByText("WAL keeps readers unblocked")).toBeTruthy();
    });
    expect(screen.getByText(/ON-DEVICE · Gemini Nano/)).toBeTruthy();
    expect(screen.getByText("E1")).toBeTruthy();
    expect(screen.queryByText("E99")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: /On-Device Privacy Audit/i }));
    fireEvent.click(screen.getByRole("button", { name: /Audit privacy on-device/i }));

    await waitFor(() => {
      expect(screen.getByRole("alert").textContent).toContain("ON_DEVICE_REQUIRED_ERROR");
    });
  });
});

describe("ResearchHybridAiPanel", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearHybridConfig();
    clearHybridTelemetry();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("makes zero fetch calls when disabled", () => {
    const fetchSpy = vi.fn();
    vi.stubGlobal("fetch", fetchSpy);

    renderWithLang(<ResearchHybridAiPanel onOpen={vi.fn()} />);

    expect(screen.getByRole("link", { name: /Enable in Settings/i })).toBeTruthy();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("routes single-video queries on-device, escalates multi-video queries to cloud, and opens grounded citations", async () => {
    saveHybridConfig(readyConfig);
    const onOpen = vi.fn();
    const chunks: ResearchHybridChunk[] = [
      {
        id: "E1",
        videoId: "v1",
        evidenceId: "ev-1",
        videoTitle: "Video Alpha",
        timestamp: "00:45",
        text: "Zero telemetry by default preserves creator trust.",
      },
      {
        id: "E2",
        videoId: "v2",
        evidenceId: "ev-2",
        videoTitle: "Video Beta",
        timestamp: "03:10",
        text: "Local transcript indexing avoids repeated cloud tokenization.",
      },
      {
        id: "E3",
        videoId: "v3",
        evidenceId: "ev-3",
        videoTitle: "Video Gamma",
        timestamp: "07:20",
        text: "Cloud fallback handles multi-hour synthesis smoothly.",
      },
    ];

    const generateSpy = vi
      .fn()
      .mockResolvedValueOnce({
        inferenceSource: "on_device",
        text: "Video Alpha emphasizes zero telemetry [E1].",
      })
      .mockResolvedValueOnce({
        inferenceSource: "in_cloud",
        text: "Combining local privacy [E1] with cloud synthesis [E3] works best.",
      });

    renderWithLang(
      <ResearchHybridAiPanel
        onOpen={onOpen}
        adapter={{ generate: generateSpy }}
        loadSourcesAndChunks={async () => chunks}
      />,
    );

    const v1Checkbox = await screen.findByRole("checkbox", { name: /Video Alpha/i });
    const v2Checkbox = screen.getByRole("checkbox", { name: /Video Beta/i });
    const v3Checkbox = screen.getByRole("checkbox", { name: /Video Gamma/i });

    // Start with only 1 video selected -> prefer_on_device
    fireEvent.click(v1Checkbox);
    const questionBox = screen.getByLabelText(/Hybrid cross-video question/i);
    fireEvent.change(questionBox, { target: { value: "Why avoid telemetry?" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Hybrid AI/i }));

    await waitFor(() => {
      expect(screen.getByText(/Video Alpha emphasizes zero telemetry/)).toBeTruthy();
    });
    expect(generateSpy.mock.calls[0][0].mode).toBe("prefer_on_device");
    expect(screen.getByText(/ON-DEVICE · Gemini Nano/)).toBeTruthy();

    // Clicking clickable citation button calls onOpen(content, videoId, evidenceId)
    const citeBtn = screen.getByRole("button", { name: /\[E1\] Video Alpha/i });
    fireEvent.click(citeBtn);
    expect(onOpen).toHaveBeenCalledWith("content", "v1", "ev-1");

    // Select 2 more videos (total 3) -> escalates to prefer_in_cloud
    fireEvent.click(v2Checkbox);
    fireEvent.click(v3Checkbox);
    fireEvent.change(questionBox, { target: { value: "Compare local vs cloud architecture" } });
    fireEvent.click(screen.getByRole("button", { name: /Ask Hybrid AI/i }));

    await waitFor(() => {
      expect(screen.getByText(/Combining local privacy/)).toBeTruthy();
    });
    expect(generateSpy.mock.calls[1][0].mode).toBe("prefer_in_cloud");
    expect(screen.getByText(/IN-CLOUD · Gemini/)).toBeTruthy();
  });
});

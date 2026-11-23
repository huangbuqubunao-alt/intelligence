import type { FirebaseApp } from "firebase/app";
import {
  DEFAULT_CLOUD_MODEL,
  appendHybridTelemetry,
  isHybridConfigReady,
} from "./storage";
import type {
  CrossVideoHybridAnswer,
  EvidenceCheckResult,
  EvidenceChunkInput,
  FirebaseHybridConfig,
  HybridAppCheckMode,
  HybridConnectionTestResult,
  HybridInferenceSource,
  HybridRoutingMode,
  HybridTaskKind,
  HybridTelemetryRecord,
  PrivacyAuditResult,
  VerifiedClaimItem,
} from "./types";

export const HYBRID_ON_DEVICE_CHAR_LIMIT = 6000;
export const FIREBASE_HYBRID_APP_NAME = "yia-hybrid-ai";

/** Minimal structural subset of `firebase/app-check` for lazy loading and unit testing. */
export interface AppCheckModuleLike {
  initializeAppCheck(
    app: unknown,
    options: { provider: unknown; isTokenAutoRefreshEnabled?: boolean },
  ): unknown;
  CustomProvider: new (options: {
    getToken: () => Promise<{ token: string; expireTimeMillis: number }>;
  }) => unknown;
  ReCaptchaV3Provider: new (siteKey: string) => unknown;
}

const initializedAppCheckApps = new WeakSet<object>();

/** Minimal adapter interface isolating Firebase AI Logic SDK calls for testing and lazy loading. */
export interface HybridSdkAdapter {
  generate(params: {
    config: FirebaseHybridConfig;
    mode: HybridRoutingMode;
    prompt: string;
    systemInstruction: string;
    temperature?: number;
  }): Promise<{ text: string; inferenceSource: HybridInferenceSource }>;
}

interface CachedAppEntry {
  fingerprint: string;
  appName: string;
}

let cachedAppEntry: CachedAppEntry | null = null;

/** Computes a rough deterministic token estimate for on-device cloud-savings telemetry. */
export function estimateTokens(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) return 0;
  return Math.max(1, Math.ceil(trimmed.length / 3.5));
}

/** Normalizes SDK `InferenceSource` enum/string values into `HybridInferenceSource`. */
export function normalizeInferenceSource(raw: unknown): HybridInferenceSource {
  if (typeof raw !== "string") return "unknown";
  switch (raw.trim().toLowerCase()) {
    case "on_device":
    case "on-device":
      return "on_device";
    case "in_cloud":
    case "in-cloud":
      return "in_cloud";
    default:
      return "unknown";
  }
}

/**
 * Selects the optimal hybrid routing mode for a task while enforcing privacy and context rules.
 * `privacy_audit` always locks to `only_on_device` regardless of `modeOverride`.
 */
export function chooseHybridModeForTask(input: {
  taskKind: HybridTaskKind;
  totalChars: number;
  sourceCount: number;
  defaultMode: HybridRoutingMode;
  modeOverride?: HybridRoutingMode;
}): { mode: HybridRoutingMode; reason: string } {
  if (input.taskKind === "privacy_audit") {
    return {
      mode: "only_on_device",
      reason:
        "Privacy audit is locked to on-device execution; raw note text never leaves the browser.",
    };
  }

  if (input.modeOverride) {
    return {
      mode: input.modeOverride,
      reason: `User explicitly selected routing mode "${input.modeOverride}".`,
    };
  }

  if (input.defaultMode === "only_on_device") {
    return {
      mode: "only_on_device",
      reason: "Workspace default is locked to on-device execution.",
    };
  }

  if (
    input.taskKind === "cross_video_qa" &&
    (input.sourceCount >= 3 || input.totalChars > HYBRID_ON_DEVICE_CHAR_LIMIT)
  ) {
    return {
      mode: input.defaultMode === "only_in_cloud" ? "only_in_cloud" : "prefer_in_cloud",
      reason: `Multi-source cross-video context (${input.sourceCount} sources, ${input.totalChars} chars) exceeds the ${HYBRID_ON_DEVICE_CHAR_LIMIT}-char on-device budget; escalating to cloud Gemini with on-device fallback.`,
    };
  }

  if (
    input.taskKind === "evidence_verify" &&
    input.totalChars > HYBRID_ON_DEVICE_CHAR_LIMIT
  ) {
    return {
      mode: input.defaultMode === "only_in_cloud" ? "only_in_cloud" : "prefer_in_cloud",
      reason: `Transcript excerpt (${input.totalChars} chars) exceeds ${HYBRID_ON_DEVICE_CHAR_LIMIT} chars; escalating to cloud Gemini.`,
    };
  }

  if (input.defaultMode === "prefer_on_device") {
    return {
      mode: "prefer_on_device",
      reason: `Context (${input.totalChars} chars, ${input.sourceCount} source(s)) fits on-device Gemini Nano budget; running locally with cloud fallback.`,
    };
  }

  return {
    mode: input.defaultMode,
    reason: `Using configured workspace routing mode "${input.defaultMode}".`,
  };
}

/**
 * Applies or clears `globalThis.FIREBASE_APPCHECK_DEBUG_TOKEN` before `initializeAppCheck`
 * so local/demo environments can authenticate Firebase AI Logic with App Check debug tokens.
 */
export function configureAppCheckGlobals(
  config: FirebaseHybridConfig,
  globalObj?: Record<string, unknown>,
): void {
  const target =
    globalObj ??
    (typeof globalThis !== "undefined"
      ? (globalThis as unknown as Record<string, unknown>)
      : undefined);
  if (!target) return;

  const mode: HybridAppCheckMode = config.appCheckMode ?? "disabled";
  if (mode === "debug") {
    const token = config.appCheckDebugToken?.trim();
    target.FIREBASE_APPCHECK_DEBUG_TOKEN = token ? token : true;
    return;
  }

  delete target.FIREBASE_APPCHECK_DEBUG_TOKEN;
}

/**
 * Lazily activates Firebase App Check for the hybrid `FirebaseApp` when `appCheckMode`
 * is `"debug"` or `"recaptcha_v3"`. Uses a no-op `CustomProvider` when `"debug"` is active
 * without a reCAPTCHA site key so local/offline demos avoid external reCAPTCHA script loads.
 */
export async function ensureFirebaseAppCheck(
  firebaseApp: unknown,
  config: FirebaseHybridConfig,
  appCheckModule?: AppCheckModuleLike,
  globalObj?: Record<string, unknown>,
): Promise<boolean> {
  const mode: HybridAppCheckMode = config.appCheckMode ?? "disabled";
  if (mode === "disabled") {
    return false;
  }

  const appObj = firebaseApp && typeof firebaseApp === "object" ? firebaseApp : null;
  if (appObj && initializedAppCheckApps.has(appObj)) {
    return true;
  }

  const siteKey = config.appCheckSiteKey?.trim() ?? "";
  if (mode === "recaptcha_v3" && !siteKey) {
    throw new Error(
      "APP_CHECK_SITE_KEY_MISSING: Firebase App Check reCAPTCHA v3 mode requires a reCAPTCHA v3 site key.",
    );
  }

  configureAppCheckGlobals(config, globalObj);

  try {
    if (appCheckModule) {
      const provider = siteKey
        ? new appCheckModule.ReCaptchaV3Provider(siteKey)
        : new appCheckModule.CustomProvider({
            getToken: async () => ({
              token: "",
              expireTimeMillis: Date.now(),
            }),
          });
      appCheckModule.initializeAppCheck(firebaseApp, {
        provider,
        isTokenAutoRefreshEnabled: true,
      });
    } else {
      const mod = await import("firebase/app-check");
      const provider = siteKey
        ? new mod.ReCaptchaV3Provider(siteKey)
        : new mod.CustomProvider({
            getToken: async () => ({
              token: "",
              expireTimeMillis: Date.now(),
            }),
          });
      mod.initializeAppCheck(firebaseApp as FirebaseApp, {
        provider,
        isTokenAutoRefreshEnabled: true,
      });
    }
  } catch (err) {
    const code =
      err && typeof err === "object" && "code" in err
        ? String((err as { code?: unknown }).code ?? "")
        : "";
    if (!code.includes("already-initialized")) {
      throw err;
    }
  }

  if (appObj) {
    initializedAppCheckApps.add(appObj);
  }
  return true;
}

/**
 * Creates the production Firebase AI Logic hybrid adapter using lazy dynamic imports
 * so zero Firebase bytes execute until the user explicitly opts in.
 */
export function createFirebaseHybridAdapter(): HybridSdkAdapter {
  return {
    async generate({ config, mode, prompt, systemInstruction, temperature }) {
      if (!isHybridConfigReady(config)) {
        throw new Error(
          "HYBRID_AI_NOT_CONFIGURED: Enable Hybrid AI and provide Firebase apiKey, projectId, and appId first.",
        );
      }

      const [{ initializeApp, getApps, deleteApp }, aiModule] = await Promise.all([
        import("firebase/app"),
        import("firebase/ai"),
      ]);

      const fingerprint = [
        config.apiKey.trim(),
        config.projectId.trim(),
        config.appId.trim(),
        config.authDomain?.trim() ?? "",
        config.appCheckMode ?? "disabled",
        config.appCheckDebugToken?.trim() ?? "",
        config.appCheckSiteKey?.trim() ?? "",
      ].join("|");
      const existing = getApps().find((app) => app.name === FIREBASE_HYBRID_APP_NAME);

      let firebaseApp = existing;
      if (existing && cachedAppEntry?.fingerprint !== fingerprint) {
        await deleteApp(existing);
        firebaseApp = undefined;
      }

      if (!firebaseApp) {
        firebaseApp = initializeApp(
          {
            apiKey: config.apiKey.trim(),
            projectId: config.projectId.trim(),
            appId: config.appId.trim(),
            ...(config.authDomain?.trim() ? { authDomain: config.authDomain.trim() } : {}),
          },
          FIREBASE_HYBRID_APP_NAME,
        );
        cachedAppEntry = { fingerprint, appName: FIREBASE_HYBRID_APP_NAME };
      }

      if (config.appCheckMode && config.appCheckMode !== "disabled") {
        await ensureFirebaseAppCheck(firebaseApp, config);
      }

      const {
        getAI,
        getGenerativeModel,
        GoogleAIBackend,
        InferenceMode,
      } = aiModule;

      const sdkModeMap: Record<HybridRoutingMode, (typeof InferenceMode)[keyof typeof InferenceMode]> = {
        prefer_on_device: InferenceMode.PREFER_ON_DEVICE,
        only_on_device: InferenceMode.ONLY_ON_DEVICE,
        prefer_in_cloud: InferenceMode.PREFER_IN_CLOUD,
        only_in_cloud: InferenceMode.ONLY_IN_CLOUD,
      };

      const ai = getAI(firebaseApp, { backend: new GoogleAIBackend() });
      const trimmedSystem = systemInstruction.trim();
      const model = getGenerativeModel(ai, {
        mode: sdkModeMap[mode],
        ...(trimmedSystem
          ? {
              onDeviceParams: {
                createOptions: {
                  initialPrompts: [
                    {
                      role: "system",
                      content: [{ type: "text", value: trimmedSystem }],
                    },
                  ],
                },
              },
            }
          : {}),
        inCloudParams: {
          model: config.cloudModel.trim() || DEFAULT_CLOUD_MODEL,
          ...(trimmedSystem ? { systemInstruction: trimmedSystem } : {}),
          ...(typeof temperature === "number"
            ? { generationConfig: { temperature } }
            : {}),
        },
      });

      const result = await model.generateContent(prompt);
      const text = result.response.text();
      const inferenceSource = normalizeInferenceSource(result.response.inferenceSource);
      return { text, inferenceSource };
    },
  };
}

function nowMs(): number {
  return typeof performance !== "undefined" && typeof performance.now === "function"
    ? performance.now()
    : Date.now();
}

function createTelemetryRecord(params: {
  taskKind: HybridTaskKind;
  requestedMode: HybridRoutingMode;
  actualSource: HybridInferenceSource;
  latencyMs: number;
  promptChars: number;
  responseText: string;
  fallbackNote?: string;
}): HybridTelemetryRecord {
  const estimatedCloudTokensSaved =
    params.actualSource === "on_device"
      ? estimateTokens("x".repeat(params.promptChars)) + estimateTokens(params.responseText)
      : 0;

  return {
    id: `hyb_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
    taskKind: params.taskKind,
    requestedMode: params.requestedMode,
    actualSource: params.actualSource,
    latencyMs: Math.max(0, Math.round(params.latencyMs)),
    estimatedCloudTokensSaved,
    timestamp: new Date().toISOString(),
    ...(params.fallbackNote ? { fallbackNote: params.fallbackNote } : {}),
  };
}

function buildFallbackNote(
  requestedMode: HybridRoutingMode,
  actualSource: HybridInferenceSource,
): string | undefined {
  if (requestedMode === "prefer_on_device" && actualSource === "in_cloud") {
    return "On-device Gemini Nano was unavailable; Firebase AI Logic routed automatically to cloud Gemini.";
  }
  if (requestedMode === "prefer_in_cloud" && actualSource === "on_device") {
    return "Cloud Gemini was unavailable/offline; Firebase AI Logic fell back to on-device Gemini Nano.";
  }
  return undefined;
}

function stripJsonCodeFences(raw: string): string {
  const trimmed = raw.trim();
  const fenced = trimmed.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i);
  if (fenced) return fenced[1].trim();
  const firstBrace = trimmed.indexOf("{");
  const lastBrace = trimmed.lastIndexOf("}");
  if (firstBrace >= 0 && lastBrace > firstBrace) {
    return trimmed.slice(firstBrace, lastBrace + 1);
  }
  return trimmed;
}

function parseJsonObject(raw: string): Record<string, unknown> | null {
  try {
    const parsed = JSON.parse(stripJsonCodeFences(raw));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

function formatEvidenceBlock(chunks: readonly EvidenceChunkInput[]): string {
  return chunks
    .map((chunk) => {
      const meta = [chunk.videoTitle, chunk.timestamp].filter(Boolean).join(" @ ");
      const header = meta ? `[${chunk.id}] (${meta})` : `[${chunk.id}]`;
      return `${header}: ${chunk.text.trim()}`;
    })
    .join("\n");
}

function extractValidEvidenceIds(
  text: string,
  validIds: ReadonlySet<string>,
): string[] {
  const seen = new Set<string>();
  const matches = text.matchAll(/\[([A-Za-z0-9_-]+)\]/g);
  for (const match of matches) {
    const id = match[1];
    if (validIds.has(id)) {
      seen.add(id);
    }
  }
  return [...seen];
}

function assertEnabledConfig(config: FirebaseHybridConfig): void {
  if (!config.enabled) {
    throw new Error("HYBRID_AI_DISABLED: Opt-in Hybrid AI mode is disabled.");
  }
}

/**
 * Verifies claims or extracts grounded takeaways from numbered `[E#]` transcript chunks,
 * preferring on-device execution when within budget and recording routing telemetry.
 */
export async function verifyVideoEvidenceHybrid(params: {
  config: FirebaseHybridConfig;
  videoTitle: string;
  chunks: readonly EvidenceChunkInput[];
  question?: string;
  modeOverride?: HybridRoutingMode;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
}): Promise<EvidenceCheckResult> {
  assertEnabledConfig(params.config);
  const evidenceText = formatEvidenceBlock(params.chunks);
  const validIds = new Set(params.chunks.map((c) => c.id));
  const decision = chooseHybridModeForTask({
    taskKind: "evidence_verify",
    totalChars: evidenceText.length,
    sourceCount: 1,
    defaultMode: params.config.defaultMode,
    modeOverride: params.modeOverride,
  });

  const systemInstruction =
    "You are an evidence-grounded research verifier. Only use the provided numbered evidence chunks [E#]. Never invent timestamps or quotes. Return strictly valid JSON.";
  const prompt = [
    `Video Title: ${params.videoTitle}`,
    params.question?.trim() ? `Focus Question: ${params.question.trim()}` : "",
    "Evidence Chunks:",
    evidenceText,
    "",
    "Respond with JSON matching:",
    `{"summary":"concise grounded summary","claims":[{"claim":"verified statement","evidenceIds":["E1"],"verdict":"supported|partial|unsupported","quoteSnippet":"short verbatim quote"}]}`,
  ]
    .filter(Boolean)
    .join("\n");

  const adapter = params.adapter ?? createFirebaseHybridAdapter();
  const started = nowMs();
  const res = await adapter.generate({
    config: params.config,
    mode: decision.mode,
    prompt,
    systemInstruction,
    temperature: 0.2,
  });
  const latencyMs = Math.max(0, Math.round(nowMs() - started));
  const fallbackNote = buildFallbackNote(decision.mode, res.inferenceSource);

  appendHybridTelemetry(
    createTelemetryRecord({
      taskKind: "evidence_verify",
      requestedMode: decision.mode,
      actualSource: res.inferenceSource,
      latencyMs,
      promptChars: prompt.length,
      responseText: res.text,
      fallbackNote,
    }),
    params.storage,
  );

  const parsed = parseJsonObject(res.text);
  const rawClaims = Array.isArray(parsed?.claims) ? parsed.claims : [];
  const claims: VerifiedClaimItem[] = [];

  for (const entry of rawClaims) {
    if (!entry || typeof entry !== "object") continue;
    const obj = entry as Record<string, unknown>;
    const claimText = typeof obj.claim === "string" ? obj.claim.trim() : "";
    if (!claimText) continue;
    const ids = Array.isArray(obj.evidenceIds)
      ? obj.evidenceIds
          .filter((id): id is string => typeof id === "string" && validIds.has(id.trim()))
          .map((id) => id.trim())
      : [];
    const verdictRaw = typeof obj.verdict === "string" ? obj.verdict.toLowerCase() : "";
    const verdict: VerifiedClaimItem["verdict"] =
      verdictRaw === "supported" || verdictRaw === "partial" || verdictRaw === "unsupported"
        ? verdictRaw
        : ids.length > 0
          ? "supported"
          : "unsupported";
    claims.push({
      claim: claimText,
      evidenceIds: ids,
      verdict,
      quoteSnippet:
        typeof obj.quoteSnippet === "string" ? obj.quoteSnippet.trim() : "",
    });
  }

  const summary =
    typeof parsed?.summary === "string" && parsed.summary.trim()
      ? parsed.summary.trim()
      : res.text.trim();

  if (claims.length === 0 && summary) {
    claims.push({
      claim: summary,
      evidenceIds: extractValidEvidenceIds(res.text, validIds),
      verdict: validIds.size > 0 ? "partial" : "unsupported",
      quoteSnippet: "",
    });
  }

  return {
    claims,
    summary,
    rawText: res.text,
    requestedMode: decision.mode,
    inferenceSource: res.inferenceSource,
    latencyMs,
    ...(fallbackNote ? { fallbackNote } : {}),
  };
}

/**
 * Strictly screens a local Markdown/text note for sensitive credentials or PII on-device.
 * Never falls back to cloud; throws `ON_DEVICE_REQUIRED_ERROR` if on-device execution fails.
 */
export async function auditLocalNotePrivacyHybrid(params: {
  config: FirebaseHybridConfig;
  noteTitle: string;
  noteText: string;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
}): Promise<PrivacyAuditResult> {
  assertEnabledConfig(params.config);
  const clippedNote = params.noteText.slice(0, HYBRID_ON_DEVICE_CHAR_LIMIT);
  const systemInstruction =
    "You are an on-device privacy & secret scanner. Inspect the note for API keys, tokens, emails, phone numbers, or private paths. Return strictly valid JSON.";
  const prompt = [
    `Note Title: ${params.noteTitle}`,
    "Note Content:",
    clippedNote,
    "",
    "Respond with JSON matching:",
    `{"containsSensitiveInfo":true,"riskLevel":"low|medium|high","findings":["short description"],"redactedPreview":"safe snippet"}`,
  ].join("\n");

  const adapter = params.adapter ?? createFirebaseHybridAdapter();
  const started = nowMs();
  let res: { text: string; inferenceSource: HybridInferenceSource };
  try {
    res = await adapter.generate({
      config: params.config,
      mode: "only_on_device",
      prompt,
      systemInstruction,
      temperature: 0.1,
    });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    throw new Error(
      `ON_DEVICE_REQUIRED_ERROR: Local privacy audit requires on-device Gemini Nano and refused cloud fallback (${detail}).`,
    );
  }

  if (res.inferenceSource === "in_cloud") {
    throw new Error(
      "ON_DEVICE_REQUIRED_ERROR: Adapter reported cloud execution for a strict on-device privacy audit.",
    );
  }

  const latencyMs = Math.max(0, Math.round(nowMs() - started));
  appendHybridTelemetry(
    createTelemetryRecord({
      taskKind: "privacy_audit",
      requestedMode: "only_on_device",
      actualSource: res.inferenceSource,
      latencyMs,
      promptChars: prompt.length,
      responseText: res.text,
    }),
    params.storage,
  );

  const parsed = parseJsonObject(res.text);
  const findings = Array.isArray(parsed?.findings)
    ? parsed.findings
        .filter((item): item is string => typeof item === "string" && Boolean(item.trim()))
        .map((item) => item.trim())
    : [];
  const riskRaw = typeof parsed?.riskLevel === "string" ? parsed.riskLevel.toLowerCase() : "";
  const riskLevel: PrivacyAuditResult["riskLevel"] =
    riskRaw === "low" || riskRaw === "medium" || riskRaw === "high"
      ? riskRaw
      : findings.length > 0
        ? "medium"
        : "low";

  return {
    containsSensitiveInfo:
      typeof parsed?.containsSensitiveInfo === "boolean"
        ? parsed.containsSensitiveInfo
        : findings.length > 0,
    riskLevel,
    findings,
    redactedPreview:
      typeof parsed?.redactedPreview === "string" && parsed.redactedPreview.trim()
        ? parsed.redactedPreview.trim()
        : res.text.trim(),
    rawText: res.text,
    requestedMode: "only_on_device",
    inferenceSource: res.inferenceSource,
    latencyMs,
  };
}

/**
 * Answers cross-video research queries using numbered `[E#]` evidence chunks,
 * automatically escalating multi-source/long-context queries to cloud Gemini while
 * filtering citations strictly to real input evidence IDs.
 */
export async function answerCrossVideoResearchHybrid(params: {
  config: FirebaseHybridConfig;
  question: string;
  chunks: readonly EvidenceChunkInput[];
  modeOverride?: HybridRoutingMode;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
}): Promise<CrossVideoHybridAnswer> {
  assertEnabledConfig(params.config);
  const evidenceText = formatEvidenceBlock(params.chunks);
  const validIds = new Set(params.chunks.map((c) => c.id));
  const uniqueSources = new Set(
    params.chunks.map((c) => c.videoTitle?.trim() || c.id),
  );
  const decision = chooseHybridModeForTask({
    taskKind: "cross_video_qa",
    totalChars: evidenceText.length,
    sourceCount: uniqueSources.size,
    defaultMode: params.config.defaultMode,
    modeOverride: params.modeOverride,
  });

  const systemInstruction =
    "You are an evidence-grounded cross-video research assistant. Answer ONLY from the provided [E#] evidence chunks and cite sources inline as [E1], [E2], etc. Never fabricate evidence IDs or claims.";
  const prompt = [
    `Research Question: ${params.question.trim()}`,
    "",
    "Grounded Evidence Pool:",
    evidenceText,
  ].join("\n");

  const adapter = params.adapter ?? createFirebaseHybridAdapter();
  const started = nowMs();
  const res = await adapter.generate({
    config: params.config,
    mode: decision.mode,
    prompt,
    systemInstruction,
    temperature: 0.3,
  });
  const latencyMs = Math.max(0, Math.round(nowMs() - started));
  const fallbackNote = buildFallbackNote(decision.mode, res.inferenceSource);

  appendHybridTelemetry(
    createTelemetryRecord({
      taskKind: "cross_video_qa",
      requestedMode: decision.mode,
      actualSource: res.inferenceSource,
      latencyMs,
      promptChars: prompt.length,
      responseText: res.text,
      fallbackNote,
    }),
    params.storage,
  );

  return {
    answer: res.text.trim(),
    citedEvidenceIds: extractValidEvidenceIds(res.text, validIds),
    routingReason: decision.reason,
    requestedMode: decision.mode,
    inferenceSource: res.inferenceSource,
    latencyMs,
    ...(fallbackNote ? { fallbackNote } : {}),
  };
}

/**
 * Runs a tiny end-to-end Firebase AI Logic Hybrid Inference connectivity probe
 * (verifying App Check + Gemini Nano / cloud fallback routing) and logs telemetry.
 */
export async function runHybridConnectionTest(params: {
  config: FirebaseHybridConfig;
  modeOverride?: HybridRoutingMode;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
}): Promise<HybridConnectionTestResult> {
  assertEnabledConfig(params.config);
  const requestedMode = params.modeOverride ?? params.config.defaultMode;
  const prompt = "Health check: reply with HYBRID_OK.";
  const systemInstruction = "Reply concisely with HYBRID_OK.";
  const adapter = params.adapter ?? createFirebaseHybridAdapter();

  const started = nowMs();
  const res = await adapter.generate({
    config: params.config,
    mode: requestedMode,
    prompt,
    systemInstruction,
    temperature: 0,
  });
  const latencyMs = Math.max(0, Math.round(nowMs() - started));
  const fallbackNote = buildFallbackNote(requestedMode, res.inferenceSource);

  appendHybridTelemetry(
    createTelemetryRecord({
      taskKind: "connection_test",
      requestedMode,
      actualSource: res.inferenceSource,
      latencyMs,
      promptChars: prompt.length,
      responseText: res.text,
      fallbackNote,
    }),
    params.storage,
  );

  return {
    ok: true,
    requestedMode,
    inferenceSource: res.inferenceSource,
    latencyMs,
    replyPreview: res.text.trim().slice(0, 120) || "HYBRID_OK",
    appCheckMode: params.config.appCheckMode ?? "disabled",
    ...(fallbackNote ? { fallbackNote } : {}),
  };
}

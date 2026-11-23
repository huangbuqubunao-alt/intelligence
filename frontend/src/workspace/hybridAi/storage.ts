import type {
  FirebaseHybridConfig,
  HybridAppCheckMode,
  HybridRoutingMode,
  HybridTelemetryRecord,
  HybridTelemetrySummary,
} from "./types";

export const HYBRID_CONFIG_STORAGE_KEY = "yia.hybrid-ai.config.v1";
export const HYBRID_TELEMETRY_STORAGE_KEY = "yia.hybrid-ai.telemetry.v1";
export const HYBRID_CONFIG_EVENT = "yia:hybrid-config-changed";
export const HYBRID_TELEMETRY_EVENT = "yia:hybrid-telemetry-changed";
export const HYBRID_TELEMETRY_MAX_RECORDS = 50;
export const DEFAULT_CLOUD_MODEL = "gemini-3.5-flash-lite";

const VALID_MODES: readonly HybridRoutingMode[] = [
  "prefer_on_device",
  "only_on_device",
  "prefer_in_cloud",
  "only_in_cloud",
];

const VALID_APP_CHECK_MODES: readonly HybridAppCheckMode[] = [
  "disabled",
  "debug",
  "recaptcha_v3",
];

function resolveDefaultStorage(): Storage | null {
  try {
    return typeof window !== "undefined" && window.localStorage
      ? window.localStorage
      : null;
  } catch {
    return null;
  }
}

function readEnvValue(name: string): string {
  try {
    const env = (import.meta as { env?: Record<string, unknown> }).env;
    const value = env?.[name];
    return typeof value === "string" ? value.trim() : "";
  } catch {
    return "";
  }
}

function normalizeRoutingMode(value: unknown): HybridRoutingMode {
  return typeof value === "string" &&
    (VALID_MODES as readonly string[]).includes(value)
    ? (value as HybridRoutingMode)
    : "prefer_on_device";
}

function normalizeAppCheckMode(value: unknown): HybridAppCheckMode {
  return typeof value === "string" &&
    (VALID_APP_CHECK_MODES as readonly string[]).includes(value)
    ? (value as HybridAppCheckMode)
    : "disabled";
}

function dispatchHybridEvent(eventName: string): void {
  try {
    if (typeof window !== "undefined" && typeof window.dispatchEvent === "function") {
      window.dispatchEvent(new Event(eventName));
    }
  } catch {
    // Non-browser environment; ignore event dispatch errors.
  }
}

/** Subscribes to live hybrid config updates (same-tab CustomEvent + cross-tab StorageEvent). */
export function subscribeHybridConfigChange(listener: () => void): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
    return () => {};
  }
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === HYBRID_CONFIG_STORAGE_KEY) {
      listener();
    }
  };
  window.addEventListener(HYBRID_CONFIG_EVENT, listener);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(HYBRID_CONFIG_EVENT, listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** Subscribes to live hybrid telemetry updates (same-tab CustomEvent + cross-tab StorageEvent). */
export function subscribeHybridTelemetryChange(listener: () => void): () => void {
  if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
    return () => {};
  }
  const onStorage = (event: StorageEvent) => {
    if (event.key === null || event.key === HYBRID_TELEMETRY_STORAGE_KEY) {
      listener();
    }
  };
  window.addEventListener(HYBRID_TELEMETRY_EVENT, listener);
  window.addEventListener("storage", onStorage);
  return () => {
    window.removeEventListener(HYBRID_TELEMETRY_EVENT, listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** Returns the default opt-in Firebase hybrid configuration (disabled unless configured). */
export function getDefaultHybridConfig(): FirebaseHybridConfig {
  const authDomain = readEnvValue("VITE_FIREBASE_AUTH_DOMAIN");
  const envDebugToken = readEnvValue("VITE_FIREBASE_APPCHECK_DEBUG_TOKEN");
  const envSiteKey = readEnvValue("VITE_FIREBASE_APPCHECK_SITE_KEY");
  const rawAppCheckMode = readEnvValue("VITE_FIREBASE_APPCHECK_MODE");
  const appCheckMode: HybridAppCheckMode = rawAppCheckMode
    ? normalizeAppCheckMode(rawAppCheckMode)
    : envDebugToken
      ? "debug"
      : envSiteKey
        ? "recaptcha_v3"
        : "disabled";
  return {
    enabled: false,
    apiKey: readEnvValue("VITE_FIREBASE_API_KEY"),
    projectId: readEnvValue("VITE_FIREBASE_PROJECT_ID"),
    appId: readEnvValue("VITE_FIREBASE_APP_ID"),
    ...(authDomain ? { authDomain } : {}),
    cloudModel: readEnvValue("VITE_FIREBASE_CLOUD_MODEL") || DEFAULT_CLOUD_MODEL,
    defaultMode: "prefer_on_device",
    appCheckMode,
    ...(envDebugToken ? { appCheckDebugToken: envDebugToken } : {}),
    ...(envSiteKey ? { appCheckSiteKey: envSiteKey } : {}),
  };
}

/** Loads persisted hybrid configuration from localStorage, falling back to safe defaults. */
export function loadHybridConfig(storage?: Storage | null): FirebaseHybridConfig {
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  const fallback = getDefaultHybridConfig();
  if (!target) return fallback;
  try {
    const raw = target.getItem(HYBRID_CONFIG_STORAGE_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<FirebaseHybridConfig>;
    const authDomain =
      typeof parsed.authDomain === "string" && parsed.authDomain.trim()
        ? parsed.authDomain.trim()
        : fallback.authDomain;
    const appCheckDebugToken =
      typeof parsed.appCheckDebugToken === "string"
        ? parsed.appCheckDebugToken.trim() || undefined
        : fallback.appCheckDebugToken;
    const appCheckSiteKey =
      typeof parsed.appCheckSiteKey === "string"
        ? parsed.appCheckSiteKey.trim() || undefined
        : fallback.appCheckSiteKey;
    return {
      enabled: Boolean(parsed.enabled),
      apiKey: typeof parsed.apiKey === "string" ? parsed.apiKey.trim() : fallback.apiKey,
      projectId:
        typeof parsed.projectId === "string" ? parsed.projectId.trim() : fallback.projectId,
      appId: typeof parsed.appId === "string" ? parsed.appId.trim() : fallback.appId,
      ...(authDomain ? { authDomain } : {}),
      cloudModel:
        typeof parsed.cloudModel === "string" && parsed.cloudModel.trim()
          ? parsed.cloudModel.trim()
          : fallback.cloudModel,
      defaultMode: normalizeRoutingMode(parsed.defaultMode),
      appCheckMode: normalizeAppCheckMode(parsed.appCheckMode ?? fallback.appCheckMode),
      ...(appCheckDebugToken ? { appCheckDebugToken } : {}),
      ...(appCheckSiteKey ? { appCheckSiteKey } : {}),
    };
  } catch {
    return fallback;
  }
}

/** Persists sanitized hybrid configuration into localStorage. */
export function saveHybridConfig(
  config: FirebaseHybridConfig,
  storage?: Storage | null,
): FirebaseHybridConfig {
  const debugToken = config.appCheckDebugToken?.trim();
  const siteKey = config.appCheckSiteKey?.trim();
  const normalized: FirebaseHybridConfig = {
    enabled: Boolean(config.enabled),
    apiKey: config.apiKey.trim(),
    projectId: config.projectId.trim(),
    appId: config.appId.trim(),
    ...(config.authDomain?.trim() ? { authDomain: config.authDomain.trim() } : {}),
    cloudModel: config.cloudModel.trim() || DEFAULT_CLOUD_MODEL,
    defaultMode: normalizeRoutingMode(config.defaultMode),
    appCheckMode: normalizeAppCheckMode(config.appCheckMode),
    ...(debugToken ? { appCheckDebugToken: debugToken } : {}),
    ...(siteKey ? { appCheckSiteKey: siteKey } : {}),
  };
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  if (target) {
    target.setItem(HYBRID_CONFIG_STORAGE_KEY, JSON.stringify(normalized));
  }
  dispatchHybridEvent(HYBRID_CONFIG_EVENT);
  return normalized;
}

/** Clears persisted hybrid configuration from localStorage. */
export function clearHybridConfig(storage?: Storage | null): void {
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  target?.removeItem(HYBRID_CONFIG_STORAGE_KEY);
  dispatchHybridEvent(HYBRID_CONFIG_EVENT);
}

/** Returns true only when hybrid inference is explicitly enabled and Firebase keys are present. */
export function isHybridConfigReady(config: FirebaseHybridConfig): boolean {
  return Boolean(
    config.enabled &&
      config.apiKey.trim() &&
      config.projectId.trim() &&
      config.appId.trim(),
  );
}

/**
 * Extracts `apiKey`, `projectId`, `appId`, and `authDomain` from either JSON or
 * a raw JS snippet pasted from the Firebase Console (`const firebaseConfig = { ... };`)
 * without using eval or dynamic code execution.
 */
export function parseFirebaseConfigSnippet(
  raw: string,
): Partial<FirebaseHybridConfig> | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;

  try {
    const parsed = JSON.parse(trimmed) as Record<string, unknown>;
    if (parsed && typeof parsed === "object") {
      return pickSnippetFields({
        apiKey: parsed.apiKey,
        projectId: parsed.projectId,
        appId: parsed.appId,
        authDomain: parsed.authDomain,
      });
    }
  } catch {
    // Fall through to safe regex extraction for JS object literal snippets.
  }

  const extractField = (field: string): string | undefined => {
    const re = new RegExp(`(?:["']?${field}["']?)\\s*:\\s*(["'])([^"'\\r\\n]+)\\1`);
    const match = trimmed.match(re);
    return match?.[2]?.trim() || undefined;
  };

  return pickSnippetFields({
    apiKey: extractField("apiKey"),
    projectId: extractField("projectId"),
    appId: extractField("appId"),
    authDomain: extractField("authDomain"),
  });
}

function pickSnippetFields(input: {
  apiKey?: unknown;
  projectId?: unknown;
  appId?: unknown;
  authDomain?: unknown;
}): Partial<FirebaseHybridConfig> | null {
  const result: Partial<FirebaseHybridConfig> = {};
  if (typeof input.apiKey === "string" && input.apiKey.trim()) {
    result.apiKey = input.apiKey.trim();
  }
  if (typeof input.projectId === "string" && input.projectId.trim()) {
    result.projectId = input.projectId.trim();
  }
  if (typeof input.appId === "string" && input.appId.trim()) {
    result.appId = input.appId.trim();
  }
  if (typeof input.authDomain === "string" && input.authDomain.trim()) {
    result.authDomain = input.authDomain.trim();
  }
  if (!result.apiKey && !result.projectId && !result.appId) {
    return null;
  }
  return result;
}

/** Loads persisted hybrid telemetry records (newest-first, bounded to max retention). */
export function loadHybridTelemetry(
  storage?: Storage | null,
): HybridTelemetryRecord[] {
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  if (!target) return [];
  try {
    const raw = target.getItem(HYBRID_TELEMETRY_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.slice(0, HYBRID_TELEMETRY_MAX_RECORDS) as HybridTelemetryRecord[];
  } catch {
    return [];
  }
}

/** Prepends a telemetry record and trims history to HYBRID_TELEMETRY_MAX_RECORDS. */
export function appendHybridTelemetry(
  record: HybridTelemetryRecord,
  storage?: Storage | null,
): HybridTelemetryRecord[] {
  const existing = loadHybridTelemetry(storage);
  const next = [record, ...existing].slice(0, HYBRID_TELEMETRY_MAX_RECORDS);
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  if (target) {
    target.setItem(HYBRID_TELEMETRY_STORAGE_KEY, JSON.stringify(next));
  }
  dispatchHybridEvent(HYBRID_TELEMETRY_EVENT);
  return next;
}

/** Clears all persisted hybrid telemetry records. */
export function clearHybridTelemetry(storage?: Storage | null): void {
  const target = storage === undefined ? resolveDefaultStorage() : storage;
  target?.removeItem(HYBRID_TELEMETRY_STORAGE_KEY);
  dispatchHybridEvent(HYBRID_TELEMETRY_EVENT);
}

/** Computes aggregate hit-rate, latency, and token-savings metrics from telemetry records. */
export function summarizeHybridTelemetry(
  records: readonly HybridTelemetryRecord[],
): HybridTelemetrySummary {
  const totalRuns = records.length;
  let onDeviceRuns = 0;
  let inCloudRuns = 0;
  let totalCloudTokensSaved = 0;
  let onDeviceLatencySum = 0;
  let inCloudLatencySum = 0;

  for (const item of records) {
    if (item.actualSource === "on_device") {
      onDeviceRuns += 1;
      onDeviceLatencySum += item.latencyMs;
      totalCloudTokensSaved += item.estimatedCloudTokensSaved;
    } else if (item.actualSource === "in_cloud") {
      inCloudRuns += 1;
      inCloudLatencySum += item.latencyMs;
    }
  }

  return {
    totalRuns,
    onDeviceRuns,
    inCloudRuns,
    onDeviceHitRate: totalRuns > 0 ? onDeviceRuns / totalRuns : 0,
    totalCloudTokensSaved,
    avgOnDeviceLatencyMs:
      onDeviceRuns > 0 ? Math.round(onDeviceLatencySum / onDeviceRuns) : null,
    avgInCloudLatencyMs:
      inCloudRuns > 0 ? Math.round(inCloudLatencySum / inCloudRuns) : null,
    recent: [...records],
  };
}

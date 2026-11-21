import type { HybridCapabilityReport, OnDeviceAvailability } from "./types";

interface PromptApiLanguageModel {
  availability?: (options?: Record<string, unknown>) => Promise<unknown>;
}

interface LegacyAiNamespace {
  languageModel?: {
    capabilities?: () => Promise<{ available?: unknown }>;
  };
}

interface ProbeGlobalShape {
  LanguageModel?: PromptApiLanguageModel;
  ai?: LegacyAiNamespace;
}

/** Extracts Chrome major version from a User-Agent string, or null for non-Chrome browsers. */
export function parseChromeMajorVersion(userAgent: string): number | null {
  const match = userAgent.match(/(?:Chrome|Chromium)\/(\d+)/i);
  if (!match) return null;
  const parsed = Number.parseInt(match[1], 10);
  return Number.isFinite(parsed) ? parsed : null;
}

function normalizeAvailabilityValue(raw: unknown): OnDeviceAvailability {
  if (typeof raw !== "string") return "unavailable";
  switch (raw.toLowerCase()) {
    case "available":
    case "readily":
      return "available";
    case "downloadable":
    case "after-download":
      return "downloadable";
    case "downloading":
      return "downloading";
    default:
      return "unavailable";
  }
}

/**
 * Safely probes Chrome built-in on-device Prompt API (`LanguageModel.availability()`
 * or legacy `ai.languageModel.capabilities()`) without throwing in unsupported environments.
 */
export async function probeOnDeviceCapability(env?: {
  globalObj?: unknown;
  navigatorObj?: { userAgent?: string; onLine?: boolean };
}): Promise<HybridCapabilityReport> {
  const globalTarget = (
    env && "globalObj" in env
      ? env.globalObj
      : typeof globalThis !== "undefined"
        ? globalThis
        : undefined
  ) as ProbeGlobalShape | undefined;

  const navTarget =
    env && "navigatorObj" in env
      ? env.navigatorObj
      : typeof navigator !== "undefined"
        ? navigator
        : undefined;

  const userAgent = typeof navTarget?.userAgent === "string" ? navTarget.userAgent : "";
  const online = typeof navTarget?.onLine === "boolean" ? navTarget.onLine : true;
  const chromeVersion = parseChromeMajorVersion(userAgent);
  const checkedAt = new Date().toISOString();

  try {
    if (typeof globalTarget?.LanguageModel?.availability === "function") {
      const rawStatus = await globalTarget.LanguageModel.availability();
      const availability = normalizeAvailabilityValue(rawStatus);
      return {
        availability,
        chromeVersion,
        online,
        checkedAt,
        reason: describeAvailability(availability, chromeVersion, "W3C LanguageModel API"),
      };
    }

    if (typeof globalTarget?.ai?.languageModel?.capabilities === "function") {
      const caps = await globalTarget.ai.languageModel.capabilities();
      const availability = normalizeAvailabilityValue(caps?.available);
      return {
        availability,
        chromeVersion,
        online,
        checkedAt,
        reason: describeAvailability(availability, chromeVersion, "legacy ai.languageModel API"),
      };
    }

    const versionHint =
      chromeVersion !== null && chromeVersion < 139
        ? `Detected Chrome ${chromeVersion}; Chrome 139+ is required for Gemini Nano Prompt API.`
        : "Browser does not expose window.LanguageModel; cloud Gemini fallback will handle requests.";

    return {
      availability: "unavailable",
      chromeVersion,
      online,
      checkedAt,
      reason: versionHint,
    };
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return {
      availability: "unavailable",
      chromeVersion,
      online,
      checkedAt,
      reason: `On-device probe failed (${detail}); falling back to cloud when configured.`,
    };
  }
}

function describeAvailability(
  availability: OnDeviceAvailability,
  chromeVersion: number | null,
  apiLabel: string,
): string {
  const chromeTag = chromeVersion !== null ? `Chrome ${chromeVersion}` : "Browser";
  switch (availability) {
    case "available":
      return `${chromeTag} ${apiLabel} reports Gemini Nano is ready on-device.`;
    case "downloadable":
      return `${chromeTag} ${apiLabel} supports Gemini Nano and can download weights on first user interaction.`;
    case "downloading":
      return `${chromeTag} ${apiLabel} is currently downloading Gemini Nano weights.`;
    case "unavailable":
      return `${chromeTag} ${apiLabel} reports on-device model unavailable on this device/context.`;
  }
}

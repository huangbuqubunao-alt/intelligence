/** Routing mode for Firebase AI Logic hybrid inference. */
export type HybridRoutingMode =
  | "prefer_on_device"
  | "only_on_device"
  | "prefer_in_cloud"
  | "only_in_cloud";

/** Actual execution location reported by Firebase AI Logic or fallback probe. */
export type HybridInferenceSource = "on_device" | "in_cloud" | "unknown";

/** Supported hybrid AI workflow tasks in Intelligence. */
export type HybridTaskKind =
  | "evidence_verify"
  | "privacy_audit"
  | "cross_video_qa"
  | "connection_test";

/** Supported Firebase App Check attestation strategies. */
export type HybridAppCheckMode = "disabled" | "debug" | "recaptcha_v3";

/** Opt-in configuration for Firebase AI Logic Hybrid Inference. */
export interface FirebaseHybridConfig {
  enabled: boolean;
  apiKey: string;
  projectId: string;
  appId: string;
  authDomain?: string;
  cloudModel: string;
  defaultMode: HybridRoutingMode;
  appCheckMode?: HybridAppCheckMode;
  appCheckDebugToken?: string;
  appCheckSiteKey?: string;
}

/** Normalized availability status of Chrome's built-in on-device Gemini Nano model. */
export type OnDeviceAvailability =
  | "available"
  | "downloadable"
  | "downloading"
  | "unavailable";

/** Diagnostic snapshot describing on-device Prompt API readiness in the current browser. */
export interface HybridCapabilityReport {
  availability: OnDeviceAvailability;
  chromeVersion: number | null;
  online: boolean;
  checkedAt: string;
  reason: string;
}

/** Single persisted execution telemetry record for hybrid routing visibility. */
export interface HybridTelemetryRecord {
  id: string;
  taskKind: HybridTaskKind;
  requestedMode: HybridRoutingMode;
  actualSource: HybridInferenceSource;
  latencyMs: number;
  estimatedCloudTokensSaved: number;
  timestamp: string;
  fallbackNote?: string;
}

/** Aggregated telemetry statistics displayed in UI dashboards. */
export interface HybridTelemetrySummary {
  totalRuns: number;
  onDeviceRuns: number;
  inCloudRuns: number;
  onDeviceHitRate: number;
  totalCloudTokensSaved: number;
  avgOnDeviceLatencyMs: number | null;
  avgInCloudLatencyMs: number | null;
  recent: HybridTelemetryRecord[];
}

/** Grounded transcript or note segment passed to hybrid verification/QA helpers. */
export interface EvidenceChunkInput {
  id: string;
  timestamp?: string;
  videoTitle?: string;
  text: string;
}

/** Single claim verification item grounded against transcript evidence IDs. */
export interface VerifiedClaimItem {
  claim: string;
  evidenceIds: string[];
  verdict: "supported" | "partial" | "unsupported";
  quoteSnippet: string;
}

/** Output of hybrid single-video evidence verification. */
export interface EvidenceCheckResult {
  claims: VerifiedClaimItem[];
  summary: string;
  rawText: string;
  requestedMode: HybridRoutingMode;
  inferenceSource: HybridInferenceSource;
  latencyMs: number;
  fallbackNote?: string;
}

/** Output of strictly on-device note privacy screening. */
export interface PrivacyAuditResult {
  containsSensitiveInfo: boolean;
  riskLevel: "low" | "medium" | "high";
  findings: string[];
  redactedPreview: string;
  rawText: string;
  requestedMode: "only_on_device";
  inferenceSource: HybridInferenceSource;
  latencyMs: number;
}

/** Output of cross-video hybrid research synthesis with validated citations. */
export interface CrossVideoHybridAnswer {
  answer: string;
  citedEvidenceIds: string[];
  routingReason: string;
  requestedMode: HybridRoutingMode;
  inferenceSource: HybridInferenceSource;
  latencyMs: number;
  fallbackNote?: string;
}

/** Output of a lightweight live hybrid connection & App Check probe. */
export interface HybridConnectionTestResult {
  ok: true;
  requestedMode: HybridRoutingMode;
  inferenceSource: HybridInferenceSource;
  latencyMs: number;
  replyPreview: string;
  appCheckMode: HybridAppCheckMode;
  fallbackNote?: string;
}

import { PhosphorIcon } from "../ui/phosphorIcons";
import { useUiLanguage } from "../uiLanguage";
import type {
  HybridAppCheckMode,
  HybridInferenceSource,
  HybridRoutingMode,
  HybridTelemetrySummary,
} from "./types";

function formatRoutingLabel(mode: HybridRoutingMode, zh: boolean): string {
  switch (mode) {
    case "prefer_on_device":
      return zh ? "端侧优先 · 云端兜底" : "prefer_on_device";
    case "only_on_device":
      return zh ? "仅限端侧 · 绝不上云" : "only_on_device";
    case "prefer_in_cloud":
      return zh ? "云端优先 · 断网回退端侧" : "prefer_in_cloud";
    case "only_in_cloud":
      return zh ? "仅限云端" : "only_in_cloud";
  }
}

function formatAppCheckLabel(mode: HybridAppCheckMode, zh: boolean): string | null {
  switch (mode) {
    case "debug":
      return zh ? "App Check: Debug" : "App Check: Debug";
    case "recaptcha_v3":
      return zh ? "App Check: reCAPTCHA v3" : "App Check: reCAPTCHA v3";
    case "disabled":
      return null;
  }
}

/** Displays actual Firebase AI Logic execution origin (On-Device vs Cloud), latency, and App Check status. */
export function HybridTelemetryBadge({
  source,
  requestedMode,
  latencyMs,
  fallbackNote,
  appCheckMode,
  compact = false,
}: {
  source: HybridInferenceSource;
  requestedMode?: HybridRoutingMode;
  latencyMs?: number;
  fallbackNote?: string;
  appCheckMode?: HybridAppCheckMode;
  compact?: boolean;
}) {
  const { language } = useUiLanguage();
  const zh = language === "zh-CN";

  const sourceVariantClass =
    source === "on_device"
      ? "hybrid-badge-on-device"
      : source === "in_cloud"
        ? "hybrid-badge-in-cloud"
        : "hybrid-badge-neutral";

  const sourceText =
    source === "on_device"
      ? zh
        ? "ON-DEVICE · Gemini Nano 本机推理"
        : "ON-DEVICE · Gemini Nano"
      : source === "in_cloud"
        ? zh
          ? "IN-CLOUD · Gemini 云端推理"
          : "IN-CLOUD · Gemini"
        : zh
          ? "HYBRID · 来源未报告"
          : "HYBRID · Unreported";

  const appCheckLabel = appCheckMode ? formatAppCheckLabel(appCheckMode, zh) : null;

  return (
    <div className={`hybrid-telemetry-badge-wrap${compact ? " is-compact" : ""}`}>
      <div className="hybrid-telemetry-badge-row">
        <span className={`hybrid-badge ${sourceVariantClass}`}>
          <PhosphorIcon
            name={source === "on_device" ? "lightning" : source === "in_cloud" ? "sparkle" : "sliders-horizontal"}
            size={12}
          />
          <span>{sourceText}</span>
        </span>
        {typeof latencyMs === "number" ? (
          <span className="hybrid-meta-pill tabular-nums">{`${latencyMs.toLocaleString()} ms`}</span>
        ) : null}
        {!compact && requestedMode ? (
          <span className="hybrid-meta-pill">{formatRoutingLabel(requestedMode, zh)}</span>
        ) : null}
        {appCheckLabel ? (
          <span className="hybrid-meta-pill hybrid-meta-appcheck">
            <PhosphorIcon name="shield-check" size={12} />
            <span>{appCheckLabel}</span>
          </span>
        ) : null}
      </div>
      {fallbackNote ? <p className="hint hybrid-fallback-note">{fallbackNote}</p> : null}
    </div>
  );
}

function formatTaskKindShort(kind: string, zh: boolean): string {
  switch (kind) {
    case "privacy_audit":
      return zh ? "端侧隐私审计" : "Privacy audit";
    case "cross_video_qa":
      return zh ? "跨视频问答" : "Cross-video Q&A";
    case "connection_test":
      return zh ? "连通性自检" : "Live probe";
    default:
      return zh ? "证据核验" : "Evidence check";
  }
}

/** Compact summary metrics bar showing on-device hit rate, cloud tokens saved, and recent hybrid runs. */
export function HybridTelemetryStrip({
  summary,
  onClear,
}: {
  summary: HybridTelemetrySummary;
  onClear?: () => void;
}) {
  const { language } = useUiLanguage();
  const zh = language === "zh-CN";
  const hitRatePct = `${Math.round(summary.onDeviceHitRate * 100)}%`;

  return (
    <div
      className="hybrid-telemetry-strip"
      aria-label={zh ? "端云推理统计" : "Hybrid inference telemetry"}
    >
      <div className="hybrid-telemetry-head">
        <strong>{zh ? "实时端云路由遥测" : "Live Hybrid Routing Telemetry"}</strong>
        {onClear && summary.totalRuns > 0 ? (
          <button type="button" className="button button-ghost button-small" onClick={onClear}>
            {zh ? "清空遥测记录" : "Clear telemetry"}
          </button>
        ) : null}
      </div>
      <dl className="hybrid-telemetry-stats">
        <div className="hybrid-stat-cell">
          <dt>{zh ? "累计执行" : "Total runs"}</dt>
          <dd className="tabular-nums">{summary.totalRuns}</dd>
        </div>
        <div className="hybrid-stat-cell">
          <dt>{zh ? "端侧命中率" : "On-device hit rate"}</dt>
          <dd className="tabular-nums">{hitRatePct}</dd>
        </div>
        <div className="hybrid-stat-cell">
          <dt>{zh ? "估算节省云端 Token" : "Est. cloud tokens saved"}</dt>
          <dd className="tabular-nums">{summary.totalCloudTokensSaved.toLocaleString()}</dd>
        </div>
        <div className="hybrid-stat-cell">
          <dt>{zh ? "平均延迟 (端/云)" : "Avg latency (local / cloud)"}</dt>
          <dd className="tabular-nums">
            {`${summary.avgOnDeviceLatencyMs !== null ? `${summary.avgOnDeviceLatencyMs} ms` : "—"} / ${
              summary.avgInCloudLatencyMs !== null ? `${summary.avgInCloudLatencyMs} ms` : "—"
            }`}
          </dd>
        </div>
      </dl>
      {summary.recent.length > 0 ? (
        <ul className="hybrid-recent-list" aria-label={zh ? "最近执行记录" : "Recent runs"}>
          {summary.recent.slice(0, 5).map((item) => (
            <li key={item.id} className="hybrid-recent-item tabular-nums">
              <span
                className={`hybrid-dot ${
                  item.actualSource === "on_device" ? "is-local" : "is-cloud"
                }`}
                aria-hidden="true"
              />
              <span>{formatTaskKindShort(item.taskKind, zh)}</span>
              <span>{item.actualSource === "on_device" ? "ON-DEVICE" : "IN-CLOUD"}</span>
              <span>{`${item.latencyMs} ms`}</span>
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

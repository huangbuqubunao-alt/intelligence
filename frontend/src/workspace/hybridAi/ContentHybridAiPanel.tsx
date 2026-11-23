import { useEffect, useMemo, useRef, useState } from "react";
import { PhosphorIcon } from "../ui/phosphorIcons";
import { useUiLanguage } from "../uiLanguage";
import { HybridTelemetryBadge } from "./HybridTelemetryBadge";
import {
  auditLocalNotePrivacyHybrid,
  chooseHybridModeForTask,
  verifyVideoEvidenceHybrid,
  type HybridSdkAdapter,
} from "./firebaseHybridClient";
import {
  isHybridConfigReady,
  loadHybridConfig,
  subscribeHybridConfigChange,
} from "./storage";
import type {
  EvidenceCheckResult,
  EvidenceChunkInput,
  FirebaseHybridConfig,
  HybridRoutingMode,
  PrivacyAuditResult,
} from "./types";

/** Opt-in Firebase Hybrid AI card mounted on `#Content/:id` for evidence verification and strict on-device privacy audits. */
export function ContentHybridAiPanel({
  videoId,
  videoTitle,
  evidenceChunks,
  defaultNoteText = "",
  adapter,
  storage,
}: {
  videoId: string;
  videoTitle: string;
  evidenceChunks: readonly EvidenceChunkInput[];
  defaultNoteText?: string;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
}) {
  const { language } = useUiLanguage();
  const zh = language === "zh-CN";

  const [config, setConfig] = useState<FirebaseHybridConfig>(() => loadHybridConfig(storage));
  const [activeTab, setActiveTab] = useState<"verify" | "privacy">("verify");
  const [focusQuestion, setFocusQuestion] = useState("");
  const [modeOverride, setModeOverride] = useState<"" | HybridRoutingMode>("");
  const [noteDraft, setNoteDraft] = useState(defaultNoteText);
  const noteEditedRef = useRef(false);

  const [busyKind, setBusyKind] = useState<"verify" | "privacy" | null>(null);
  const [verifyResult, setVerifyResult] = useState<EvidenceCheckResult | null>(null);
  const [auditResult, setAuditResult] = useState<PrivacyAuditResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    return subscribeHybridConfigChange(() => {
      setConfig(loadHybridConfig(storage));
    });
  }, [storage]);

  useEffect(() => {
    setVerifyResult(null);
    setAuditResult(null);
    setError(null);
    setFocusQuestion("");
    noteEditedRef.current = false;
    setNoteDraft(defaultNoteText);
  }, [videoId]);

  useEffect(() => {
    if (!noteEditedRef.current) {
      setNoteDraft(defaultNoteText);
    }
  }, [defaultNoteText]);

  const totalEvidenceChars = useMemo(
    () => evidenceChunks.reduce((sum, item) => sum + item.text.length, 0),
    [evidenceChunks],
  );

  const plannedDecision = useMemo(
    () =>
      chooseHybridModeForTask({
        taskKind: "evidence_verify",
        totalChars: totalEvidenceChars,
        sourceCount: 1,
        defaultMode: config.defaultMode,
        modeOverride: modeOverride || undefined,
      }),
    [totalEvidenceChars, config.defaultMode, modeOverride],
  );

  if (!isHybridConfigReady(config)) {
    return (
      <section
        className="panel hybrid-optin-strip"
        aria-label={zh ? "Firebase 端云混合推理（按需启用）" : "Firebase Hybrid AI (Opt-in)"}
      >
        <div className="hybrid-optin-copy">
          <strong>
            <PhosphorIcon name="lightning" size={14} />{" "}
            {zh
              ? "Firebase AI Logic 端云混合验证（未开启）"
              : "Firebase AI Logic Hybrid Inference (Opt-in)"}
          </strong>
          <p className="hint">
            {zh
              ? "开启后可在本机 Gemini Nano 与云端 Gemini 间按需核验原话证据，并支持严格不出端隐私审计。"
              : "Enable in Settings to run Chrome Gemini Nano + cloud evidence verification and strict on-device privacy checks."}
          </p>
        </div>
        <a className="button button-secondary button-small" href="#Settings">
          {zh ? "前往设置启用 →" : "Enable in Settings →"}
        </a>
      </section>
    );
  }

  const runVerify = async () => {
    if (busyKind || evidenceChunks.length === 0) return;
    setBusyKind("verify");
    setError(null);
    try {
      const res = await verifyVideoEvidenceHybrid({
        config,
        videoTitle,
        chunks: evidenceChunks,
        question: focusQuestion.trim() || undefined,
        modeOverride: modeOverride || undefined,
        adapter,
        storage,
      });
      setVerifyResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKind(null);
    }
  };

  const runPrivacyAudit = async () => {
    if (busyKind || !noteDraft.trim()) return;
    setBusyKind("privacy");
    setError(null);
    try {
      const res = await auditLocalNotePrivacyHybrid({
        config,
        noteTitle: videoTitle,
        noteText: noteDraft,
        adapter,
        storage,
      });
      setAuditResult(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyKind(null);
    }
  };

  return (
    <section
      className="panel hybrid-content-panel"
      aria-label={
        zh ? "Firebase AI Logic 端云证据核验与隐私审计" : "Firebase AI Logic Evidence & Privacy"
      }
    >
      <div className="panel-heading">
        <div className="panel-heading-title">
          <PhosphorIcon name="lightning" size={16} className="panel-heading-icon" />
          <h2>
            {zh
              ? "Firebase 端云混合推理 · 证据核验 & 隐私审计"
              : "Firebase Hybrid AI · Evidence & On-Device Privacy"}
          </h2>
        </div>
        <div className="panel-heading-actions">
          <span className="hybrid-meta-pill tabular-nums">
            {zh
              ? `${evidenceChunks.length} 段证据 (${totalEvidenceChars.toLocaleString()} 字符)`
              : `${evidenceChunks.length} chunks (${totalEvidenceChars.toLocaleString()} chars)`}
          </span>
        </div>
      </div>

      <div className="segmented hybrid-tabs" role="tablist" aria-label="Hybrid AI task mode">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "verify"}
          className={activeTab === "verify" ? "active" : ""}
          onClick={() => {
            setActiveTab("verify");
            setError(null);
          }}
        >
          {zh ? "端云证据核验" : "Evidence Verification"}
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === "privacy"}
          className={activeTab === "privacy" ? "active" : ""}
          onClick={() => {
            setActiveTab("privacy");
            setError(null);
          }}
        >
          {zh ? "端侧隐私审计 (绝不上云)" : "On-Device Privacy Audit"}
        </button>
      </div>

      {activeTab === "verify" ? (
        <div className="hybrid-tab-body">
          <p className="hint">{plannedDecision.reason}</p>
          <div className="field-grid">
            <label className="field">
              {zh ? "核验关注问题（可选）" : "Focus claim or question (optional)"}
              <input
                type="text"
                aria-label={zh ? "核验关注问题（可选）" : "Focus claim or question"}
                placeholder={
                  zh
                    ? "例如：视频里的性能数据是否有原话时间戳支撑？"
                    : "e.g., Does the speaker give concrete metrics for these claims?"
                }
                value={focusQuestion}
                disabled={busyKind !== null}
                onChange={(e) => setFocusQuestion(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "本次路由策略" : "Routing override"}
              <select
                aria-label={zh ? "本次路由策略" : "Routing override"}
                value={modeOverride}
                disabled={busyKind !== null}
                onChange={(e) => setModeOverride(e.target.value as "" | HybridRoutingMode)}
              >
                <option value="">{zh ? "智能自动路由 (遵循设置)" : "Auto (Use default)"}</option>
                <option value="prefer_on_device">prefer_on_device</option>
                <option value="only_on_device">only_on_device</option>
                <option value="prefer_in_cloud">prefer_in_cloud</option>
                <option value="only_in_cloud">only_in_cloud</option>
              </select>
            </label>
          </div>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary button-small"
              disabled={busyKind !== null || evidenceChunks.length === 0}
              onClick={() => void runVerify()}
            >
              <PhosphorIcon name="sparkle" size={13} />
              {busyKind === "verify"
                ? zh
                  ? "正在端云核验…"
                  : "Verifying evidence…"
                : zh
                  ? "Verify evidence (端云核验)"
                  : "Verify evidence"}
            </button>
          </div>

          {verifyResult ? (
            <div className="hybrid-subblock">
              <HybridTelemetryBadge
                source={verifyResult.inferenceSource}
                requestedMode={verifyResult.requestedMode}
                latencyMs={verifyResult.latencyMs}
                appCheckMode={config.appCheckMode}
                fallbackNote={verifyResult.fallbackNote}
              />
              <p className="hybrid-result-summary">{verifyResult.summary}</p>
              {verifyResult.claims.length > 0 ? (
                <ul className="hybrid-claim-list">
                  {verifyResult.claims.map((item, idx) => (
                    <li key={`${idx}-${item.claim.slice(0, 24)}`} className="hybrid-claim-item">
                      <div className="hybrid-claim-head">
                        <span
                          className={`status ${
                            item.verdict === "supported"
                              ? "status-success"
                              : item.verdict === "partial"
                                ? "status-warning"
                                : "status-neutral"
                          }`}
                        >
                          {item.verdict}
                        </span>
                        <strong>{item.claim}</strong>
                      </div>
                      <div className="hybrid-citation-chips">
                        {item.evidenceIds.map((eid) => (
                          <span key={eid} className="hybrid-meta-pill tabular-nums">
                            {eid}
                          </span>
                        ))}
                      </div>
                      {item.quoteSnippet ? (
                        <p className="hint hybrid-quote-snippet">{item.quoteSnippet}</p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : (
        <div className="hybrid-tab-body">
          <div className="hybrid-privacy-banner">
            <PhosphorIcon name="shield-check" size={15} />
            <span>
              {zh
                ? "强制锁定 ONLY_ON_DEVICE：本机敏感笔记与 Token 扫描绝不回退或发送到任何云端接口。"
                : "Locked to ONLY_ON_DEVICE: local note text never leaves the browser; cloud fallback is strictly blocked."}
            </span>
          </div>
          <label className="field">
            {zh ? "本地待审计笔记正文" : "Local note text to audit on-device"}
            <textarea
              rows={4}
              aria-label={zh ? "本地待审计笔记正文" : "Local note text to audit on-device"}
              value={noteDraft}
              disabled={busyKind !== null}
              onChange={(e) => {
                noteEditedRef.current = true;
                setNoteDraft(e.target.value);
              }}
            />
          </label>
          <div className="button-row">
            <button
              type="button"
              className="button button-primary button-small"
              disabled={busyKind !== null || !noteDraft.trim()}
              onClick={() => void runPrivacyAudit()}
            >
              <PhosphorIcon name="shield-check" size={13} />
              {busyKind === "privacy"
                ? zh
                  ? "正在本机扫描…"
                  : "Scanning on-device…"
                : zh
                  ? "Audit privacy on-device (端侧隐私审计)"
                  : "Audit privacy on-device"}
            </button>
          </div>

          {auditResult ? (
            <div className="hybrid-subblock">
              <HybridTelemetryBadge
                source={auditResult.inferenceSource}
                requestedMode={auditResult.requestedMode}
                latencyMs={auditResult.latencyMs}
              />
              <div className="hybrid-claim-head">
                <span
                  className={`status ${
                    auditResult.riskLevel === "high"
                      ? "status-danger"
                      : auditResult.riskLevel === "medium"
                        ? "status-warning"
                        : "status-success"
                  }`}
                >
                  {`Risk: ${auditResult.riskLevel}`}
                </span>
                <span>
                  {auditResult.containsSensitiveInfo
                    ? zh
                      ? "检测到潜在隐私或凭据信息"
                      : "Potential credentials or PII detected"
                    : zh
                      ? "未发现高敏凭据泄露"
                      : "No sensitive secrets detected"}
                </span>
              </div>
              {auditResult.findings.length > 0 ? (
                <ul className="hybrid-findings-list">
                  {auditResult.findings.map((finding, i) => (
                    <li key={i}>{finding}</li>
                  ))}
                </ul>
              ) : null}
              <p className="hint">{auditResult.redactedPreview}</p>
            </div>
          ) : null}
        </div>
      )}

      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  );
}

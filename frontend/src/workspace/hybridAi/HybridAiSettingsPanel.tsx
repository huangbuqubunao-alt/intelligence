import { useEffect, useState } from "react";
import { PhosphorIcon } from "../ui/phosphorIcons";
import { useUiLanguage } from "../uiLanguage";
import { HybridTelemetryBadge, HybridTelemetryStrip } from "./HybridTelemetryBadge";
import { probeOnDeviceCapability } from "./capability";
import { runHybridConnectionTest, type HybridSdkAdapter } from "./firebaseHybridClient";
import {
  DEFAULT_CLOUD_MODEL,
  clearHybridConfig,
  clearHybridTelemetry,
  isHybridConfigReady,
  loadHybridConfig,
  loadHybridTelemetry,
  parseFirebaseConfigSnippet,
  saveHybridConfig,
  subscribeHybridConfigChange,
  subscribeHybridTelemetryChange,
  summarizeHybridTelemetry,
} from "./storage";
import type {
  FirebaseHybridConfig,
  HybridAppCheckMode,
  HybridCapabilityReport,
  HybridConnectionTestResult,
  HybridRoutingMode,
  HybridTelemetrySummary,
} from "./types";

/** Settings workbench panel for Firebase AI Logic Hybrid Inference, App Check, and Chrome Nano readiness. */
export function HybridAiSettingsPanel({
  id = "settings-hybrid-ai",
  adapter,
  probeFn = probeOnDeviceCapability,
  storage,
}: {
  id?: string;
  adapter?: HybridSdkAdapter;
  probeFn?: typeof probeOnDeviceCapability;
  storage?: Storage | null;
}) {
  const { language } = useUiLanguage();
  const zh = language === "zh-CN";

  const [savedConfig, setSavedConfig] = useState<FirebaseHybridConfig>(() =>
    loadHybridConfig(storage),
  );
  const [open, setOpen] = useState<boolean>(() => isHybridConfigReady(loadHybridConfig(storage)));
  const [capability, setCapability] = useState<HybridCapabilityReport | null>(null);
  const [probing, setProbing] = useState(false);

  const [enabledDraft, setEnabledDraft] = useState<boolean>(() => savedConfig.enabled);
  const [snippetInput, setSnippetInput] = useState("");
  const [apiKeyDraft, setApiKeyDraft] = useState(() => savedConfig.apiKey);
  const [projectIdDraft, setProjectIdDraft] = useState(() => savedConfig.projectId);
  const [appIdDraft, setAppIdDraft] = useState(() => savedConfig.appId);
  const [authDomainDraft, setAuthDomainDraft] = useState(() => savedConfig.authDomain ?? "");
  const [cloudModelDraft, setCloudModelDraft] = useState(() => savedConfig.cloudModel);
  const [defaultModeDraft, setDefaultModeDraft] = useState<HybridRoutingMode>(
    () => savedConfig.defaultMode,
  );
  const [appCheckModeDraft, setAppCheckModeDraft] = useState<HybridAppCheckMode>(
    () => savedConfig.appCheckMode ?? "disabled",
  );
  const [appCheckDebugTokenDraft, setAppCheckDebugTokenDraft] = useState(
    () => savedConfig.appCheckDebugToken ?? "",
  );
  const [appCheckSiteKeyDraft, setAppCheckSiteKeyDraft] = useState(
    () => savedConfig.appCheckSiteKey ?? "",
  );

  const [telemetry, setTelemetry] = useState<HybridTelemetrySummary>(() =>
    summarizeHybridTelemetry(loadHybridTelemetry(storage)),
  );
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<HybridConnectionTestResult | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const syncFormFromConfig = (cfg: FirebaseHybridConfig) => {
    setSavedConfig(cfg);
    setEnabledDraft(cfg.enabled);
    setApiKeyDraft(cfg.apiKey);
    setProjectIdDraft(cfg.projectId);
    setAppIdDraft(cfg.appId);
    setAuthDomainDraft(cfg.authDomain ?? "");
    setCloudModelDraft(cfg.cloudModel || DEFAULT_CLOUD_MODEL);
    setDefaultModeDraft(cfg.defaultMode);
    setAppCheckModeDraft(cfg.appCheckMode ?? "disabled");
    setAppCheckDebugTokenDraft(cfg.appCheckDebugToken ?? "");
    setAppCheckSiteKeyDraft(cfg.appCheckSiteKey ?? "");
  };

  useEffect(() => {
    let alive = true;
    setProbing(true);
    void probeFn()
      .then((report) => {
        if (alive) setCapability(report);
      })
      .finally(() => {
        if (alive) setProbing(false);
      });
    return () => {
      alive = false;
    };
  }, [probeFn]);

  useEffect(() => {
    const unsubCfg = subscribeHybridConfigChange(() => {
      syncFormFromConfig(loadHybridConfig(storage));
    });
    const unsubTel = subscribeHybridTelemetryChange(() => {
      setTelemetry(summarizeHybridTelemetry(loadHybridTelemetry(storage)));
    });
    return () => {
      unsubCfg();
      unsubTel();
    };
  }, [storage]);

  const refreshCapability = async () => {
    setProbing(true);
    try {
      const report = await probeFn();
      setCapability(report);
    } finally {
      setProbing(false);
    }
  };

  const applySnippet = () => {
    setError(null);
    const parsed = parseFirebaseConfigSnippet(snippetInput);
    if (!parsed) {
      setError(
        zh
          ? "未能在片段中识别出 apiKey / projectId / appId，请直接粘贴 Firebase 控制台的 firebaseConfig 对象或手动填写。"
          : "Could not find apiKey, projectId, or appId in the pasted snippet.",
      );
      return;
    }
    if (parsed.apiKey) setApiKeyDraft(parsed.apiKey);
    if (parsed.projectId) setProjectIdDraft(parsed.projectId);
    if (parsed.appId) setAppIdDraft(parsed.appId);
    if (parsed.authDomain) setAuthDomainDraft(parsed.authDomain);
    setFeedback(
      zh
        ? "已提取 Firebase 配置字段，请确认并勾选启用后点击保存。"
        : "Parsed Firebase config fields. Review, enable, and save.",
    );
  };

  const buildDraftConfig = (): FirebaseHybridConfig => ({
    enabled: enabledDraft,
    apiKey: apiKeyDraft.trim(),
    projectId: projectIdDraft.trim(),
    appId: appIdDraft.trim(),
    ...(authDomainDraft.trim() ? { authDomain: authDomainDraft.trim() } : {}),
    cloudModel: cloudModelDraft.trim() || DEFAULT_CLOUD_MODEL,
    defaultMode: defaultModeDraft,
    appCheckMode: appCheckModeDraft,
    ...(appCheckDebugTokenDraft.trim()
      ? { appCheckDebugToken: appCheckDebugTokenDraft.trim() }
      : {}),
    ...(appCheckSiteKeyDraft.trim()
      ? { appCheckSiteKey: appCheckSiteKeyDraft.trim() }
      : {}),
  });

  const handleSave = () => {
    setError(null);
    setFeedback(null);
    const draft = buildDraftConfig();
    if (draft.enabled && (!draft.apiKey || !draft.projectId || !draft.appId)) {
      setError(
        zh
          ? "启用混合推理前，请填写完整的 Firebase apiKey、projectId 与 appId。"
          : "Provide apiKey, projectId, and appId before enabling Hybrid AI.",
      );
      return;
    }
    if (
      draft.enabled &&
      draft.appCheckMode === "recaptcha_v3" &&
      !draft.appCheckSiteKey?.trim()
    ) {
      setError(
        zh
          ? "已选择 reCAPTCHA v3 App Check 模式，请填写 reCAPTCHA v3 Site Key（或改用 Debug Token 模式）。"
          : "reCAPTCHA v3 mode requires a site key (or switch to Debug Token mode).",
      );
      return;
    }
    const saved = saveHybridConfig(draft, storage);
    syncFormFromConfig(saved);
    setFeedback(
      zh
        ? "已保存 Firebase AI Logic 端云混合推理与 App Check 配置（仅存于当前浏览器 localStorage）。"
        : "Saved Firebase AI Logic & App Check configuration to browser localStorage.",
    );
  };

  const handleReset = () => {
    setError(null);
    setTestResult(null);
    clearHybridConfig(storage);
    syncFormFromConfig(loadHybridConfig(storage));
    setSnippetInput("");
    setFeedback(
      zh ? "已恢复默认关闭状态并清空 Firebase 配置。" : "Cleared Firebase Hybrid AI configuration.",
    );
  };

  const handleRunTest = async () => {
    if (testing) return;
    setError(null);
    setFeedback(null);
    setTestResult(null);
    const draft = buildDraftConfig();
    if (!isHybridConfigReady(draft)) {
      setError(
        zh
          ? "请先勾选启用并填齐 Firebase apiKey / projectId / appId。"
          : "Enable Hybrid AI and provide apiKey, projectId, and appId first.",
      );
      return;
    }
    setTesting(true);
    try {
      const saved = saveHybridConfig(draft, storage);
      syncFormFromConfig(saved);
      const res = await runHybridConnectionTest({
        config: saved,
        adapter,
        storage,
      });
      setTestResult(res);
      setTelemetry(summarizeHybridTelemetry(loadHybridTelemetry(storage)));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(
        zh
          ? `端云实测未通过：${msg}（若刚开启云端校验，请核对 Firebase Console → AI Logic 与 App Check Debug Token）。`
          : `Live hybrid probe failed: ${msg}`,
      );
    } finally {
      setTesting(false);
    }
  };

  const capBadgeClass =
    capability?.availability === "available"
      ? "status-success"
      : capability?.availability === "downloadable" || capability?.availability === "downloading"
        ? "status-info"
        : "status-neutral";

  return (
    <section
      id={id}
      className="panel hybrid-ai-panel"
      aria-label={zh ? "Firebase AI Logic 端云混合推理" : "Firebase AI Logic Hybrid Inference"}
    >
      <div className="panel-heading">
        <div className="panel-heading-title">
          <PhosphorIcon name="lightning" size={16} className="panel-heading-icon" />
          <h2>
            {zh
              ? "Firebase AI Logic 端云混合推理（Chrome Gemini Nano + Cloud）"
              : "Firebase AI Logic Hybrid Inference (Gemini Nano + Cloud)"}
          </h2>
        </div>
        <div className="panel-heading-actions">
          <span
            className={`status ${isHybridConfigReady(savedConfig) ? "status-success" : "status-neutral"}`}
          >
            {isHybridConfigReady(savedConfig)
              ? zh
                ? "已启用端云混合"
                : "Hybrid AI enabled"
              : zh
                ? "默认关闭（按需启用）"
                : "Opt-in (disabled)"}
          </span>
        </div>
      </div>

      <p className="hint">
        {zh
          ? "零干扰可选扩展：短文本与私密笔记优先在本机 Chrome Gemini Nano 免费离线执行（原始笔记绝不上云）；长上下文或断网以外的复杂跨视频综合自动无缝回退云端 Gemini，并支持 Firebase App Check。"
          : "Optional Firebase AI Logic hybrid routing: runs short tasks and private audits locally on Chrome Gemini Nano, and seamlessly falls back to cloud Gemini when needed, protected by Firebase App Check."}
      </p>

      <div className="hybrid-capability-bar">
        <div className="hybrid-capability-info">
          <span className={`status ${capBadgeClass}`}>
            {probing
              ? zh
                ? "正在检测端侧模型…"
                : "Probing Gemini Nano…"
              : capability
                ? `Gemini Nano: ${capability.availability}`
                : zh
                  ? "未检测"
                  : "Unchecked"}
          </span>
          {capability?.chromeVersion ? (
            <span className="hybrid-meta-pill tabular-nums">{`Chrome ${capability.chromeVersion}`}</span>
          ) : null}
          {capability ? (
            <span className="hybrid-meta-pill">
              {capability.online ? (zh ? "网络在线" : "Online") : zh ? "离线模式" : "Offline"}
            </span>
          ) : null}
        </div>
        <button
          type="button"
          className="button button-ghost button-small"
          disabled={probing}
          onClick={() => void refreshCapability()}
        >
          {probing ? (zh ? "检测中…" : "Checking…") : zh ? "重新检测端侧模型" : "Re-check on-device"}
        </button>
      </div>
      {capability ? <p className="hint">{capability.reason}</p> : null}

      <div className="button-row">
        <button
          type="button"
          className="button button-secondary"
          onClick={() => setOpen((prev) => !prev)}
        >
          {open
            ? zh
              ? "收起 Hybrid AI 配置"
              : "Hide Hybrid AI config"
            : zh
              ? "配置 Firebase Hybrid AI"
              : "Configure Hybrid AI"}
        </button>
      </div>

      {open ? (
        <div className="ai-settings-form hybrid-settings-form">
          <label className="hybrid-toggle-row">
            <input
              type="checkbox"
              checked={enabledDraft}
              onChange={(e) => setEnabledDraft(e.target.checked)}
            />
            <span>
              {zh
                ? "启用 Firebase AI Logic 端云混合推理（仅在手动点击按钮时触发）"
                : "Enable Firebase AI Logic Hybrid Inference"}
            </span>
          </label>

          <label className="field">
            {zh
              ? "快捷粘贴 Firebase 控制台 firebaseConfig 片段（自动提取，绝不使用 eval）"
              : "Paste Firebase Console config snippet (auto-extract without eval)"}
            <textarea
              rows={3}
              aria-label={
                zh
                  ? "快捷粘贴 Firebase 控制台 firebaseConfig 片段"
                  : "Paste Firebase Console config snippet"
              }
              placeholder={'const firebaseConfig = { apiKey: "...", projectId: "...", appId: "..." };'}
              value={snippetInput}
              onChange={(e) => setSnippetInput(e.target.value)}
            />
          </label>
          <div className="button-row">
            <button
              type="button"
              className="button button-secondary button-small"
              onClick={applySnippet}
            >
              {zh ? "一键解析片段" : "Parse snippet"}
            </button>
          </div>

          <div className="field-grid">
            <label className="field">
              {zh ? "Firebase API Key" : "Firebase API Key"}
              <input
                type="text"
                aria-label="Firebase API Key"
                placeholder="AIza..."
                value={apiKeyDraft}
                onChange={(e) => setApiKeyDraft(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "Firebase Project ID" : "Firebase Project ID"}
              <input
                type="text"
                aria-label="Firebase Project ID"
                placeholder="intelligence-hybrid-2026"
                value={projectIdDraft}
                onChange={(e) => setProjectIdDraft(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "Firebase App ID" : "Firebase App ID"}
              <input
                type="text"
                aria-label="Firebase App ID"
                placeholder="1:...:web:..."
                value={appIdDraft}
                onChange={(e) => setAppIdDraft(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "Auth Domain（可选）" : "Auth Domain (optional)"}
              <input
                type="text"
                aria-label={zh ? "Auth Domain（可选）" : "Auth Domain (optional)"}
                placeholder="intelligence-hybrid-2026.firebaseapp.com"
                value={authDomainDraft}
                onChange={(e) => setAuthDomainDraft(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "云端回退模型" : "Cloud fallback model"}
              <input
                type="text"
                aria-label={zh ? "云端回退模型" : "Cloud fallback model"}
                value={cloudModelDraft}
                onChange={(e) => setCloudModelDraft(e.target.value)}
              />
            </label>
            <label className="field">
              {zh ? "默认端云路由策略" : "Default routing strategy"}
              <select
                aria-label={zh ? "默认端云路由策略" : "Default routing strategy"}
                value={defaultModeDraft}
                onChange={(e) => setDefaultModeDraft(e.target.value as HybridRoutingMode)}
              >
                <option value="prefer_on_device">
                  {zh ? "prefer_on_device（推荐：优先端侧，必要时上云）" : "prefer_on_device (Recommended)"}
                </option>
                <option value="only_on_device">
                  {zh ? "only_on_device（严格离线端侧）" : "only_on_device (Local only)"}
                </option>
                <option value="prefer_in_cloud">
                  {zh ? "prefer_in_cloud（优先云端，断网回退端侧）" : "prefer_in_cloud (Cloud first)"}
                </option>
                <option value="only_in_cloud">
                  {zh ? "only_in_cloud（仅限云端）" : "only_in_cloud (Cloud only)"}
                </option>
              </select>
            </label>
          </div>

          <div className="hybrid-subblock">
            <div className="field-grid">
              <label className="field">
                {zh ? "Firebase App Check 防护模式" : "App Check protection"}
                <select
                  aria-label={zh ? "Firebase App Check 防护模式" : "App Check protection"}
                  value={appCheckModeDraft}
                  onChange={(e) => setAppCheckModeDraft(e.target.value as HybridAppCheckMode)}
                >
                  <option value="debug">
                    {zh ? "Debug Token（本地开发与黑客松演示推荐）" : "Debug token (Recommended for local/demo)"}
                  </option>
                  <option value="recaptcha_v3">
                    {zh ? "reCAPTCHA v3（公网域名生产环境）" : "reCAPTCHA v3 (Production domains)"}
                  </option>
                  <option value="disabled">
                    {zh ? "未开启 App Check" : "Disabled"}
                  </option>
                </select>
              </label>

              {appCheckModeDraft === "debug" ? (
                <label className="field">
                  {zh ? "App Check Debug Token（在控制台登记的 UUID）" : "App Check debug token"}
                  <input
                    type="text"
                    aria-label={
                      zh ? "App Check Debug Token" : "App Check debug token"
                    }
                    placeholder={
                      zh ? "粘贴 UUID Token（留空则由 SDK 自动生成并打印到控制台）" : "UUID from Firebase Console (or leave blank to auto-generate)"
                    }
                    value={appCheckDebugTokenDraft}
                    onChange={(e) => setAppCheckDebugTokenDraft(e.target.value)}
                  />
                </label>
              ) : null}

              {appCheckModeDraft === "recaptcha_v3" ? (
                <label className="field">
                  {zh ? "reCAPTCHA v3 Site Key" : "reCAPTCHA v3 site key"}
                  <input
                    type="text"
                    aria-label={zh ? "reCAPTCHA v3 Site Key" : "reCAPTCHA v3 site key"}
                    placeholder="6Lc..."
                    value={appCheckSiteKeyDraft}
                    onChange={(e) => setAppCheckSiteKeyDraft(e.target.value)}
                  />
                </label>
              ) : null}
            </div>
            {appCheckModeDraft === "debug" ? (
              <p className="hint">
                {zh
                  ? "在 Firebase Console → App Check → Apps → 管理调试令牌登记该 UUID。若你在同一标签页运行测试后切换 Token，刷新页面即可让调试令牌生效。"
                  : "Register this UUID in Firebase Console → App Check → Manage debug tokens. Reload the tab if changing debug mode after an earlier live call."}
              </p>
            ) : null}
          </div>

          <div className="button-row">
            <button type="button" className="button button-primary" onClick={handleSave}>
              {zh ? "保存 Hybrid AI 配置" : "Save Hybrid AI config"}
            </button>
            <button
              type="button"
              className="button button-secondary"
              disabled={testing}
              onClick={() => void handleRunTest()}
            >
              {testing
                ? zh
                  ? "正在端云连通测试…"
                  : "Testing hybrid route…"
                : zh
                  ? "运行端云实测"
                  : "Run live hybrid test"}
            </button>
            <button type="button" className="button button-ghost" onClick={handleReset}>
              {zh ? "重置并关闭" : "Reset config"}
            </button>
          </div>

          {testResult ? (
            <div className="hybrid-subblock" role="status">
              <HybridTelemetryBadge
                source={testResult.inferenceSource}
                requestedMode={testResult.requestedMode}
                latencyMs={testResult.latencyMs}
                appCheckMode={testResult.appCheckMode}
                fallbackNote={testResult.fallbackNote}
              />
              <p className="hybrid-reply-preview">
                {zh ? "模型回执：" : "Probe reply: "}
                <strong>{testResult.replyPreview}</strong>
              </p>
            </div>
          ) : null}

          {feedback ? <p role="status">{feedback}</p> : null}
          {error ? (
            <p className="form-error" role="alert">
              {error}
            </p>
          ) : null}
        </div>
      ) : null}

      <HybridTelemetryStrip
        summary={telemetry}
        onClear={() => {
          clearHybridTelemetry(storage);
          setTelemetry(summarizeHybridTelemetry(loadHybridTelemetry(storage)));
        }}
      />
    </section>
  );
}

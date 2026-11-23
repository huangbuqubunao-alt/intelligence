import { FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import type { OpenResearchSource } from "../ResearchTypes";
import { PhosphorIcon } from "../ui/phosphorIcons";
import { useUiLanguage } from "../uiLanguage";
import { HybridTelemetryBadge } from "./HybridTelemetryBadge";
import {
  HYBRID_ON_DEVICE_CHAR_LIMIT,
  answerCrossVideoResearchHybrid,
  chooseHybridModeForTask,
  type HybridSdkAdapter,
} from "./firebaseHybridClient";
import {
  isHybridConfigReady,
  loadHybridConfig,
  subscribeHybridConfigChange,
} from "./storage";
import type {
  CrossVideoHybridAnswer,
  EvidenceChunkInput,
  FirebaseHybridConfig,
  HybridRoutingMode,
} from "./types";

const RESEARCH_CHUNK_CACHE_KEY = "yia.hybrid-ai.research-cache.v1";

/** Grounded video chunk used by cross-video Hybrid AI Q&A with navigation metadata. */
export interface ResearchHybridChunk extends EvidenceChunkInput {
  videoId: string;
  evidenceId?: string;
}

interface VideoGroup {
  videoId: string;
  videoTitle: string;
  chunks: ResearchHybridChunk[];
  totalChars: number;
}

function formatMsLabel(startMs: unknown, endMs: unknown): string | undefined {
  if (typeof startMs !== "number" || !Number.isFinite(startMs)) return undefined;
  const fmt = (ms: number) => {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const min = Math.floor(totalSec / 60);
    const sec = totalSec % 60;
    return `${String(min).padStart(2, "0")}:${String(sec).padStart(2, "0")}`;
  };
  if (typeof endMs === "number" && Number.isFinite(endMs) && endMs > startMs) {
    return `${fmt(startMs)}–${fmt(endMs)}`;
  }
  return fmt(startMs);
}

function readCachedChunks(): ResearchHybridChunk[] {
  try {
    const raw = window.sessionStorage.getItem(RESEARCH_CHUNK_CACHE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as ResearchHybridChunk[]) : [];
  } catch {
    return [];
  }
}

function writeCachedChunks(chunks: readonly ResearchHybridChunk[]): void {
  try {
    window.sessionStorage.setItem(RESEARCH_CHUNK_CACHE_KEY, JSON.stringify(chunks));
  } catch {
    // Ignore quota failures.
  }
}

async function fetchDefaultResearchChunks(): Promise<ResearchHybridChunk[]> {
  let candidates: Array<{ videoId: string; title: string }> = [];

  try {
    const res = await api<{
      scope_options?: { videos?: Array<{ video_id?: string; title?: string }> };
    }>("/workspace-ai/research/sessions");
    const rawVideos = res?.scope_options?.videos ?? [];
    candidates = rawVideos
      .filter((v): v is { video_id: string; title?: string } => typeof v.video_id === "string" && Boolean(v.video_id.trim()))
      .slice(0, 6)
      .map((v) => ({
        videoId: v.video_id.trim(),
        title: v.title?.trim() || v.video_id.trim(),
      }));
  } catch {
    // Fall back to /videos listing below.
  }

  if (candidates.length === 0) {
    const listRes = await api<{ videos?: Array<{ video_id?: string; title?: string | null }> }>(
      "/videos?limit=6",
    );
    const list = listRes?.videos ?? [];
    candidates = list
      .filter((v): v is { video_id: string; title?: string | null } => typeof v.video_id === "string" && Boolean(v.video_id.trim()))
      .slice(0, 6)
      .map((v) => ({
        videoId: v.video_id.trim(),
        title: v.title?.trim() || v.video_id.trim(),
      }));
  }

  if (candidates.length === 0) return [];

  const settled = await Promise.allSettled(
    candidates.map(async (item) => {
      const evRes = await api<{
        evidence?: Array<{
          evidence_id?: string;
          original_excerpt?: string;
          start_ms?: number | null;
          end_ms?: number | null;
        }>;
      }>(`/videos/${encodeURIComponent(item.videoId)}/evidence`);
      const rows = (evRes?.evidence ?? [])
        .filter((e) => typeof e.original_excerpt === "string" && Boolean(e.original_excerpt.trim()))
        .slice(0, 4);
      if (rows.length > 0) {
        return rows.map((row) => ({
          id: "",
          videoId: item.videoId,
          evidenceId: row.evidence_id,
          videoTitle: item.title,
          timestamp: formatMsLabel(row.start_ms, row.end_ms),
          text: String(row.original_excerpt).trim(),
        }));
      }

      const detail = await api<{
        transcript?: {
          timed_segments?: Array<{ start_ms?: number; end_ms?: number; text?: string }>;
          text?: string;
        };
      }>(`/videos/${encodeURIComponent(item.videoId)}`);
      const segments = (detail?.transcript?.timed_segments ?? [])
        .filter((s) => typeof s.text === "string" && Boolean(s.text.trim()))
        .slice(0, 4);
      if (segments.length > 0) {
        return segments.map((seg) => ({
          id: "",
          videoId: item.videoId,
          videoTitle: item.title,
          timestamp: formatMsLabel(seg.start_ms, seg.end_ms),
          text: String(seg.text).trim(),
        }));
      }
      const plain = detail?.transcript?.text?.trim();
      return plain
        ? [
            {
              id: "",
              videoId: item.videoId,
              videoTitle: item.title,
              text: plain.slice(0, 1200),
            },
          ]
        : [];
    }),
  );

  const collected: ResearchHybridChunk[] = [];
  let seq = 1;
  for (const item of settled) {
    if (item.status !== "fulfilled") continue;
    for (const chunk of item.value) {
      collected.push({ ...chunk, id: `E${seq}` });
      seq += 1;
    }
  }
  return collected;
}

/** Opt-in Firebase Hybrid AI cross-video research panel showcasing adaptive On-Device vs Cloud routing. */
export function ResearchHybridAiPanel({
  onOpen,
  adapter,
  storage,
  loadSourcesAndChunks,
}: {
  onOpen: OpenResearchSource;
  adapter?: HybridSdkAdapter;
  storage?: Storage | null;
  loadSourcesAndChunks?: () => Promise<ResearchHybridChunk[]>;
}) {
  const { language } = useUiLanguage();
  const zh = language === "zh-CN";

  const [config, setConfig] = useState<FirebaseHybridConfig>(() => loadHybridConfig(storage));
  const enabledReady = isHybridConfigReady(config);

  const [chunks, setChunks] = useState<ResearchHybridChunk[]>([]);
  const [loadingChunks, setLoadingChunks] = useState(false);
  const [selectedVideoIds, setSelectedVideoIds] = useState<string[]>([]);
  const [modeOverride, setModeOverride] = useState<"" | HybridRoutingMode>("");
  const [question, setQuestion] = useState("");
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<CrossVideoHybridAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    return subscribeHybridConfigChange(() => {
      setConfig(loadHybridConfig(storage));
    });
  }, [storage]);

  const loadChunks = useCallback(async () => {
    setLoadingChunks(true);
    setError(null);
    try {
      const next = loadSourcesAndChunks
        ? await loadSourcesAndChunks()
        : await fetchDefaultResearchChunks();
      setChunks(next);
      if (!loadSourcesAndChunks && next.length > 0) {
        writeCachedChunks(next);
      }
    } catch {
      const cached = !loadSourcesAndChunks ? readCachedChunks() : [];
      if (cached.length > 0) {
        setChunks(cached);
      } else {
        setError(
          zh
            ? "未能加载视频证据池（若处于离线测试，请先在在线状态打开一次研究页缓存本地证据）。"
            : "Could not load video evidence pool.",
        );
      }
    } finally {
      setLoadingChunks(false);
    }
  }, [loadSourcesAndChunks, zh]);

  useEffect(() => {
    if (!enabledReady) return;
    let alive = true;
    setLoadingChunks(true);
    const runner = loadSourcesAndChunks ?? fetchDefaultResearchChunks;
    void runner()
      .then((next) => {
        if (!alive) return;
        setChunks(next);
        if (!loadSourcesAndChunks && next.length > 0) {
          writeCachedChunks(next);
        }
      })
      .catch(() => {
        if (!alive) return;
        const cached = !loadSourcesAndChunks ? readCachedChunks() : [];
        if (cached.length > 0) {
          setChunks(cached);
        }
      })
      .finally(() => {
        if (alive) setLoadingChunks(false);
      });
    return () => {
      alive = false;
    };
  }, [enabledReady, loadSourcesAndChunks]);

  const videoGroups = useMemo<VideoGroup[]>(() => {
    const byVideo = new Map<string, VideoGroup>();
    for (const chunk of chunks) {
      const existing = byVideo.get(chunk.videoId);
      if (existing) {
        existing.chunks.push(chunk);
        existing.totalChars += chunk.text.length;
      } else {
        byVideo.set(chunk.videoId, {
          videoId: chunk.videoId,
          videoTitle: chunk.videoTitle?.trim() || chunk.videoId,
          chunks: [chunk],
          totalChars: chunk.text.length,
        });
      }
    }
    return [...byVideo.values()];
  }, [chunks]);

  const activeChunks = useMemo(() => {
    if (selectedVideoIds.length === 0) return [];
    const selectedSet = new Set(selectedVideoIds);
    return chunks.filter((c) => selectedSet.has(c.videoId));
  }, [chunks, selectedVideoIds]);

  const chunkById = useMemo(
    () => new Map(chunks.map((c) => [c.id, c])),
    [chunks],
  );

  const selectedChars = useMemo(
    () => activeChunks.reduce((sum, c) => sum + c.text.length, 0),
    [activeChunks],
  );

  const routePreview = useMemo(
    () =>
      chooseHybridModeForTask({
        taskKind: "cross_video_qa",
        totalChars: selectedChars,
        sourceCount: selectedVideoIds.length,
        defaultMode: config.defaultMode,
        modeOverride: modeOverride || undefined,
      }),
    [selectedChars, selectedVideoIds.length, config.defaultMode, modeOverride],
  );

  if (!enabledReady) {
    return (
      <section
        className="panel hybrid-optin-strip"
        aria-label={zh ? "Firebase 跨视频混合推理（按需启用）" : "Firebase Cross-Video Hybrid AI (Opt-in)"}
      >
        <div className="hybrid-optin-copy">
          <strong>
            <PhosphorIcon name="lightning" size={14} />{" "}
            {zh
              ? "Firebase AI Logic 跨视频混合路由（未开启）"
              : "Firebase AI Logic Adaptive Hybrid Research (Opt-in)"}
          </strong>
          <p className="hint">
            {zh
              ? "单视频轻问答走本机 Chrome Gemini Nano；多视频或超 6,000 字符自动升级云端 Gemini，并在断网时无缝回退端侧。"
              : "Routes compact single-video Q&A on-device via Gemini Nano, and automatically escalates 3+ sources or long contexts to cloud Gemini."}
          </p>
        </div>
        <a className="button button-secondary button-small" href="#Settings">
          {zh ? "前往设置启用 →" : "Enable in Settings →"}
        </a>
      </section>
    );
  }

  const toggleVideo = (videoId: string) => {
    setSelectedVideoIds((prev) =>
      prev.includes(videoId) ? prev.filter((id) => id !== videoId) : [...prev, videoId],
    );
  };

  const handleAsk = async (e: FormEvent) => {
    e.preventDefault();
    const cleanQ = question.trim();
    if (!cleanQ || busy || activeChunks.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const res = await answerCrossVideoResearchHybrid({
        config,
        question: cleanQ,
        chunks: activeChunks,
        modeOverride: modeOverride || undefined,
        adapter,
        storage,
      });
      setAnswer(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      className="panel hybrid-research-panel"
      aria-label={
        zh ? "Firebase AI Logic 自适应端云跨视频研究" : "Firebase AI Logic Adaptive Hybrid Research"
      }
    >
      <div className="panel-heading">
        <div className="panel-heading-title">
          <PhosphorIcon name="lightning" size={16} className="panel-heading-icon" />
          <h2>
            {zh
              ? "Firebase 自适应端云混合研究（On-Device ↔ Cloud）"
              : "Firebase Adaptive Hybrid Research (On-Device ↔ Cloud)"}
          </h2>
        </div>
        <div className="panel-heading-actions">
          <button
            type="button"
            className="button button-ghost button-small"
            disabled={loadingChunks || busy}
            onClick={() => void loadChunks()}
          >
            {loadingChunks ? (zh ? "加载中…" : "Loading…") : zh ? "刷新证据池" : "Reload evidence"}
          </button>
        </div>
      </div>

      <p className="hint">
        {zh
          ? `自动路由阈值：1–2 条视频且 <= ${HYBRID_ON_DEVICE_CHAR_LIMIT.toLocaleString()} 字符走端侧 Gemini Nano；勾选 >= 3 条视频或超阈值自动升级云端 Gemini。`
          : `Adaptive routing threshold: 1–2 sources within ${HYBRID_ON_DEVICE_CHAR_LIMIT.toLocaleString()} chars stay on Gemini Nano; 3+ sources escalate to Cloud Gemini.`}
      </p>

      {videoGroups.length > 0 ? (
        <div className="hybrid-subblock">
          <div className="hybrid-preset-row">
            <button
              type="button"
              className="button button-ghost button-small"
              disabled={busy}
              onClick={() => setSelectedVideoIds(videoGroups.slice(0, 1).map((g) => g.videoId))}
            >
              {zh ? "快捷选中 1 条（测端侧 Nano）" : "Select 1 video (On-Device)"}
            </button>
            {videoGroups.length >= 3 ? (
              <button
                type="button"
                className="button button-ghost button-small"
                disabled={busy}
                onClick={() => setSelectedVideoIds(videoGroups.slice(0, 3).map((g) => g.videoId))}
              >
                {zh ? "快捷选中 3 条（触发云端升级）" : "Select 3 videos (Cloud escalation)"}
              </button>
            ) : null}
          </div>

          <div
            className="hybrid-video-checklist"
            role="group"
            aria-label={zh ? "选择纳入混合推理的视频" : "Select videos for hybrid research"}
          >
            {videoGroups.map((group) => {
              const checked = selectedVideoIds.includes(group.videoId);
              return (
                <label
                  key={group.videoId}
                  className={`hybrid-video-checkitem${checked ? " is-checked" : ""}`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={busy}
                    onChange={() => toggleVideo(group.videoId)}
                  />
                  <span>{group.videoTitle}</span>
                  <small className="tabular-nums">{`(${group.chunks.length} · ${group.totalChars} ch)`}</small>
                </label>
              );
            })}
          </div>

          <div className="hybrid-route-preview">
            <span
              className={`hybrid-badge ${
                routePreview.mode === "prefer_on_device" || routePreview.mode === "only_on_device"
                  ? "hybrid-badge-on-device"
                  : "hybrid-badge-in-cloud"
              }`}
            >
              {`Planned route: ${routePreview.mode}`}
            </span>
            <span className="hint">{routePreview.reason}</span>
          </div>
        </div>
      ) : loadingChunks ? (
        <p role="status">{zh ? "正在准备本地与云端视频证据池…" : "Loading grounded evidence chunks…"}</p>
      ) : (
        <p className="hint">
          {zh
            ? "当前资料库尚无带原话证据的视频，请先在「内容」或「关注」中导入至少 1 篇带字幕视频。"
            : "Import at least 1 video with captions first to run cross-video Hybrid Q&A."}
        </p>
      )}

      <form className="ai-research-ask-form" onSubmit={(e) => void handleAsk(e)}>
        <div className="ai-research-input-wrap">
          <textarea
            rows={2}
            className="ai-research-textarea"
            aria-label={zh ? "跨视频混合推理提问" : "Hybrid cross-video question"}
            placeholder={
              zh
                ? "选中上方 1 条或 3+ 条视频，输入你想对比验证的问题…"
                : "Select 1 video (On-Device) or 3+ videos (Cloud escalation) and ask a question…"
            }
            value={question}
            disabled={busy}
            onChange={(e) => setQuestion(e.target.value)}
          />
        </div>
        <div className="hybrid-ask-actions">
          <select
            aria-label={zh ? "路由覆盖模式" : "Hybrid research routing override"}
            value={modeOverride}
            disabled={busy}
            onChange={(e) => setModeOverride(e.target.value as "" | HybridRoutingMode)}
          >
            <option value="">{zh ? "自动端云切换" : "Auto smart routing"}</option>
            <option value="prefer_on_device">prefer_on_device</option>
            <option value="only_on_device">only_on_device</option>
            <option value="prefer_in_cloud">prefer_in_cloud</option>
            <option value="only_in_cloud">only_in_cloud</option>
          </select>
          <button
            type="submit"
            className="button button-primary"
            disabled={busy || !question.trim() || activeChunks.length === 0}
          >
            <PhosphorIcon name="sparkle" size={14} />
            {busy ? (zh ? "正在混合推理…" : "Running Hybrid AI…") : zh ? "Ask Hybrid AI (端云提问)" : "Ask Hybrid AI"}
          </button>
        </div>
      </form>

      {answer ? (
        <div className="hybrid-subblock">
          <HybridTelemetryBadge
            source={answer.inferenceSource}
            requestedMode={answer.requestedMode}
            latencyMs={answer.latencyMs}
            appCheckMode={config.appCheckMode}
            fallbackNote={answer.fallbackNote}
          />
          <p className="hint">{answer.routingReason}</p>
          <p className="hybrid-result-summary">{answer.answer}</p>
          {answer.citedEvidenceIds.length > 0 ? (
            <div
              className="hybrid-citation-chips"
              role="group"
              aria-label={zh ? "点击跳转可信出处" : "Grounded citations"}
            >
              {answer.citedEvidenceIds.map((eid) => {
                const matched = chunkById.get(eid);
                if (!matched) return null;
                return (
                  <button
                    key={eid}
                    type="button"
                    className="hybrid-cite-chip"
                    onClick={() => onOpen("content", matched.videoId, matched.evidenceId)}
                  >
                    {`[${eid}] ${matched.videoTitle ?? matched.videoId}${matched.timestamp ? ` · ${matched.timestamp}` : ""}`}
                  </button>
                );
              })}
            </div>
          ) : null}
        </div>
      ) : null}

      {error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  );
}

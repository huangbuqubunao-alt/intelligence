# Intelligence (`youtube-intel`)

**Public Beta (`v0.1.0`) · License: [Apache-2.0](LICENSE) · Local-First · Evidence-Grounded**

A **local-first, anti-hallucination, evidence-grounded** multi-source knowledge intelligence workspace that turns long-form videos (**YouTube**, **Bilibili**, local `.mp4`/`.mov`/`.mkv`/`.m4v`/`.wav`/`.mp3`/`.m4a`) and notes (`.md`/`.txt`) into auditable summaries, weekly briefs, topic evolution timelines, cross-source cited Q&A, visual keyframe analyses, and Obsidian `[[wikilinks]]` knowledge vaults.

> Defaults to **English UI and English output**. Switch between **English** and **Simplified Chinese (`zh-CN`)** anytime in `#Settings` (or inspect [中文简要说明](#chinese-summary--中文简要说明) below).

---

## Why This Is Not Another LLM Summary Wrapper

| Capability | Black-Box Summary Wrapper | **Intelligence (`youtube-intel`)** |
|---|---|---|
| **Multi-Source Ingestion** | Single YouTube URLs only | **YouTube + Bilibili (`BV...`) + Local Audio/Video (embedded subtitles & optional offline Whisper) + Markdown/Text** unified in one library |
| **Anti-Hallucination & Citations** | Unverified prose paragraphs | Hash-locked source transcripts + unit/numeric/entity claim verification + clickable `[E1]..[En]` **timestamped verbatim evidence** |
| **Honest Degradation** | Fabricates timestamps or fakes text on missing captions | Explicit metadata-only preview notices; `.md`/`.txt` omits fake `[00:00]` timestamps; missing speech runtime links directly to setup instead of reporting ready |
| **Visual Keyframe Analysis** | Ignores charts, slides, and on-screen figures | Filters informative keyframes (slides/charts), reads on-screen text and plots, and lets you click timestamps (`00:05`) to **seek directly in the inline player** |
| **Signal-to-Noise Filtering** | Treats 30s teasers like 1h lectures | Auto-folds sub-180s promotional `#shorts` into a collapsible drawer while protecting `>180s` technical talks |
| **Synthesis & Knowledge Output** | One-off isolated summaries | **Home Knowledge Momentum + Weekly Brief + Topic Evolution Timelines + Cross-Source Grounded Q&A + Scoped Obsidian `[[wikilinks]]` `.zip` Vault (with personal notes & todos)** |
| **Privacy & Cost Control** | Uploads data to hosted SaaS by default | **Zero telemetry**, SQLite WAL local persistence, free **Local Ollama** default + isolated **BYOK** (DeepSeek / OpenAI / Kimi), **zero silent cloud spend** |

---

## Architecture Overview

```mermaid
flowchart LR
    S["Sources (YouTube · Bilibili · Local Media / Markdown)"] --> A["Authority & SQLite WAL Ingestion"]
    A --> B["Verified Transcripts, Embedded Subtitles & Hash-Locked Evidence"]
    B --> C["Workspace AI Hub (Local Ollama / Isolated BYOK + Visual Keyframe Analyzer)"]
    C --> D["Briefs · Topic Clusters · Grounded Q&A · Personal Notes & Conflict Merge"]
    D --> E["Fast-Read API + React Workbench (http://127.0.0.1)"]
    D --> F["Scoped Obsidian [[wikilinks]] Markdown & Vault .zip"]
```

---

## Offline Demo Quickstart (`demo`)

After a one-time setup with network access (`uv sync` and `npm ci && npm run build`), launch the entire workspace **100% offline** in an isolated directory (`.var/demo-showcase`) pre-loaded with synthetic multi-source samples.

> **Synthetic Replay Notice**: `youtube-intel demo` ships with **6 synthetic multi-source items and a `demo-replay` deterministic responder** for testing UI workflows offline without an LLM. To run real local Ollama or cloud BYOK inference on your own material, use `youtube-intel start` or `serve-api` below.

```bash
# Step A (One-time setup, requires network): Install deps & build frontend
uv sync
cd frontend && npm ci && npm run build && cd ..

# Step B (100% offline runtime launch): Start single-port Demo UI + API
uv run youtube-intel demo
```

Open in browser: **http://127.0.0.1:8765/**

> Demo CLI options & directory safety:
> - `uv run youtube-intel demo --port 8877` — use a custom loopback port
> - `uv run youtube-intel demo --reset` — resets only demo data marked with `.demo-showcase-v1.json`; never deletes user-owned files
> - Refuses to overwrite non-empty unknown directories on first run

---

## Platform Support Matrix

| Platform | Dependency Install (`uv sync`) | Offline Demo (`demo`) & Daily Server (`serve-api`) | Offline Media Transcription (`mac-whisper`) |
|---|---|---|---|
| **macOS (Apple Silicon)** | Supported (Python 3.12) | **Verified** | Supported via `uv sync --extra mac-whisper` |
| **macOS (Intel) & Linux** | Supported (Python 3.12) | **Supported** (POSIX CI tested on Ubuntu 24.04 + Python 3.12) | Excluded from base install (`--extra mac-whisper` skipped) |
| **Windows 11 / 10 (WSL2)** | Supported inside WSL2 | **Supported via WSL2** | Excluded from base install |
| **Native Windows (non-WSL)** | Base `uv sync` resolves without `mlx-whisper` | **Blocked at runtime** (`fcntl` advisory locks require POSIX/WSL2) | Unsupported |

---

## Daily Local-First / BYOK Usage

### 1. Choose Your AI Backend
- **Local Free (Recommended — Zero Marginal Cost & Data Stays Local)**: Install [Ollama](https://ollama.com/), pull a local model (e.g. `ollama pull qwen3.5:9b` or `ollama pull qwen2.5:7b`), and configure/verify it on `#Settings`.
- **Cloud BYOK (Explicit Authorization + Zero Silent Background Spend)**: Configure DeepSeek, OpenAI, Kimi, or any OpenAI-compatible HTTPS endpoint on `#Settings`. API keys are stored in the OS Keychain / isolated secret store; **background auto-sync strictly blocks BYOK cloud calls and runs local models only**, backup/snapshot restores revoke prior cloud endpoint authorization until re-confirmed, and an explicit daily cloud call cap (`cloud_daily_call_limit`, default `30`) reserves budget before outbound requests.
- **Optional Apple Silicon Offline Transcription (`mac-whisper`)**:
  ```bash
  uv sync --extra mac-whisper
  ```

### 2. Zero-Config Quickstart (`start` — Live Workspace in 5 Minutes)

```bash
# 1. Check prerequisites without starting the server (auto-creates .var/workspace)
uv run youtube-intel start --check-only

# 2. Launch your local-first workspace (http://127.0.0.1:8765/)
uv run youtube-intel start

# Optional: point exports directly at your own Obsidian vault & custom port
uv run youtube-intel start --vault /path/to/your/ObsidianVault --port 8765
```

**5-Minute First-Run Checklist**:
1. Run `ollama pull qwen3.5:9b` (or `qwen2.5:7b`) for free local AI; install `ffmpeg` (`brew install ffmpeg` / `apt install ffmpeg`) if importing local `.mp4`/`.m4a` media without captions.
2. Import **1 YouTube/Bilibili URL + 1 local `.md` note** (or `.mp4` with slides/captions) in the UI (`http://127.0.0.1:8765/`).
3. Ask **1 cross-source comparison question** and verify clickable `?t=` / `[E#]` evidence; ask **1 out-of-corpus question** and verify honest `REFUSED_INSUFFICIENT_EVIDENCE` refusal; export a scoped or full `.zip` bundle into Obsidian.

### 3. Advanced: Custom Config (`serve-api`)

```bash
# 1. Copy example configs and set storage.vault_root to an existing directory
cp config/settings.example.yaml config/settings.yaml
cp config/channels.example.yaml config/channels.yaml

# 2. Check environment readiness (read-only)
uv run youtube-intel doctor

# 3. Serve the fast-read API + built frontend on one loopback port
uv run python -m youtube_intel serve-api \
  --database .var/owner/state.sqlite3 \
  --port 8765 \
  --web-dir frontend/dist
```

---

## Release Posture

`GET /api/v1/system` exposes live posture metadata transparently:

| Track | Status | Scope |
|---|---|---|
| **Core Workspace AI Hub & Workbench** | **`PUBLIC_BETA`** | YouTube / Bilibili / local audio-video & `.md` ingestion, Ollama & BYOK briefs, Visual Keyframe analysis, Topic Clusters, Cross-Source Grounded Q&A, Scoped Obsidian `.zip` export, Backup/Restore integrity validation. |
| **Governed Multi-Model Deep Analysis (`TASK-016`)** | **`EXPERIMENTAL`** | Legacy sealed multi-model audit route stays fail-closed unless explicitly qualified & enabled by the operator; disabled by default and never triggers silent charges. |

See [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) and [docs/operations.md](docs/operations.md) for governance and operational runbooks.

---

## Testing & Verification

```bash
# Backend lint, strict typing, and integration tests
uv run --frozen ruff check src tests
uv run --frozen mypy src
uv run --frozen python -m pytest tests/integration/test_workspace_intelligence_hub.py tests/integration/test_public_beta_demo_showcase.py tests/e2e/test_po_demo.py -q

# Frontend production build + Vitest suite
cd frontend && npm run build && npx vitest run
```

---

## License & Third-Party Dependency Boundary

- **First-party source code**: Licensed under the **Apache License, Version 2.0** (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).
- **Unbundled third-party runtime packages**: Source, `sdist`, and `wheel` artifacts do **not** vendor or redistribute runtime dependencies, CLI tools, or model weights. Operators install runtime dependencies separately in their own environment (e.g. `yt-dlp` and its transitive dependency `mutagen` [GPL-2.0-or-later], `ffmpeg`, `Ollama`, optional `mlx-whisper`, and pre-provisioned `o200k_base.tiktoken`); see [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) and [docs/SBOM.md](docs/SBOM.md).

---

## Chinese Summary · 中文简要说明

`Intelligence (youtube-intel)` 是一个**本地优先、反幻觉、可回溯原始时间轴证据**的多源知识情报工作台（支持 YouTube、Bilibili、本地音视频内封字幕/离线转写与 Markdown 笔记）：
- 默认界面与新建工作区输出语言为**英文（English）**，可在 `#Settings` 设置页随时切换回**简体中文（`zh-CN`）**。
- 支持本机免费 Ollama 模型与隔离授权的云端 BYOK（无静默后台扣费）、关键帧图表视觉识别与点击跳播、严格作用域隔离的 Obsidian `[[wikilinks]]` `.zip` 导出，以及完整备份校验与恢复。

"""Regression tests for Codex Chrome real-user UX audit remediation (2026-11-30)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.integration.test_codex_review_remediation import _build_env, _StubCompleter
from youtube_intel.local_content import LocalContentProvider
from youtube_intel.state import format_utc_datetime

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def test_p1_03_obsidian_bundle_includes_personal_notes_and_todos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _distill_stub(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
        return (
            {
                "headline_zh": "上午表面测温记录",
                "summary_zh": "上午十点树荫 24°C，日照 32°C，相差 8°C。",
                "score": 8.5,
                "score_reason_zh": "包含真实观测数值",
                "recommendation_tier": "MUST_WATCH",
                "content_bucket": "DEEP_DIVE",
                "topics_zh": ["城市测温"],
                "topic_cluster_zh": "城市微气候监测",
                "core_points": [
                    {
                        "text_zh": "上午树荫 24°C，日照 32°C，相差 8°C。",
                        "section_index": 0,
                        "evidence_quote": "上午十点树荫 24°C，日照 32°C，相差 8°C。",
                    }
                ],
                "product_opportunities_zh": [],
                "business_opportunities_zh": [],
                "filtered_noise_zh": [],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_distill_stub))
    repo = env["repo"]
    data_root = env["data_root"]
    hub = env["hub"]
    provider = LocalContentProvider(repo, data_root, now=lambda: NOW)

    b1 = "上午十点树荫 24°C，日照 32°C，相差 8°C。".encode("utf-8")
    b2 = "未点击 AI 提炼的本地记录。".encode("utf-8")
    distilled_res = provider.import_stream("temp-note.md", io.BytesIO(b1), len(b1))
    undistilled_res = provider.import_stream("field-note.md", io.BytesIO(b2), len(b2))
    hub.distill_video(distilled_res.content_id)
    ts = format_utc_datetime(NOW)

    personal_notes = {
        distilled_res.content_id: {
            "text": "个人研究批注：上午温差 8°C\n- [ ] 补测下午四点",
            "tags": ["测温", "复核"],
            "updatedAt": ts,
        },
        undistilled_res.content_id: {
            "text": "独立文档待办事项\n- [ ] 校准传感器",
            "tags": ["仪器"],
            "updatedAt": ts,
        },
    }

    _, zip_bytes, counts, index_md = hub.build_obsidian_vault_zip(
        scope="all",
        personal_notes=personal_notes,
    )
    assert counts["personal_notes"] == 2
    assert "## 5. 独立个人批注与待办" in index_md

    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        distilled_files = [n for n in names if n.startswith("03-视频深度笔记/")]
        standalone_files = [n for n in names if n.startswith("05-个人批注与待办/")]
        assert len(distilled_files) == 1
        assert len(standalone_files) == 1
        distilled_content = zf.read(distilled_files[0]).decode("utf-8")
        standalone_content = zf.read(standalone_files[0]).decode("utf-8")
        assert "## 我的思考与批注" in distilled_content
        assert "- [ ] 补测下午四点" in distilled_content
        assert "`#测温`" in distilled_content
        assert "- [ ] 校准传感器" in standalone_content
        assert "`#仪器`" in standalone_content


def test_p1_02_whisper_download_stdlib_fallback_without_huggingface_hub(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins
    import importlib
    import json
    import struct

    env = _build_env(tmp_path, monkeypatch)
    hub = env["hub"]

    real_import = builtins.__import__

    def _blocking_import(name: str, *args: object, **kwargs: object):
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise ModuleNotFoundError("No module named 'huggingface_hub'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _blocking_import)

    valid_safetensors = struct.pack("<Q", 2) + b"{}"

    class _FakeResp:
        def __init__(self, body: bytes, url: str) -> None:
            self._buf = io.BytesIO(body)
            self._url = url
            self.headers = {"Content-Length": str(len(body))}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return self._url

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    requests_seen: list[str] = []

    class _FakeOpener:
        def open(self, req: object, timeout: float = 30.0) -> _FakeResp:
            del timeout
            url = req.full_url if hasattr(req, "full_url") else str(req)  # type: ignore[union-attr]
            requests_seen.append(url)
            if url.endswith("/api/models/mlx-community/whisper-small-mlx"):
                payload = {
                    "siblings": [
                        {"rfilename": "config.json"},
                        {"rfilename": "weights.safetensors"},
                        {"rfilename": "../escape.txt"},
                    ]
                }
                return _FakeResp(json.dumps(payload).encode("utf-8"), url)
            if url.endswith("/resolve/main/config.json"):
                return _FakeResp(b'{"model_type":"whisper"}', url)
            if url.endswith("/resolve/main/weights.safetensors"):
                return _FakeResp(valid_safetensors, url)
            raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(hub, "_build_whisper_https_opener", lambda: _FakeOpener())
    events: list[dict[str, object]] = []
    out_dir = hub._default_whisper_download(
        "mlx-community/whisper-small-mlx",
        "small-mlx",
        "cn_mirror",
        events.append,
    )
    assert out_dir.is_dir()
    assert (out_dir / "config.json").read_bytes() == b'{"model_type":"whisper"}'
    assert (out_dir / "weights.safetensors").read_bytes() == valid_safetensors
    assert not (out_dir.parent / "escape.txt").exists()
    assert any(u.startswith("https://hf-mirror.com/") for u in requests_seen)
    assert any(int(ev.get("total_bytes") or 0) > 0 for ev in events)
    assert importlib.import_module("json") is json


def test_p1_02_preflight_honest_asr_reporting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import importlib.util

    from youtube_intel.workspace_launcher import (
        LocalWorkspaceRuntime,
        WorkspacePreflight,
        collect_workspace_preflight,
        format_startup_banner,
    )

    real_find_spec = importlib.util.find_spec

    def _fake_find_spec(name: str, package: str | None = None):
        if name == "mlx_whisper":
            return None
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec)
    web_dir = tmp_path / "dist"
    web_dir.mkdir(parents=True)
    (web_dir / "index.html").write_text("<html></html>", encoding="utf-8")

    pf = collect_workspace_preflight(
        tmp_path,
        web_dir=web_dir,
        ollama_probe=lambda _url: (True, ("qwen3.5:9b", "gemma3:4b")),
        ollama_vision_probe=lambda _url, m: m == "gemma3:4b",
    )
    assert pf.asr_engine_available is False
    forced_pf = WorkspacePreflight(
        platform_supported=True,
        frontend_ready=True,
        ollama_reachable=True,
        ollama_models=("qwen3.5:9b", "gemma3:4b"),
        yt_dlp_available=True,
        ffmpeg_available=True,
        web_dir=web_dir,
        ollama_vision_ready=True,
        ollama_vision_models=("gemma3:4b",),
        asr_engine_available=pf.asr_engine_available,
        asr_engine_label=pf.asr_engine_label,
    )
    fake_runtime = LocalWorkspaceRuntime(  # type: ignore[arg-type]
        project_root=tmp_path,
        workspace_root=tmp_path / ".var",
        database=tmp_path / ".var" / "state.sqlite3",
        data_root=tmp_path / ".var" / "data",
        vault_root=tmp_path / ".var" / "vault",
        web_dir=web_dir,
        settings_path=tmp_path / "settings.json",
        channels_path=tmp_path / "channels.json",
        config=None,  # type: ignore[arg-type]
        preflight=forced_pf,
        composition=None,  # type: ignore[arg-type]
        hub=None,  # type: ignore[arg-type]
        fast_app=None,  # type: ignore[arg-type]
    )
    banner = format_startup_banner(
        fake_runtime, port=18899, serve_web=True, check_only=True
    )
    assert "[ALL READY]" not in banner
    assert "transcription & frame extraction ready" not in banner
    assert "[READY WITH WARNINGS]" in banner
    assert "Speech ASR" in banner


def test_p2_03_embedded_mp4_subtitles_extracted_without_whisper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from youtube_intel.offline_transcription import media_tool

    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is None or media_tool("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe required for mov_text mux test")

    srt_path = tmp_path / "captions.srt"
    srt_path.write_text(
        "1\n00:00:00,000 --> 00:00:01,500\n第一段嵌入式字幕：树荫测温 24°C。\n\n"
        "2\n00:00:01,600 --> 00:00:02,800\n第二段嵌入式字幕：日照测温 32°C。\n",
        encoding="utf-8",
    )
    mp4_path = tmp_path / "captioned-demo.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:d=3",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=mono:sample_rate=16000",
            "-i",
            str(srt_path),
            "-t",
            "3",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-map",
            "2:s:0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-c:s",
            "mov_text",
            "-metadata:s:s:0",
            "language=zho",
            str(mp4_path),
        ],
        check=True,
    )

    class _ExplodingTranscriber:
        def transcribe(self, *_a: object, **_kw: object):
            raise AssertionError("Whisper transcriber must not run when mov_text subtitles exist")

    env = _build_env(tmp_path, monkeypatch)
    repo = env["repo"]
    data_root = env["data_root"]
    provider = LocalContentProvider(
        repo,
        data_root,
        transcriber=_ExplodingTranscriber(),
        now=lambda: NOW,
    )
    raw = mp4_path.read_bytes()
    result = provider.import_stream("captioned-demo.mp4", io.BytesIO(raw), len(raw))
    assert result.status == "READY"
    loaded = repo.get_verified_timed_transcript(video_id=result.content_id)
    assert loaded is not None
    assert len(loaded.cues) == 2
    assert "树荫测温 24°C" in loaded.cues[0].text
    assert "日照测温 32°C" in loaded.cues[1].text


def test_p1_04_cross_source_numeric_synthesis_preserved_and_conflict_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _qa_stub(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
        return (
            {
                "answerable": True,
                "answer_zh": (
                    "上午温差为 8°C，午间温差为 9°C [E1][E2]。"
                    "两篇记录均为单点表面温度对比，不能直接推断因果关系 [E1][E2]。"
                ),
                "key_takeaways_zh": [
                    "上午十点树荫 24°C 与日照 32°C 相差 8°C，午间一点树荫 26°C 与日照 35°C 相差 9°C [E1][E2]"
                ],
                "action_items_zh": ["补充全天连续采样点以验证趋势 [E1][E2]"],
                "citations": [
                    {"ref": "E1", "note_zh": "上午十点树荫 24°C，日照 32°C，两者相差 8°C。"},
                    {"ref": "E2", "note_zh": "午间一点树荫 26°C，日照 35°C，两者相差 9°C。"},
                ],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_qa_stub))
    repo = env["repo"]
    data_root = env["data_root"]
    hub = env["hub"]
    provider = LocalContentProvider(repo, data_root, now=lambda: NOW)

    b1 = "上午十点树荫 24°C，日照 32°C，两者相差 8°C。".encode("utf-8")
    b2 = "午间一点树荫 26°C，日照 35°C，两者相差 9°C。".encode("utf-8")
    r1 = provider.import_stream("morning.md", io.BytesIO(b1), len(b1))
    r2 = provider.import_stream("noon.md", io.BytesIO(b2), len(b2))

    session = hub.ask_research_question(
        {
            "question": "上午和午间的温差分别是多少？能直接推断因果关系吗？",
            "video_ids": [r1.content_id, r2.content_id],
        }
    )["session"]
    assert session["scope"]["refused"] is False
    assert "8°C" in str(session["answer_zh"])
    assert "9°C" in str(session["answer_zh"])

    from youtube_intel.workspace_intelligence_hub import (
        _evaluate_clause_against_cited_evidence,
    )

    ok_swap, err_swap, grade_swap = _evaluate_clause_against_cited_evidence(
        "甲产品收入增长 10% [E1]",
        ["甲产品收入增长 20%，乙产品收入增长 10%。"],
    )
    assert ok_swap is False
    assert err_swap == "CITATION_FACT_CONFLICT"
    assert grade_swap == "REJECTED"


def test_p1_05_and_p2_10_domain_neutral_cluster_and_topics_endpoint_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _non_ai_stub(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
        return (
            {
                "headline_zh": "城市地表微气候上午实测温差达 8°C",
                "summary_zh": "上午十点树荫 24°C，日照路面 32°C，两者相差 8°C。",
                "score": 8.2,
                "score_reason_zh": "实测温度数据明确，可直接用于城市热岛比较。",
                "recommendation_tier": "MUST_WATCH",
                "content_bucket": "DEEP_DIVE",
                "topics_zh": ["城市微气候测温"],
                "topic_cluster_zh": "",
                "core_points": [
                    {
                        "text_zh": "上午树荫 24°C，日照 32°C，两者相差 8°C。",
                        "section_index": 0,
                        "evidence_quote": "上午十点树荫 24°C，日照 32°C，两者相差 8°C。",
                    }
                ],
                "product_opportunities_zh": [],
                "business_opportunities_zh": [],
                "filtered_noise_zh": [],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_non_ai_stub))
    repo = env["repo"]
    data_root = env["data_root"]
    hub = env["hub"]
    fast_app = env["fast_app"]
    provider = LocalContentProvider(repo, data_root, now=lambda: NOW)

    b1 = "上午十点树荫 24°C，日照 32°C，两者相差 8°C。".encode("utf-8")
    res = provider.import_stream("urban-heat.md", io.BytesIO(b1), len(b1))
    dist = hub.distill_video(res.content_id)
    brief = dist["ai_brief"]

    assert brief["topic_cluster_zh"] == "城市微气候测温"
    assert brief["topic_cluster_zh"] != "AI Agent 与自动化架构"

    status_code, payload = fast_app.handle("GET", "/api/v1/topics")
    assert status_code == 200
    clusters = payload.get("ai_topic_clusters") or []
    matched = [c for c in clusters if c.get("name") == "城市微气候测温"]
    assert len(matched) == 1
    assert matched[0]["video_count"] == 1
    assert res.content_id in matched[0]["video_ids"]


def test_p2_05_blank_and_portrait_frames_filtered_out(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from youtube_intel.offline_transcription import media_tool
    from youtube_intel.visual_keyframes import (
        extract_video_keyframes,
        is_blank_or_solid_frame,
    )

    assert is_blank_or_solid_frame(bytes([255] * 72)) is True
    assert is_blank_or_solid_frame(bytes(range(72))) is False

    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg required for blank-frame test")

    # Build a 4s MP4: 0-2s solid white blank screen + 2-4s textured SMPTE testsrc grid
    mp4_path = tmp_path / "white-then-chart.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=white:s=320x240:d=2",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=320x240:d=2",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4_path),
        ],
        check=True,
    )
    kf_out = tmp_path / "kf_out"
    frames = extract_video_keyframes(mp4_path, kf_out, duration_seconds=4.0, max_frames=4)
    assert len(frames) >= 1
    assert all(not kf.is_blank for kf in frames)
    assert all(kf.timestamp_ms >= 1800 for kf in frames)

    # Also verify SPEAKER / OTHER cannot leak into informative slides/charts even if vision returns has_visual_info=True
    env = _build_env(tmp_path / "hub_env", monkeypatch)
    repo = env["repo"]
    data_root = env["data_root"]
    hub = env["hub"]
    provider = LocalContentProvider(repo, data_root, now=lambda: NOW)
    raw = mp4_path.read_bytes()
    imp = provider.import_stream("speaker-leak.mp4", io.BytesIO(raw), len(raw))

    def _leaky_vision(*, image_paths: list[Path], **_kw: object):
        return (
            {
                "visual_summary_zh": "仅基于可见画面客观描述。",
                "visual_takeaways_zh": ["包含图表与测试画面。"],
                "frames": [
                    {
                        "frame_index": idx,
                        "frame_kind": "SPEAKER" if idx == 1 else "CHART",
                        "has_visual_info": True,
                        "title_zh": f"测试帧 {idx}",
                        "visual_detail_zh": f"细节 {idx}",
                    }
                    for idx in range(1, len(image_paths) + 1)
                ],
            },
            "ollama",
            "qwen3.5:9b",
        )

    monkeypatch.setattr(hub, "_complete_vision_json", _leaky_vision)
    result = hub.analyze_video_keyframes(imp.content_id)
    analysis = result["analysis"]
    assert isinstance(analysis, dict)
    out_frames = analysis["frames"]
    assert isinstance(out_frames, list) and len(out_frames) >= 1
    assert out_frames[0]["frame_kind"] == "SPEAKER"
    assert out_frames[0]["has_visual_info"] is False
    assert out_frames[0]["transcript_fusion_zh"] == ""


def test_r2_p1_01_limited_obsidian_scope_excludes_out_of_scope_private_notes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _distill_by_prompt(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt
        is_must = "必看素材" in user_prompt
        return (
            {
                "headline_zh": "必看主题笔记" if is_must else "普通素材笔记",
                "summary_zh": "核心摘要。",
                "score": 8.6 if is_must else 6.0,
                "score_reason_zh": "评分理由",
                "recommendation_tier": "MUST_WATCH" if is_must else "SKIP",
                "content_bucket": "DEEP_DIVE",
                "topics_zh": ["测温研究"],
                "topic_cluster_zh": "测温研究",
                "core_points": [
                    {
                        "text_zh": "核心观点",
                        "section_index": 0,
                        "evidence_quote": "核心证据",
                    }
                ],
                "product_opportunities_zh": [],
                "business_opportunities_zh": [],
                "filtered_noise_zh": [],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_distill_by_prompt))
    repo = env["repo"]
    hub = env["hub"]
    provider = LocalContentProvider(repo, env["data_root"], now=lambda: NOW)

    must_bytes = "必看素材 核心证据。".encode("utf-8")
    skip_bytes = "非必看已提炼素材 核心证据。".encode("utf-8")
    undistilled_bytes = "未提炼隐私草稿 仅供内部观察。".encode("utf-8")
    must_res = provider.import_stream("must.md", io.BytesIO(must_bytes), len(must_bytes))
    skip_res = provider.import_stream("skip.md", io.BytesIO(skip_bytes), len(skip_bytes))
    undist_res = provider.import_stream("undistilled.md", io.BytesIO(undistilled_bytes), len(undistilled_bytes))
    hub.distill_video(must_res.content_id)
    hub.distill_video(skip_res.content_id)

    ts = format_utc_datetime(NOW)
    personal_notes = {
        must_res.content_id: {
            "text": "必看笔记内部批注\n- [ ] FOLLOWUP-MUST",
            "tags": ["必看标签"],
            "updatedAt": ts,
        },
        skip_res.content_id: {
            "text": "OUT_OF_SCOPE_SKIP_SECRET\n- [ ] SECRET_SKIP_TODO",
            "tags": ["保密"],
            "updatedAt": ts,
        },
        undist_res.content_id: {
            "text": "OUT_OF_SCOPE_UNDISTILLED_SECRET\n- [ ] SECRET_UNDIST_TODO",
            "tags": ["私密"],
            "updatedAt": ts,
        },
    }

    for restricted_scope in ("must_watch", "starred"):
        _, zip_bytes, counts, index_md = hub.build_obsidian_vault_zip(
            scope=restricted_scope,
            personal_notes=personal_notes,
        )
        assert "05-个人批注与待办" not in index_md
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = zf.namelist()
            assert not any(n.startswith("05-个人批注与待办/") for n in names)
            joined = "\n".join(
                zf.read(n).decode("utf-8", errors="replace")
                for n in names
                if n.endswith(".md")
            )
            assert "OUT_OF_SCOPE_SKIP_SECRET" not in joined
            assert "OUT_OF_SCOPE_UNDISTILLED_SECRET" not in joined
            assert "SECRET_SKIP_TODO" not in joined
            assert "SECRET_UNDIST_TODO" not in joined
            if restricted_scope == "must_watch":
                assert counts["personal_notes"] == 1
                assert "FOLLOWUP-MUST" in joined
            else:
                assert counts["personal_notes"] == 0
                assert "FOLLOWUP-MUST" not in joined

    # Full scope includes undistilled standalone note, without duplicating distilled skip_res in 05/
    _, all_zip_bytes, all_counts, _ = hub.build_obsidian_vault_zip(
        scope="all",
        personal_notes=personal_notes,
    )
    with zipfile.ZipFile(io.BytesIO(all_zip_bytes), "r") as zf_all:
        standalone = [n for n in zf_all.namelist() if n.startswith("05-个人批注与待办/")]
        assert len(standalone) == 1
        assert "OUT_OF_SCOPE_UNDISTILLED_SECRET" in zf_all.read(standalone[0]).decode("utf-8")
        assert all_counts["personal_notes"] == 3


def test_r2_p1_02_verifier_rejects_wrong_units_and_ungrounded_extrapolations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from youtube_intel.workspace_intelligence_hub import (
        _evaluate_clause_against_cited_evidence,
    )

    excerpts = [
        "上午十点树荫 24°C，日照 32°C，两者相差 8°C。",
        "午间一点树荫 26°C，日照 35°C，两者相差 9°C。目前仅有表面读数对比，不能因此推断因果关系。",
    ]

    ok_bad_unit, err_bad_unit, _ = _evaluate_clause_against_cited_evidence(
        "上午温差为 8 米，午间温差为 9°C [E1][E2]",
        excerpts,
    )
    assert ok_bad_unit is False
    assert err_bad_unit == "CITATION_FACT_CONFLICT"

    ok_bare_unit, _, _ = _evaluate_clause_against_cited_evidence(
        "上午温差为 8 [E1]",
        [excerpts[0]],
    )
    assert ok_bare_unit is False

    ok_comma_extra, err_comma_extra, _ = _evaluate_clause_against_cited_evidence(
        "上午温差为 8°C，午间温差为 9°C，并证实药物能降低死亡率 [E1][E2]",
        excerpts,
    )
    assert ok_comma_extra is False
    assert err_comma_extra == "UNSUPPORTED_CLAIM_UNVERIFIED"

    ok_inline_extra, err_inline_extra, _ = _evaluate_clause_against_cited_evidence(
        "上午温差为 8°C 并证实药物能降低死亡率 [E1]",
        [excerpts[0]],
    )
    assert ok_inline_extra is False
    assert err_inline_extra == "UNSUPPORTED_CLAIM_UNVERIFIED"

    ok_valid, _, _ = _evaluate_clause_against_cited_evidence(
        "上午温差为 8°C，午间温差为 9°C，同时不能据此推断因果关系 [E1][E2]",
        excerpts,
    )
    assert ok_valid is True

    # End-to-end session verification: prunes "8 米" clause and rejects ungrounded drug extrapolation
    def _bad_unit_then_extra_stub(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
        return (
            {
                "answerable": True,
                "answer_zh": (
                    "上午温差为 8 米，午间温差为 9°C [E1][E2]。"
                    "上午温差为 8°C 并证实药物能降低死亡率 [E1]。"
                ),
                "key_takeaways_zh": [],
                "action_items_zh": [],
                "citations": [
                    {"ref": "E1", "note_zh": "上午 8°C"},
                    {"ref": "E2", "note_zh": "午间 9°C"},
                ],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_bad_unit_then_extra_stub))
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)
    b1 = excerpts[0].encode("utf-8")
    b2 = excerpts[1].encode("utf-8")
    r1 = provider.import_stream("m1.txt", io.BytesIO(b1), len(b1))
    r2 = provider.import_stream("m2.txt", io.BytesIO(b2), len(b2))
    session = env["hub"].ask_research_question(
        {
            "question": "上午和午间温差是多少？",
            "video_ids": [r1.content_id, r2.content_id],
        }
    )["session"]
    assert "8 米" not in str(session["answer_zh"])
    assert "降低死亡率" not in str(session["answer_zh"])


def test_r2_p1_03_multi_paragraph_numeric_retrieval_includes_noon_readings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_prompts: list[str] = []

    def _capture_qa(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt
        captured_prompts.append(user_prompt)
        import re as _re

        e_morning = "E1"
        e_noon = "E2"
        e_causal = "E3"
        for line in user_prompt.splitlines():
            m = _re.match(r"^\[(E\d+)\]\s+", line)
            if not m:
                continue
            ref_id = m.group(1)
            if "8°C" in line:
                e_morning = ref_id
            elif "9°C" in line:
                e_noon = ref_id
            elif "因果关系" in line:
                e_causal = ref_id
        return (
            {
                "answerable": True,
                "answer_zh": (
                    f"上午温差为 8°C [{e_morning}]，午间温差为 9°C [{e_noon}]。"
                    f"仅凭读数不能推断因果关系 [{e_causal}]。"
                ),
                "key_takeaways_zh": [f"上午相差 8°C [{e_morning}]，午间相差 9°C [{e_noon}]"],
                "action_items_zh": [f"控制环境变量后再做复测 [{e_causal}]"],
                "citations": [
                    {"ref": e_morning, "note_zh": "上午测温相差 8°C"},
                    {"ref": e_noon, "note_zh": "午间测温相差 9°C"},
                    {"ref": e_causal, "note_zh": "不能推断因果关系"},
                ],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_capture_qa))
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)
    doc1 = "环境微气候记录一\n\n上午十点树荫 24°C，日照 32°C，两者相差 8°C。\n\n测温设备置于离地 1 米处。".encode("utf-8")
    doc2 = (
        "温度记录-复测备忘\n\n"
        "午间一点树荫 26°C，日照 35°C，两者相差 9°C。\n\n"
        "对比说明：上午与午间数据均为单次表面测温，只能说明环境照射差异，不能因此推断因果关系，也不能外推到材料之外的结论。"
    ).encode("utf-8")
    provider.import_stream("温度记录-原始笔记.txt", io.BytesIO(doc1), len(doc1))
    provider.import_stream("温度记录-复测备忘.txt", io.BytesIO(doc2), len(doc2))

    session = env["hub"].ask_research_question(
        {"question": "上午和午间的温差分别是多少？能据此推断因果关系吗？"}
    )["session"]
    assert captured_prompts
    prompt_body = captured_prompts[0]
    assert "8°C" in prompt_body
    assert "9°C" in prompt_body
    assert "不能因此推断因果关系" in prompt_body
    assert session["scope"]["refused"] is False
    assert "8°C" in str(session["answer_zh"])
    assert "9°C" in str(session["answer_zh"])


def test_r2_p1_04_p1_07_whisper_redirect_security_integrity_budget_and_runtime_honesty(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins
    import importlib.util
    import json
    import struct
    import time
    import urllib.error
    import urllib.request

    from youtube_intel.workspace_intelligence_hub import (
        _StrictHttpsRedirectHandler,
        _validate_whisper_model_dir,
    )

    # 1. Strict HTTPS redirect handler blocks HTTP downgrade, loopback, and >5 hops
    handler = _StrictHttpsRedirectHandler()
    req0 = urllib.request.Request("https://huggingface.co/api/models/test/m", method="GET")
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(
            req0, None, 302, "Found", {}, "http://cdn.example.com/weights.npz"
        )
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(
            req0, None, 302, "Found", {}, "https://127.0.0.1/weights.npz"
        )
    req_hops = urllib.request.Request("https://huggingface.co/a", method="GET")
    setattr(req_hops, "_whisper_redirect_hops", 5)
    with pytest.raises(urllib.error.URLError):
        handler.redirect_request(
            req_hops, None, 302, "Found", {}, "https://cdn-lfs.huggingface.co/weights.npz"
        )

    # 2. Container validator rejects truncated NPZ / truncated safetensors & accepts valid containers
    bad_dir = tmp_path / "bad_npz"
    bad_dir.mkdir()
    (bad_dir / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    (bad_dir / "weights.npz").write_bytes(b"PK\x03\x04TRUNCATED_NOT_A_VALID_ZIP")
    assert _validate_whisper_model_dir(bad_dir) is False

    good_dir = tmp_path / "good_npz"
    good_dir.mkdir()
    (good_dir / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
    with zipfile.ZipFile(good_dir / "weights.npz", "w") as zf:
        zf.writestr("layer.npy", b"\x93NUMPY\x01\x00")
    assert _validate_whisper_model_dir(good_dir) is True

    # 3. _download_hf_repo_via_urllib rejects Content-Length mismatch & repo file count budget
    env = _build_env(tmp_path / "dl_env", monkeypatch)
    hub = env["hub"]
    real_import = builtins.__import__

    def _no_hf(name: str, *args: object, **kwargs: object):
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise ModuleNotFoundError("No module named 'huggingface_hub'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _no_hf)

    class _TruncatedResp:
        def __init__(self, body: bytes, declared_len: int, url: str) -> None:
            self._buf = io.BytesIO(body)
            self._url = url
            self.headers = {"Content-Length": str(declared_len)}

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return self._url

        def __enter__(self) -> _TruncatedResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    class _TruncatedOpener:
        def open(self, req: object, timeout: float = 30.0) -> _TruncatedResp:
            del timeout
            url = req.full_url if hasattr(req, "full_url") else str(req)  # type: ignore[union-attr]
            if "/api/models/" in url:
                payload = json.dumps(
                    {"siblings": [{"rfilename": "config.json"}, {"rfilename": "weights.npz"}]}
                ).encode("utf-8")
                return _TruncatedResp(payload, len(payload), url)
            if url.endswith("config.json"):
                b = b'{"model_type":"whisper"}'
                return _TruncatedResp(b, len(b), url)
            # Declare 400 bytes, deliver truncated NPZ bytes
            return _TruncatedResp(b"PK\x03\x04SHORT", 400, url)

    monkeypatch.setattr(hub, "_build_whisper_https_opener", lambda: _TruncatedOpener())
    with pytest.raises(RuntimeError):
        hub._default_whisper_download(
            "mlx-community/whisper-small-mlx", "small-mlx", "cn_mirror", lambda _p: None
        )
    assert not (hub._project_root / ".local-transcription" / "model.json").exists()
    assert not (hub._project_root / ".local-transcription" / "models" / "small-mlx").exists()

    # 4. File count > 32 rejected
    class _TooManyFilesOpener:
        def open(self, req: object, timeout: float = 30.0) -> _TruncatedResp:
            del timeout
            url = req.full_url if hasattr(req, "full_url") else str(req)  # type: ignore[union-attr]
            siblings = [{"rfilename": "config.json"}, {"rfilename": "weights.npz"}] + [
                {"rfilename": f"extra_{i}.json"} for i in range(40)
            ]
            payload = json.dumps({"siblings": siblings}).encode("utf-8")
            return _TruncatedResp(payload, len(payload), url)

    monkeypatch.setattr(hub, "_build_whisper_https_opener", lambda: _TooManyFilesOpener())
    with pytest.raises(RuntimeError):
        hub._default_whisper_download(
            "mlx-community/whisper-small-mlx", "small-mlx", "cn_mirror", lambda _p: None
        )

    # 5. Valid downloaded weights without mlx_whisper runtime MUST stay not-ready & report runtime_missing
    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **kw: None if name == "mlx_whisper" else orig_find_spec(name, *a, **kw),
    )

    def _valid_runner(_model_id: str, slug: str, _mirror: str, _report: object) -> Path:
        dest = hub._project_root / ".local-transcription" / "models" / slug
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
        (dest / "weights.safetensors").write_bytes(struct.pack("<Q", 2) + b"{}")
        return dest

    hub2 = _build_env(tmp_path / "no_runtime_env", monkeypatch)["hub"]
    hub2._whisper_download_runner = _valid_runner
    hub2.start_whisper_download("mlx-community/whisper-small-mlx", mirror="cn_mirror")
    st: dict[str, object] = {}
    for _ in range(50):
        st = hub2.get_whisper_download_status()
        if st["state"] in {"runtime_missing", "succeeded", "failed"}:
            break
        time.sleep(0.02)
    assert st["state"] == "runtime_missing"
    assert hub2.has_media_transcriber() is False
    settings = hub2.get_settings()
    assert settings["whisper_weights_ready"] is True
    assert settings["whisper_runtime_installed"] is False
    assert settings["local_mlx_Whisper_ready"] is False


def test_r2_p1_05_server_side_cancel_prevents_qa_and_visual_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import threading
    from http import HTTPStatus

    from youtube_intel.local_api import ApiError
    from youtube_intel.offline_transcription import media_tool

    started = threading.Event()
    proceed = threading.Event()

    def _slow_qa(*, system_prompt: str, user_prompt: str, **_kw: object) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
        started.set()
        proceed.wait(timeout=3.0)
        return (
            {
                "answerable": True,
                "answer_zh": "上午温差为 8°C [E1]。",
                "key_takeaways_zh": ["上午相差 8°C [E1]"],
                "action_items_zh": [],
                "citations": [{"ref": "E1", "note_zh": "上午 8°C"}],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_slow_qa))
    hub = env["hub"]
    fast_app = env["fast_app"]
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)
    b1 = "上午十点树荫 24°C，日照 32°C，两者相差 8°C。".encode("utf-8")
    provider.import_stream("note.md", io.BytesIO(b1), len(b1))

    result_box: dict[str, object] = {}

    def _run_qa() -> None:
        try:
            result_box["res"] = fast_app.handle(
                "POST",
                "/api/v1/workspace-ai/research/ask",
                json.dumps(
                    {
                        "question": "CANCEL_SENTINEL_QUESTION 上午温差是多少？",
                        "client_request_id": "qa-cancel-r2-1",
                    }
                ).encode("utf-8"),
            )
        except Exception as exc:  # noqa: BLE001
            result_box["exc"] = exc

    import json

    t = threading.Thread(target=_run_qa)
    t.start()
    assert started.wait(timeout=2.0)
    c_status, c_body = fast_app.handle(
        "POST",
        "/api/v1/workspace-ai/requests/qa-cancel-r2-1/cancel",
        b"{}",
    )
    assert c_status == HTTPStatus.OK
    assert c_body["cancelled"] is True
    proceed.set()
    t.join(timeout=3.0)

    status, err_body = result_box["res"]  # type: ignore[misc]
    assert status == HTTPStatus.CONFLICT
    assert err_body["error"]["code"] == "REQUEST_CANCELLED"  # type: ignore[index]
    assert hub.list_research_sessions()["sessions"] == []

    _, zip_bytes, _, _ = hub.build_obsidian_vault_zip(scope="all")
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert not any("CANCEL_SENTINEL" in name for name in zf.namelist())
        for name in zf.namelist():
            if name.endswith(".md"):
                assert "CANCEL_SENTINEL_QUESTION" not in zf.read(name).decode("utf-8")

    # Visual keyframe cancellation leaves zero DB rows and zero staging/generation artifacts
    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is not None:
        mp4 = tmp_path / "cancel-vis.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=s=320x240:d=2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(mp4),
            ],
            check=True,
        )
        raw_mp4 = mp4.read_bytes()
        imp = provider.import_stream("cancel-vis.mp4", io.BytesIO(raw_mp4), len(raw_mp4))
        v_started = threading.Event()
        v_proceed = threading.Event()

        def _slow_vis(*, image_paths: list[Path], **_kw: object):
            v_started.set()
            v_proceed.wait(timeout=3.0)
            return (
                {
                    "visual_summary_zh": "测试画面",
                    "visual_takeaways_zh": ["测试"],
                    "frames": [
                        {
                            "frame_index": 1,
                            "frame_kind": "CHART",
                            "has_visual_info": True,
                            "title_zh": "不应落库",
                            "visual_detail_zh": "不应落库",
                        }
                        for _ in image_paths
                    ],
                },
                "ollama",
                "qwen3.5:9b",
            )

        monkeypatch.setattr(hub, "_complete_vision_json", _slow_vis)
        v_box: dict[str, object] = {}

        def _run_vis() -> None:
            try:
                hub.analyze_video_keyframes(
                    imp.content_id, client_request_id="vis-cancel-r2-1"
                )
            except ApiError as exc:
                v_box["err"] = exc

        vt = threading.Thread(target=_run_vis)
        vt.start()
        assert v_started.wait(timeout=3.0)
        hub.cancel_client_request("vis-cancel-r2-1")
        v_proceed.set()
        vt.join(timeout=3.0)

        assert isinstance(v_box.get("err"), ApiError)
        assert v_box["err"].code == "REQUEST_CANCELLED"
        assert hub.get_video_visual_analysis(imp.content_id) is None
        kf_root = hub._project_root / ".workspace-ai" / "keyframes"
        leftover_jpgs = list(kf_root.rglob("*.jpg")) if kf_root.exists() else []
        assert leftover_jpgs == []


def test_r2_p2_03_duplicate_upgrade_and_repeated_timed_subtitle_cues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from youtube_intel.offline_transcription import media_tool

    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is None or media_tool("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe required for repeated cue / duplicate upgrade test")

    # 1. Repeated identical cue text at 0.1s and 5.0s must both be preserved
    srt_path = tmp_path / "repeat.srt"
    srt_path.write_text(
        "1\n00:00:00,100 --> 00:00:01,000\n重复测试句：当前画面保持不变。\n\n"
        "2\n00:00:05,000 --> 00:00:06,000\n重复测试句：当前画面保持不变。\n",
        encoding="utf-8",
    )
    mp4_path = tmp_path / "repeat-demo.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:d=7",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=mono:sample_rate=16000",
            "-i",
            str(srt_path),
            "-t",
            "7",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-map",
            "2:s:0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-c:s",
            "mov_text",
            "-metadata:s:s:0",
            "language=zho",
            str(mp4_path),
        ],
        check=True,
    )

    env = _build_env(tmp_path, monkeypatch)
    repo = env["repo"]
    provider = LocalContentProvider(repo, env["data_root"], now=lambda: NOW)
    raw = mp4_path.read_bytes()

    # Simulate legacy record stuck at TRANSCRIPTION_UNAVAILABLE before embedded-subtitle upgrade
    res_first = provider.import_stream("repeat-demo.mp4", io.BytesIO(raw), len(raw))
    assert res_first.status == "READY"
    loaded = repo.get_verified_timed_transcript(video_id=res_first.content_id)
    assert loaded is not None
    assert len(loaded.cues) == 2
    assert loaded.cues[0].start_ms <= 500
    assert loaded.cues[1].start_ms >= 4800

    # Downgrade status on a separate env/provider to TRANSCRIPTION_UNAVAILABLE (simulating pre-fix import),
    # then re-upload same MP4 -> duplicate must upgrade in-place to READY!
    env2 = _build_env(tmp_path / "upgrade_env", monkeypatch)
    repo2 = env2["repo"]
    provider2 = LocalContentProvider(repo2, env2["data_root"], now=lambda: NOW)
    monkeypatch.setattr(
        "youtube_intel.local_content.extract_embedded_subtitles",
        lambda *_a, **_kw: None,
    )
    prior = provider2.import_stream("legacy-failed.mp4", io.BytesIO(raw), len(raw))
    assert prior.status == "TRANSCRIPTION_UNAVAILABLE"

    monkeypatch.undo()
    # Re-apply only no-subtitle block restore; simply import without monkeypatch
    from youtube_intel.local_content import (
        extract_embedded_subtitles as _orig_extract,
    )

    monkeypatch.setattr(
        "youtube_intel.local_content.extract_embedded_subtitles", _orig_extract
    )
    upgraded = provider2.import_stream("legacy-failed.mp4", io.BytesIO(raw), len(raw))
    assert upgraded.duplicate is True
    assert upgraded.status == "READY"
    upgraded_tx = repo2.get_verified_timed_transcript(video_id=prior.content_id)
    assert upgraded_tx is not None
    assert len(upgraded_tx.cues) == 2


def test_r2_p2_09_no_subtitle_visual_markdown_uses_honest_heading_and_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from youtube_intel.offline_transcription import media_tool

    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg required for no-subtitle visual export test")

    mp4_path = tmp_path / "nosub-chart.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=s=320x240:d=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(mp4_path),
        ],
        check=True,
    )
    env = _build_env(tmp_path, monkeypatch)
    hub = env["hub"]
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)
    raw = mp4_path.read_bytes()
    imp = provider.import_stream("nosub-chart.mp4", io.BytesIO(raw), len(raw))

    def _vis_stub(*, image_paths: list[Path], **_kw: object):
        return (
            {
                "visual_summary_zh": "仅基于关键画面识别，未包含字幕上下文。",
                "visual_takeaways_zh": ["包含图表画面"],
                "frames": [
                    {
                        "frame_index": 1,
                        "frame_kind": "CHART",
                        "has_visual_info": True,
                        "title_zh": "无字幕图表帧",
                        "visual_detail_zh": "显示清晰曲线图。",
                        "transcript_fusion_zh": "右侧图例显示对照组数值。",
                    }
                    for _ in image_paths
                ],
            },
            "ollama",
            "qwen3.5:9b",
        )

    monkeypatch.setattr(hub, "_complete_vision_json", _vis_stub)
    hub.analyze_video_keyframes(imp.content_id)
    _, zip_bytes, _ = hub.build_video_visual_obsidian_zip(imp.content_id)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        mds = [zf.read(n).decode("utf-8") for n in zf.namelist() if n.endswith(".md")]
        assert len(mds) == 1
        md = mds[0]
        assert "## 5. 关键画面视觉分析（无字幕）" in md
        assert "**画面补充说明**" in md
        assert "关键画面与字幕融合分析" not in md
        assert "音画结合解读" not in md

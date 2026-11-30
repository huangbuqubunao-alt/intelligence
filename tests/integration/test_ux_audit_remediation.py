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
    import urllib.request

    env = _build_env(tmp_path, monkeypatch)
    hub = env["hub"]

    real_import = builtins.__import__

    def _blocking_import(name: str, *args: object, **kwargs: object):
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise ModuleNotFoundError("No module named 'huggingface_hub'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _blocking_import)

    class _FakeResp:
        def __init__(self, body: bytes, url: str) -> None:
            self._buf = io.BytesIO(body)
            self._url = url

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def geturl(self) -> str:
            return self._url

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    requests_seen: list[str] = []

    def _fake_urlopen(req: object, timeout: float = 30.0) -> _FakeResp:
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
            return _FakeResp(b"SAFETENSORS_STUB", url)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    events: list[dict[str, object]] = []
    out_dir = hub._default_whisper_download(
        "mlx-community/whisper-small-mlx",
        "small-mlx",
        "cn_mirror",
        events.append,
    )
    assert out_dir.is_dir()
    assert (out_dir / "config.json").read_bytes() == b'{"model_type":"whisper"}'
    assert (out_dir / "weights.safetensors").read_bytes() == b"SAFETENSORS_STUB"
    assert not (out_dir.parent / "escape.txt").exists()
    assert any(u.startswith("https://hf-mirror.com/") for u in requests_seen)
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

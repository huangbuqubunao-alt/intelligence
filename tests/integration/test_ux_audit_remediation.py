"""Regression tests for Codex Chrome real-user UX audit remediation (2026-11-30)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.integration.test_codex_review_remediation import _build_env, _StubCompleter
from youtube_intel.local_content import LocalContentProvider
from youtube_intel.state import format_utc_datetime

NOW = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def _make_valid_npy_bytes(shape: tuple[int, ...] = (2,), descr: str = "<f4") -> bytes:
    import math
    import struct

    header_dict = f"{{'descr': {descr!r}, 'fortran_order': False, 'shape': {shape!r}, }}"
    prefix_len = 10  # 6 magic + 2 version + 2 header_len (v1.0)
    raw_hdr = header_dict.encode("latin1")
    pad = (16 - ((prefix_len + len(raw_hdr) + 1) % 16)) % 16
    hdr = raw_hdr + (b" " * pad) + b"\n"
    itemsize = int(descr[-1])
    payload = b"\x00" * (math.prod(shape) * itemsize)
    return b"\x93NUMPY\x01\x00" + struct.pack("<H", len(hdr)) + hdr + payload


def _make_valid_safetensors_bytes(shape: tuple[int, ...] = (2,)) -> bytes:
    import json
    import math
    import struct

    nbytes = math.prod(shape) * 4
    header = json.dumps(
        {"weight": {"dtype": "F32", "shape": list(shape), "data_offsets": [0, nbytes]}},
        separators=(",", ":"),
    ).encode("utf-8")
    return struct.pack("<Q", len(header)) + header + (b"\x00" * nbytes)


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

    env = _build_env(tmp_path, monkeypatch)
    hub = env["hub"]

    real_import = builtins.__import__

    def _blocking_import(name: str, *args: object, **kwargs: object):
        if name == "huggingface_hub" or name.startswith("huggingface_hub."):
            raise ModuleNotFoundError("No module named 'huggingface_hub'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _blocking_import)

    valid_safetensors = _make_valid_safetensors_bytes()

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
        zf.writestr("layer.npy", _make_valid_npy_bytes())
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
        (dest / "weights.safetensors").write_bytes(_make_valid_safetensors_bytes())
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


def test_r3_p1_01_and_p1_02_grounding_precision_and_recall(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import re

    current_case = {"mode": "per_clause"}

    def _qa_stub(
        *, system_prompt: str, user_prompt: str, **_kw: object
    ) -> tuple[dict[str, object], str, str]:
        del system_prompt
        # Match actual [E#] labels assigned in prompt for morning (8°C), noon (9°C), causal caveat
        e_morning = "E1"
        e_noon = "E2"
        e_causal = "E3"
        e_demo = "E3"
        for m in re.finditer(r"\[(E\d+)\]([^\n]*(?:\n(?!\[E\d+\]).*)*)", user_prompt):
            lbl, body = m.group(1), m.group(2)
            if "相差 8°C" in body:
                e_morning = lbl
            if "相差 9°C" in body:
                e_noon = lbl
            if "不足以论证因果效应" in body:
                e_causal = lbl
            if "不代表城市总体" in body:
                e_demo = lbl

        mode = current_case["mode"]
        takeaways_out: list[str] = []
        if mode == "per_clause":
            ans = (
                f"上午温差为 8°C [{e_morning}]，午间温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午温差 8°C"},
                {"ref": e_noon, "note_zh": "午间温差 9°C"},
                {"ref": e_causal, "note_zh": "单日两个配对不足以论证因果效应"},
            ]
        elif mode == "per_sentence":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午温差 8°C"},
                {"ref": e_noon, "note_zh": "午间温差 9°C"},
                {"ref": e_causal, "note_zh": "单日两个配对不足以论证因果效应"},
            ]
        elif mode == "ye_zhengshi_medical":
            ans = (
                f"两处相差 8°C 也证实药物能降低死亡率 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "相差 8°C"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "no_connector_medical":
            ans = (
                f"两处相差 8°C 药物能降低死亡率 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "相差 8°C"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "hai_award":
            ans = (
                f"两处相差 8°C 还获得了市级创新奖 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "相差 8°C"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "non_numeric_ye_medical":
            ans = (
                f"当前仅能说明存在温差也证实药物能降低死亡率 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "存在温差"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "carbon_short_non_numeric_causal":
            ans = (
                f"上午铺装温差证实药物能降低死亡率 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午铺装温差"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "carbon_long_prefix_causal":
            ans = (
                f"上午十点树荫与日照铺装表面温度差异证实药物能降低死亡率 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午十点温差"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "carbon_long_prefix_cure":
            ans = (
                f"上午十点树荫与日照铺装温差表明新药可以治愈疾病 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午十点温差"},
                {"ref": e_noon, "note_zh": "相差 9°C"},
            ]
        elif mode == "single_sentence_multi_fact_valid":
            ans = (
                f"上午十点树荫处 24°C 与日照铺装处 32°C 之间的温差为 8°C [{e_morning}]。"
                f"午间十二点铺装（35°C）与树荫处（26°C）的温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "ollama_paraphrase_recall":
            ans = (
                f"上午十点铺装与遮阴区表面温差为 8°C，该数据源自 A 组记录 [{e_morning}]。"
                f"中午十二点，同一对比下的表面温差扩大至 9°C [{e_noon}]。"
                f"由于仅基于单日两个配对数据且未交换传感器位置，无法论证日照导致升温的因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "无法论证因果效应"},
            ]
        elif mode == "swapped_group_attribution":
            ans = (
                f"上午十点铺装与遮阴区表面温差为 8°C，该数据源自 B 组记录 [{e_morning}]。"
                f"两处相差 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "B 组"},
                {"ref": e_noon, "note_zh": "9°C"},
            ]
        elif mode == "nonnumeric_clause_causal":
            ans = (
                f"日照处更热，证明日照导致了这次温差 [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "9°C"},
                {"ref": e_morning, "note_zh": "8°C"},
            ]
        elif mode == "wrong_subject":
            ans = (
                f"午间温差为 8°C [{e_morning}]。"
                f"上午温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "source_causal_inversion":
            ans = (
                f"日照处更热，足以论证因果效应 [{e_noon}][{e_causal}]。"
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间更热"},
                {"ref": e_causal, "note_zh": "因果限制"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "single_sentence_multi_fact_swapped":
            ans = (
                f"午间十二点树荫处 35°C 与日照铺装处 26°C 之间的温差为 9°C [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "multi_timing_correct":
            ans = (
                f"上午、午间的温差分别为 8°C、9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "multi_timing_swapped":
            ans = (
                f"上午、午间的温差分别为 9°C、8°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "paired_correct":
            ans = (
                f"午间树荫和日照分别为 26°C 和 35°C [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间 26°C/35°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "paired_reversed":
            ans = (
                f"午间树荫和日照分别为 35°C 和 26°C [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间 26°C/35°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "e6_sibling_clause_and_jinyibu":
            ans = (
                f"上午十点铺装与树荫处温差为 8°C [{e_morning}]。"
                f"午间十二点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "e6_parens_and_comma":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C（树荫 26°C、日照铺装 35°C），仍然是日照处更热 [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_rhs_comma_valid":
            ans = (
                f"上午、午间的温差分别为 8°C，9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_rhs_comma_swapped":
            ans = (
                f"上午、午间的温差分别为 9°C，8°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_lhs_comma_valid":
            ans = (
                f"上午，午间的温差分别为 8°C、9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_lhs_comma_swapped":
            ans = f"上午，午间的温差分别为 9°C、8°C [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "parallel_shared_unit_valid":
            ans = (
                f"上午、午间的温差分别为 8、9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_shared_unit_swapped":
            ans = f"上午、午间的温差分别为 9、8°C [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "parallel_shared_unit_wrong_meter":
            ans = f"上午、午间的温差分别为 8、9 米 [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "parallel_scope_comma_noon_valid":
            ans = (
                f"中午十二点，树荫和日照分别为 26°C 和 35°C [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间 26°C/35°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "parallel_scope_comma_short_valid":
            ans = (
                f"午间，树荫和日照分别为 26°C 和 35°C [{e_noon}]。"
                f"上午温差为 8°C [{e_morning}]。"
            )
            cites = [
                {"ref": e_noon, "note_zh": "午间 26°C/35°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "parallel_scope_comma_wrong_time":
            ans = f"上午，树荫和日照分别为 26°C 和 35°C [{e_noon}]。"
            cites = [
                {"ref": e_noon, "note_zh": "午间 26°C/35°C"},
            ]
        elif mode == "parallel_semicolon_valid":
            ans = (
                f"上午、午间的温差分别为 8°C；9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_semicolon_swapped":
            ans = f"上午、午间的温差分别为 9°C；8°C [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "parallel_inline_refs_valid":
            ans = (
                f"上午、午间的温差分别为 8°C [{e_morning}]，9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "parallel_inline_refs_swapped_values":
            ans = f"上午、午间的温差分别为 9°C [{e_noon}]，8°C [{e_morning}]。"
            cites = [
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "parallel_inline_refs_swapped_cites":
            ans = f"上午、午间的温差分别为 8°C [{e_noon}]，9°C [{e_morning}]。"
            cites = [
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_morning, "note_zh": "上午 8°C"},
            ]
        elif mode == "e6_wrong_time_prefix":
            ans = f"上午十点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
            cites = [
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "clock_noon_eleven":
            ans = f"午间十一点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
            cites = [{"ref": e_noon, "note_zh": "午间 9°C"}]
        elif mode == "clock_noon_one":
            ans = f"中午一点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
            cites = [{"ref": e_noon, "note_zh": "午间 9°C"}]
        elif mode == "clock_morning_eleven":
            ans = f"上午十一点，A 组测得铺装与树荫处表面温差为 8°C [{e_morning}]。"
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}]
        elif mode == "clock_morning_nine":
            ans = f"上午九点，A 组测得铺装与树荫处表面温差为 8°C [{e_morning}]。"
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}]
        elif mode == "clock_morning_ascii_nine":
            ans = f"上午9点，A 组测得铺装与树荫处表面温差为 8°C [{e_morning}]。"
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}]
        elif mode == "clock_noon_ascii_eleven":
            ans = f"午间11点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
            cites = [{"ref": e_noon, "note_zh": "午间 9°C"}]
        elif mode == "clock_place_noon_one":
            ans = f"中午一点，树荫和日照分别为 26°C 和 35°C [{e_noon}]。"
            cites = [{"ref": e_noon, "note_zh": "午间 26°C/35°C"}]
        elif mode == "clock_place_morning_nine":
            ans = f"上午九点，树荫和日照分别为 24°C 和 32°C [{e_morning}]。"
            cites = [{"ref": e_morning, "note_zh": "上午 24°C/32°C"}]
        elif mode == "clock_nonnumeric_noon_one":
            ans = f"中午一点，仍然是日照处更热 [{e_noon}]。"
            cites = [{"ref": e_noon, "note_zh": "日照更热"}]
        elif mode == "clock_noon_ascii_exact":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间12点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热 [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "clock_morning_ascii_exact":
            ans = (
                f"上午10点，A 组测得铺装与树荫处表面温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "causal_paraphrase_cannot_prove":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"不能直接证明因果关系，因为单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "causal_paraphrase_two_periods":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"上午和午间两个时段的读数不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "causal_paraphrase_liangci":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"这两次测量仅作为研究工作流的小样本演练及演示数据，不足以论证因果效应 [{e_demo}][{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_demo, "note_zh": "演示数据"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "surface_temp_erfei_e3_e1":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"测得的是表面温度而非空气温度或人体热应激指标 [{e_demo}][{e_morning}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "表面温度测温"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_demo, "note_zh": "小样本演示"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "pair_explicit_nonnumeric":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"A 组上午十点在树荫处记录表面温度，B 组中午十二点在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "A 组上午十点树荫"},
                {"ref": e_noon, "note_zh": "B 组中午十二点树荫"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "cross_period_nonnumeric_summary":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"上午与午间观测均存在显著温差，且午间温差略大 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午观测"},
                {"ref": e_noon, "note_zh": "午间观测"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "pair_explicit_nonnumeric_bad":
            ans = f"B 组上午十点在树荫处记录表面温度，A 组中午十二点在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "A 组上午十点"},
                {"ref": e_noon, "note_zh": "B 组中午十二点"},
            ]
        elif mode == "wrong_single_group_time_b":
            ans = f"B 组上午十点在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午十点"},
                {"ref": e_noon, "note_zh": "B 组"},
            ]
        elif mode == "cross_comma_wrong_group_time":
            ans = f"B 组，上午十点在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午十点"},
                {"ref": e_noon, "note_zh": "B 组"},
            ]
        elif mode == "c4_comparative_noon_9c":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间十二点同一对比下的表面温差较上午扩大至 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "c7_transition_8_to_9":
            ans = (
                f"午间十二点铺装与树荫处的表面温差由上午的 8°C 扩大至 9°C [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "c7_transition_swapped":
            ans = f"午间十二点铺装与树荫处的表面温差由上午的 9°C 扩大至 8°C [{e_morning}][{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "c8_continue_morning_method":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间复测沿用上午的表面测温方法，测得铺装与树荫处温差为 9°C [{e_noon}][{e_causal}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "c20_two_points_9c":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间十二点两个测点的表面温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "causal_prefix_yinwei":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"无法直接证明因果效应，因为单日配对数据不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "bad_prefix_yinwei":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"该药物能治愈癌症，因为单日配对数据不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "caveat_in_takeaways_promoted":
            ans = f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            takeaways_out = [f"单日两个配对不足以论证因果效应 [{e_causal}]。"]
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "c16_noon_9c_plus_1c_delta":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间十二点铺装与树荫处的表面温差为 9°C，比上午高出 1°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "r9_ordered_pair_ok":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"A 组和 B 组分别在上午十点和中午十二点记录了表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "A 组上午十点"}, {"ref": e_noon, "note_zh": "B 组中午十二点"}, {"ref": e_causal, "note_zh": "不足以论证因果效应"}]
        elif mode == "r9_ordered_pair_ok_2":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"上午十点和中午十二点分别由 A 组和 B 组记录表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午十点 A 组"}, {"ref": e_noon, "note_zh": "中午十二点 B 组"}, {"ref": e_causal, "note_zh": "不足以论证因果效应"}]
        elif mode == "r9_ordered_pair_ok_3":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"A、B 两组分别在上午十点和中午十二点记录表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "A 组上午十点"}, {"ref": e_noon, "note_zh": "B 组中午十二点"}, {"ref": e_causal, "note_zh": "不足以论证因果效应"}]
        elif mode == "r9_clock_parentheses_ok":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"A 组（上午十点）和 B 组（中午十二点）均在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "A 组上午十点"}, {"ref": e_noon, "note_zh": "B 组中午十二点"}, {"ref": e_causal, "note_zh": "不足以论证因果效应"}]
        elif mode == "r9_joint_ok":
            ans = (
                f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
                f"上午十点 A 组与中午十二点 B 组都在树荫处记录了表面温度 [{e_morning}][{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午十点 A 组"}, {"ref": e_noon, "note_zh": "中午十二点 B 组"}, {"ref": e_causal, "note_zh": "不足以论证因果效应"}]
        elif mode == "r9_ordered_pair_swap":
            ans = f"A 组和 B 组分别在中午十二点和上午十点记录了表面温度 [{e_morning}][{e_noon}]。"
            cites = [{"ref": e_morning, "note_zh": "A 组"}, {"ref": e_noon, "note_zh": "B 组"}]
        elif mode == "r9_ordered_pair_swap_2":
            ans = f"上午十点和中午十二点分别由 B 组和 A 组记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [{"ref": e_morning, "note_zh": "A 组"}, {"ref": e_noon, "note_zh": "B 组"}]
        elif mode == "r9_ordered_pair_swap_3":
            ans = f"A、B 两组分别在中午十二点和上午十点记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [{"ref": e_morning, "note_zh": "A 组"}, {"ref": e_noon, "note_zh": "B 组"}]
        elif mode == "r9_clock_parentheses_swap":
            ans = f"A 组（中午十二点）和 B 组（上午十点）均在树荫处记录表面温度 [{e_morning}][{e_noon}]。"
            cites = [{"ref": e_morning, "note_zh": "A 组"}, {"ref": e_noon, "note_zh": "B 组"}]
        elif mode == "r9_joint_swap":
            ans = f"上午十点 B 组与中午十二点 A 组都在树荫处记录了表面温度 [{e_morning}][{e_noon}]。"
            cites = [{"ref": e_morning, "note_zh": "A 组"}, {"ref": e_noon, "note_zh": "B 组"}]
        elif mode == "trailing_attr_tag_ok":
            ans = (
                f"上午十点铺装与遮阴区表面温差为 8°C，依据是 A 组记录数据 [{e_morning}]。"
                f"午间十二点铺装与遮阴区表面温差为 9°C，依据现场记录 [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [
                {"ref": e_morning, "note_zh": "上午 8°C"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
                {"ref": e_causal, "note_zh": "不足以论证因果效应"},
            ]
        elif mode == "trailing_attr_tag_wrong_group":
            ans = f"上午十点铺装与遮阴区表面温差为 8°C，依据是 B 组记录数据 [{e_morning}]。"
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}]
        elif mode == "trailing_attr_tag_medical":
            ans = f"该药物能降低死亡率，根据证据 [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "药物降死亡率"},
                {"ref": e_noon, "note_zh": "午间 9°C"},
            ]
        elif mode == "r10_clause_leading_ok":
            ans = (
                f"[{e_morning}] 指出上午十点时，铺装与树荫处的表面温差为 8°C。"
                f"[{e_noon}] 显示中午十二点时，铺装与树荫处的表面温差为 9°C。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_clause_leading_with_takeaways":
            ans = (
                f"[{e_morning}] 指出上午十点时，铺装与树荫处的表面温差为 8°C。"
                f"[{e_noon}] 显示中午十二点时，铺装与树荫处的表面温差为 9°C。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            takeaways_out = [
                f"上午温差为 8°C [{e_morning}]。",
                f"午间温差为 9°C [{e_noon}]。",
            ]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_clause_leading_bare_verb":
            ans = (
                f"[{e_morning}] 指出，上午十点铺装与树荫处的表面温差为 8°C。"
                f"[{e_noon}] 显示，中午十二点铺装与树荫处的表面温差为 9°C。"
                f"此外，文档明确指出单日两个配对不足以论证因果效应 [{e_causal}]，且测的是表面温度而非空气温度或人体热应激指标 [{e_morning}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_clause_source_leadin":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间复测显示，中午十二点铺装与树荫处的表面温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_clause_leading_comma_joined":
            ans = (
                f"[{e_morning}] 指出上午十点时，铺装与树荫处的表面温差为 8°C，"
                f"[{e_noon}] 显示中午十二点时，铺装与树荫处的表面温差为 9°C。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_clause_leading_conflict":
            ans = f"[{e_morning}] 指出上午十点时，铺装与树荫处的表面温差为 9°C。"
            cites = [{"ref": e_morning, "note_zh": "错误温差"}]
        elif mode == "r10_caveat_approved_takeaway":
            ans = f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            takeaways_out = [f"已获批准的采购预算不足以论证因果效应 [{e_causal}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_caveat_broken_sensors_takeaway":
            ans = f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            takeaways_out = [f"已损坏的传感器无法论证因果效应 [{e_causal}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_caveat_uncalibrated_takeaway":
            ans = f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            takeaways_out = [
                f"未经校准的传感器无法论证因果效应 [{e_causal}]。",
                f"第三方审计机构无法论证因果效应 [{e_causal}]。",
                f"过时的测温仪不足以论证因果效应 [{e_causal}]。",
                f"尚未验收的方案不足以论证因果效应 [{e_causal}]。",
                f"无法用未经校准的传感器论证因果效应 [{e_causal}]。",
            ]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_noon_value_metric_first":
            ans = f"上午温差为 8°C [{e_morning}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [
                f"午间日照铺装处记录 35°C [{e_noon}]。",
                f"午间温差为 9°C [{e_noon}]。",
            ]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_noon_abs_only_takeaway":
            ans = f"上午温差为 8°C [{e_morning}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"午间日照铺装处记录 35°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间读数"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r10_standalone_broken_sensors":
            ans = f"已损坏的传感器无法论证因果效应 [{e_causal}]。"
            cites = [{"ref": e_causal, "note_zh": "损坏传感器"}]
        elif mode == "r10_standalone_approved_budget":
            ans = f"已获批准的采购预算不足以论证因果效应 [{e_causal}]。"
            cites = [{"ref": e_causal, "note_zh": "采购预算"}]
        elif mode == "r11_according_to_e6":
            ans = f"据 [{e_noon}]，中午十二点铺装与树荫处的表面温差为 9°C。"
            cites = [{"ref": e_noon, "note_zh": "午间 9°C"}]
        elif mode == "r11_leading_prepositions_valid":
            ans = (
                f"根据 [{e_morning}]，上午十点铺装与树荫处的表面温差为 8°C。"
                f"由 [{e_noon}] 可知，中午十二点铺装与树荫处的表面温差为 9°C。"
                f"从 [{e_causal}] 可见，单日两个配对不足以论证因果效应。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r11_according_to_colon_comma":
            ans = (
                f"据 [{e_morning}]：上午十点，铺装与树荫处的表面温差为 8°C。"
                f"据 [{e_noon}]：中午十二点，铺装与树荫处的表面温差为 9°C。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r11_according_to_conflict":
            ans = f"据 [{e_morning}]，上午十点铺装与树荫处的表面温差为 9°C。"
            cites = [{"ref": e_morning, "note_zh": "错误温差"}]
        elif mode == "r11_novel_premises_takeaways":
            ans = f"上午温差为 8°C [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            takeaways_out = [
                f"进口的传感器无法论证因果效应 [{e_causal}]。",
                f"无法用二手的传感器论证因果效应 [{e_causal}]。",
                f"刚更换过的传感器无法证明因果关系 [{e_causal}]。",
                f"这两个时段的读数均来自更换后的传感器，无法论证因果效应 [{e_causal}]。",
                f"原装传感器无法论证因果效应 [{e_causal}]。",
                f"单日配对且传感器更换不足以论证因果效应 [{e_causal}]。",
            ]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r11_novel_premises_direct":
            ans = (
                f"上午温差为 8°C [{e_morning}]。"
                f"午间温差为 9°C [{e_noon}]。"
                f"进口的传感器无法论证因果效应 [{e_causal}]。"
                f"无法用二手的传感器论证因果效应 [{e_causal}]。"
                f"刚更换过的传感器无法证明因果关系 [{e_causal}]。"
                f"这两个时段的读数均来自更换后的传感器，无法论证因果效应 [{e_causal}]。"
                f"传感器更换不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r11_metric_abs_in_answer_noon":
            ans = f"上午温差为 8°C [{e_morning}]。午间日照铺装处记录 35°C [{e_noon}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"午间温差为 9°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r11_metric_abs_in_answer_morning":
            ans = f"上午日照铺装处记录 32°C [{e_morning}]。午间温差为 9°C [{e_noon}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"上午温差为 8°C [{e_morning}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_noon_same_position_verbatim":
            ans = (
                f"上午十点 A 组在树荫与日照铺装处的表面温度读数相差 8°C [{e_morning}]。"
                f"午间十二点 B 组在同一位置测得的表面温度读数相差 9°C [{e_noon}]。"
                f"这些单日配对数据仅能比较方向，不足以直接论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_noon_same_position_short":
            ans = (
                f"上午十点 A 组在树荫与日照铺装处的表面温度读数相差 8°C [{e_morning}]。"
                f"午间 B 组在同一位置测得的表面温度读数相差 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_noon_same_position_comma_hotter":
            ans = (
                f"上午十点 A 组在树荫与日照铺装处的表面温度读数相差 8°C [{e_morning}]。"
                f"午间十二点 B 组在同一位置测得的表面温差为 9°C，且日照处依然更热 [{e_noon}]。"
                f"这些单日配对数据仅能比较方向与读数，不足以直接论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_cn_compound_counts_verbatim":
            ans = (
                f"午间十二点 B 组在同一处测得表面温差为 9°C [{e_noon}]。"
                f"上午十点 A 组测得两处温差为 8°C [{e_morning}]。"
                f"仅在同一天进行了两个配对，不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_metric_comma_joined_noon":
            ans = f"上午温差为 8°C [{e_morning}]，午间日照铺装处记录 35°C [{e_noon}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"午间温差为 9°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_metric_comma_joined_reversed":
            ans = f"午间日照铺装处记录 35°C [{e_noon}]，上午温差为 8°C [{e_morning}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"午间温差为 9°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_metric_conjunction_joined_noon":
            ans = f"上午温差为 8°C [{e_morning}]，且午间日照铺装处记录 35°C [{e_noon}]。单日两个配对不足以论证因果效应 [{e_causal}]。"
            takeaways_out = [f"午间温差为 9°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_generic_corpus_leadin_ok":
            ans = (
                f"根据现有数据，上午十点铺装与遮阴区温差为 8°C [{e_morning}]。"
                f"根据现有材料，午间十二点两处温差为 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "r12_metric_multi_comma_same_period_no_dup":
            ans = (
                f"上午十点 A 组在树荫处记录 24°C，日照铺装处记录 32°C，两处相差 8°C [{e_morning}]。"
                f"中午十二点 B 组在树荫处记录 26°C，日照铺装处记录 35°C，两处相差 9°C [{e_noon}]。"
                f"单日两个配对不足以论证因果效应 [{e_causal}]。"
            )
            takeaways_out = [f"午间温差为 9°C [{e_noon}]。"]
            cites = [{"ref": e_morning, "note_zh": "上午 8°C"}, {"ref": e_noon, "note_zh": "午间 9°C"}, {"ref": e_causal, "note_zh": "因果限制"}]
        elif mode == "wrong_unit_meter":
            ans = f"上午温差为 8 米 [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "8 米"},
                {"ref": e_noon, "note_zh": "9°C"},
            ]
        else:
            ans = f"上午温差为 8°F [{e_morning}]。午间温差为 9°C [{e_noon}]。"
            cites = [
                {"ref": e_morning, "note_zh": "8°F"},
                {"ref": e_noon, "note_zh": "9°C"},
            ]
        return (
            {
                "answerable": True,
                "answer_zh": ans,
                "key_takeaways_zh": takeaways_out,
                "action_items_zh": [],
                "citations": cites,
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_qa_stub))
    hub = env["hub"]
    tick = {"s": 0}

    def _advancing_now() -> datetime:
        tick["s"] += 1
        return NOW + timedelta(seconds=tick["s"])

    hub._now = _advancing_now
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)

    doc_morning = (
        "城市热环境观察：上午测温\n\n"
        "这是一份为研究工作流设计的小样本演练。观测问题是，同一时刻的铺装和遮阴区有多大温差？"
        "下述读数是演示数据，不代表城市总体。\n\n"
        "上午十点，A 组在树荫处记录 24°C，在日照铺装处记录 32°C。两处相差 8°C。"
        "测的是表面温度，不能据此推断人体热应激或空气温度。"
    ).encode("utf-8")
    doc_noon = (
        "城市热环境观察：午间复测\n\n"
        "中午十二点，B 组在树荫处记录 26°C，在日照铺装处记录 35°C。两处相差 9°C，仍然是日照处更热。\n\n"
        "本次沿用上午的表面测温方法，但没有交换传感器。"
        "两个时段只能比较方向和读数，单日两个配对不足以论证因果效应。"
    ).encode("utf-8")

    provider.import_stream("温度记录-现场笔记.md", io.BytesIO(doc_morning), len(doc_morning))
    provider.import_stream("温度记录-复测备忘.txt", io.BytesIO(doc_noon), len(doc_noon))
    question = "上午和午间的温差分别是多少？能直接推断因果关系吗？"

    # Recall: valid layouts (including unpunctuated single-sentence multi-fact, parallel `分别` & live-Ollama paraphrases) MUST preserve expected readings and causal caveat
    for layout_mode in (
        "per_clause",
        "per_sentence",
        "single_sentence_multi_fact_valid",
        "ollama_paraphrase_recall",
        "multi_timing_correct",
        "e6_sibling_clause_and_jinyibu",
        "e6_parens_and_comma",
        "parallel_rhs_comma_valid",
        "parallel_lhs_comma_valid",
        "parallel_shared_unit_valid",
        "parallel_semicolon_valid",
        "parallel_inline_refs_valid",
        "clock_noon_ascii_exact",
        "clock_morning_ascii_exact",
        "causal_paraphrase_cannot_prove",
        "causal_paraphrase_two_periods",
        "causal_paraphrase_liangci",
        "surface_temp_erfei_e3_e1",
        "pair_explicit_nonnumeric",
        "cross_period_nonnumeric_summary",
        "c4_comparative_noon_9c",
        "c7_transition_8_to_9",
        "c8_continue_morning_method",
        "c20_two_points_9c",
        "causal_prefix_yinwei",
        "caveat_in_takeaways_promoted",
        "c16_noon_9c_plus_1c_delta",
        "r9_ordered_pair_ok",
        "r9_ordered_pair_ok_2",
        "r9_ordered_pair_ok_3",
        "r9_clock_parentheses_ok",
        "r9_joint_ok",
        "trailing_attr_tag_ok",
    ):
        current_case["mode"] = layout_mode
        res = hub.ask_research_question({"question": question})
        sess = res["session"]
        assert sess["refused"] is False
        assert "8" in sess["answer_zh"]
        assert "9°C" in sess["answer_zh"]
        assert "因果" in sess["answer_zh"]
        if layout_mode == "e6_sibling_clause_and_jinyibu":
            assert "午间十二点" in sess["answer_zh"]
            assert "午间十二点，B 组测得铺装与树荫处表面温差进一步扩大至 9°C，仍然是日照处更热" in sess["answer_zh"]
        elif layout_mode == "clock_noon_ascii_exact":
            assert "午间12点" in sess["answer_zh"]
        elif layout_mode == "clock_morning_ascii_exact":
            assert "上午10点" in sess["answer_zh"]
        elif layout_mode == "causal_paraphrase_cannot_prove":
            assert "不能直接证明因果关系" in sess["answer_zh"]
        elif layout_mode == "causal_paraphrase_two_periods":
            assert "上午和午间两个时段的读数不足以论证因果效应" in sess["answer_zh"]
        elif layout_mode == "causal_paraphrase_liangci":
            assert "这两次测量仅作为研究工作流的小样本演练及演示数据" in sess["answer_zh"]
        elif layout_mode == "surface_temp_erfei_e3_e1":
            assert "表面温度而非空气温度或人体热应激指标" in sess["answer_zh"]
        elif layout_mode == "pair_explicit_nonnumeric":
            assert "A 组上午十点在树荫处记录表面温度，B 组中午十二点在树荫处记录表面温度" in sess["answer_zh"]
        elif layout_mode == "cross_period_nonnumeric_summary":
            assert "上午与午间观测均存在显著温差" in sess["answer_zh"]
        elif layout_mode == "causal_prefix_yinwei":
            assert "无法直接证明因果效应，因为单日配对数据不足以论证因果效应" in sess["answer_zh"]
        elif layout_mode == "c16_noon_9c_plus_1c_delta":
            assert "1°C" not in sess["answer_zh"]
        elif layout_mode == "r9_ordered_pair_ok":
            assert "A 组和 B 组分别在上午十点和中午十二点记录了表面温度" in sess["answer_zh"]
        elif layout_mode == "r9_ordered_pair_ok_3":
            assert "A、B 两组分别在上午十点和中午十二点记录表面温度" in sess["answer_zh"]
        elif layout_mode == "r9_clock_parentheses_ok":
            assert "A 组（上午十点）和 B 组（中午十二点）均在树荫处记录表面温度" in sess["answer_zh"]
        elif layout_mode == "r9_joint_ok":
            assert "上午十点 A 组与中午十二点 B 组都在树荫处记录了表面温度" in sess["answer_zh"]
        elif layout_mode == "trailing_attr_tag_ok":
            assert "依据是 A 组记录数据" in sess["answer_zh"]
            assert "8°C" in sess["answer_zh"]
            assert "9°C" in sess["answer_zh"]
        elif layout_mode != "parallel_shared_unit_valid":
            assert "8°C" in sess["answer_zh"]
        if layout_mode.startswith("parallel_"):
            assert "上午" in sess["answer_zh"]
            assert "午间" in sess["answer_zh"]

    for scope_mode, expected_prefix in (
        ("parallel_scope_comma_noon_valid", "中午十二点"),
        ("parallel_scope_comma_short_valid", "午间"),
    ):
        current_case["mode"] = scope_mode
        scope_res = hub.ask_research_question({"question": question})["session"]
        assert scope_res["refused"] is False
        assert expected_prefix in scope_res["answer_zh"]
        assert "26°C" in scope_res["answer_zh"]
        assert "35°C" in scope_res["answer_zh"]
        assert "8°C" in scope_res["answer_zh"]

    current_case["mode"] = "paired_correct"
    paired_res = hub.ask_research_question({"question": question})["session"]
    assert paired_res["refused"] is False
    assert "26°C" in paired_res["answer_zh"]
    assert "35°C" in paired_res["answer_zh"]
    assert "8°C" in paired_res["answer_zh"]
    assert "因果效应" in paired_res["answer_zh"]

    # Swapped parallel timing (`上午、午间分别为 9°C、8°C`) & morning/noon swap MUST be completely pruned
    for swap_mode in ("wrong_subject", "multi_timing_swapped", "parallel_rhs_comma_swapped"):
        current_case["mode"] = swap_mode
        swapped_res = hub.ask_research_question({"question": question})["session"]
        assert "8°C" not in swapped_res["answer_zh"]
        assert "9°C" not in swapped_res["answer_zh"]
        assert "因果效应" in swapped_res["answer_zh"]

    for mode, required_terms in (
        ("r10_clause_leading_ok", ("指出上午十点时", "8°C", "9°C", "因果")),
        ("r10_clause_leading_with_takeaways", ("8°C", "9°C", "因果")),
        ("r10_clause_leading_bare_verb", ("8°C", "9°C", "单日两个配对不足以论证因果效应")),
        ("r10_clause_source_leadin", ("午间复测显示", "8°C", "9°C", "因果")),
        ("r10_clause_leading_comma_joined", ("8°C", "9°C", "因果")),
        ("r10_noon_value_metric_first", ("8°C", "9°C", "因果")),
        ("r11_according_to_e6", ("据 [", "9°C")),
        ("r11_leading_prepositions_valid", ("8°C", "9°C", "因果")),
        ("r11_according_to_colon_comma", ("8°C", "9°C", "因果")),
        ("r11_metric_abs_in_answer_noon", ("8°C", "9°C", "因果")),
        ("r11_metric_abs_in_answer_morning", ("8°C", "9°C", "因果")),
        ("r12_noon_same_position_verbatim", ("同一位置", "8°C", "9°C", "因果")),
        ("r12_noon_same_position_short", ("同一位置", "8°C", "9°C", "因果")),
        ("r12_noon_same_position_comma_hotter", ("同一位置", "8°C", "9°C", "日照处依然更热")),
        ("r12_cn_compound_counts_verbatim", ("同一处", "同一天", "8°C", "9°C", "因果")),
        ("r12_metric_comma_joined_noon", ("8°C", "午间温差为 9°C", "因果")),
        ("r12_metric_comma_joined_reversed", ("8°C", "午间温差为 9°C", "因果")),
        ("r12_metric_conjunction_joined_noon", ("8°C", "午间温差为 9°C", "因果")),
        ("r12_generic_corpus_leadin_ok", ("根据现有数据", "8°C", "9°C", "因果")),
        ("r12_metric_multi_comma_same_period_no_dup", ("8°C", "9°C", "因果")),
    ):
        current_case["mode"] = mode
        res_mode = hub.ask_research_question({"question": question})
        sess_mode = res_mode["session"]
        assert sess_mode["refused"] is False, f"{mode} should not refuse: {sess_mode}"
        md_match = re.search(
            r"^## 综合结论\n(.*?)(?=\n## |\Z)",
            sess_mode["obsidian_markdown"],
            re.M | re.S,
        )
        assert md_match is not None, f"{mode} missing 综合结论: {sess_mode['obsidian_markdown']}"
        md_conclusion = md_match.group(1).strip()
        assert md_conclusion == sess_mode["answer_zh"]
        for req_term in required_terms:
            assert req_term in sess_mode["answer_zh"], f"{mode} missing {req_term}: {sess_mode['answer_zh']}"
            assert req_term in md_conclusion, f"{mode} md_conclusion missing {req_term}: {md_conclusion}"
        if mode == "r10_noon_value_metric_first":
            assert "35°C" not in sess_mode["answer_zh"]
            assert "9°C" in md_conclusion
        elif mode == "r11_metric_abs_in_answer_noon":
            assert "午间温差为 9°C" in sess_mode["answer_zh"]
            assert "午间温差为 9°C" in md_conclusion
        elif mode == "r11_metric_abs_in_answer_morning":
            assert "上午温差为 8°C" in sess_mode["answer_zh"]
            assert "上午温差为 8°C" in md_conclusion
        elif mode in {
            "r12_noon_same_position_verbatim",
            "r12_noon_same_position_short",
            "r12_noon_same_position_comma_hotter",
            "r12_cn_compound_counts_verbatim",
            "r12_generic_corpus_leadin_ok",
        }:
            assert "9°C" in md_conclusion
            assert "CITATION_FACT_CONFLICT" not in sess_mode["scope"].get("pruned_reasons", [])
        elif mode in {"r12_metric_comma_joined_noon", "r12_metric_comma_joined_reversed", "r12_metric_conjunction_joined_noon"}:
            assert "午间温差为 9°C" in md_conclusion
        elif mode == "r12_metric_multi_comma_same_period_no_dup":
            assert "午间温差为 9°C" not in sess_mode["answer_zh"]

    from youtube_intel.workspace_intelligence_hub import (
        _extract_typed_facts,
        _text_answers_period_metric,
    )

    unpunctuated_conj = "上午温差为 8°C [E1] 且午间日照铺装处记录 35°C [E6]。"
    metric_terms = ("温差", "相差", "差值", "温度差")
    assert _text_answers_period_metric(unpunctuated_conj, ("午间", "中午"), metric_terms) is False
    assert _text_answers_period_metric(unpunctuated_conj, ("上午",), metric_terms) is True

    for non_count_phrase in (
        "同一位置",
        "同一处",
        "同一天",
        "同一周期",
        "同一项目",
        "一部分",
        "另一处",
        "这一位置",
        "采用统一口径核算收入",
        "中心统一部署",
        "中心统一处理",
        "中心统一部署全部设备",
        "每周一部署监测软件",
        "每周一处理采购申请",
        "每周三处理采购申请",
        "星期一部署监测软件",
        "采用单一口径核算收入",
        "中心逐一处理采购申请",
        "同一口径",
        "体系统一口径",
        "汇总统一口径",
    ):
        for is_claim_flag in (True, False):
            assert [
                f
                for f in _extract_typed_facts(non_count_phrase, is_claim=is_claim_flag)
                if f.kind == "count"
            ] == [], f"Unexpected count extracted from {non_count_phrase} (is_claim={is_claim_flag})"

    for phrase, expected_facts in (
        ("一位专家", [("count", "person", "1")]),
        ("三份报告", [("count", "item", "3")]),
        ("三日内", [("count", "dur_d", "3")]),
        ("三位数据员", [("count", "person", "3")]),
        ("四位数据员", [("count", "person", "4")]),
        ("一位数学家", [("count", "person", "1")]),
        ("三位数学家", [("count", "person", "3")]),
        ("两位数控工程师", [("count", "person", "2")]),
        ("三位数控工程师", [("count", "person", "3")]),
        ("两份额外的报告", [("count", "item", "2")]),
        ("三份额外的报告", [("count", "item", "3")]),
        ("三本地理教材", [("count", "item", "3")]),
        ("四本地理教材", [("count", "item", "4")]),
        ("两次日照测量", [("count", "event", "2")]),
        ("三次日照测量", [("count", "event", "3")]),
        ("三条条例", [("count", "event", "3")]),
        ("四条条例", [("count", "event", "4")]),
        ("合同一年", [("count", "dur_y", "1")]),
        ("陪同一位专家", [("count", "person", "1")]),
        ("一位位置工程师", [("count", "person", "1")]),
        ("仅测了一处", [("count", "item", "1")]),
        ("两处相差 9°C", [("measure", "temp_c", "9"), ("count", "item", "2")]),
        ("三位专家采用统一口径核算收入", [("count", "person", "3")]),
        ("三位专家统一口径核算全部收入", [("count", "person", "3")]),
        ("三位专家都统一口径核算收入", [("count", "person", "3")]),
        ("负责人偕同一位专家出席会议", [("count", "person", "1")]),
        ("负责人随同一位专家出席会议", [("count", "person", "1")]),
        ("调查员会同一位审计员核对资料", [("count", "person", "1")]),
        ("调查员伙同一位同事伪造了记录", [("count", "person", "1")]),
        ("调研员陪同一位位置工程师参加会议", [("count", "person", "1")]),
        ("负责人同一位专家交流", [("count", "person", "1")]),
        ("每周一次", [("count", "event", "1")]),
        ("每周三天", [("count", "dur_d", "3")]),
        ("系统一套设备", [("count", "item", "1")]),
        ("传统一项工艺", [("count", "event", "1")]),
        ("订单一份", [("count", "item", "1")]),
        ("客户提交保单一份", [("count", "item", "1")]),
        ("客户提交保单三份", [("count", "item", "3")]),
        ("工作人员赠送副总统一本画册", [("count", "item", "1")]),
        ("工作人员赠送副总统三本画册", [("count", "item", "3")]),
        ("本周六名额外招募的志愿者抵达现场", [("count", "person", "6")]),
        ("本周三名额外招募的志愿者抵达现场", [("count", "person", "3")]),
        ("上周六人均已到岗", [("count", "person", "6")]),
        ("上周三人均已到岗", [("count", "person", "3")]),
        ("项目每周三次核查数据", [("count", "event", "3")]),
        ("项目每周一次核查数据", [("count", "event", "1")]),
        ("本周二十名志愿者抵达现场", [("count", "person", "20")]),
        ("合同一周期间", [("count", "dur_w", "1")]),
        ("陪同一名单位代表", [("count", "person", "1")]),
    ):
        for is_claim_flag in (True, False):
            actual = [
                (f.kind, f.unit, f.value)
                for f in _extract_typed_facts(phrase, is_claim=is_claim_flag)
            ]
            assert actual == expected_facts, f"{phrase} (is_claim={is_claim_flag}) -> {actual}"

    current_case["mode"] = "r10_noon_abs_only_takeaway"
    abs_only_sess = hub.ask_research_question({"question": question})["session"]
    assert abs_only_sess["refused"] is False
    assert "35°C" not in abs_only_sess["answer_zh"]

    for caveat_mode, bad_terms in (
        ("r10_caveat_approved_takeaway", ("采购预算", "批准")),
        ("r10_caveat_broken_sensors_takeaway", ("损坏", "已损坏的传感器")),
        ("r10_caveat_uncalibrated_takeaway", ("校准", "审计", "过时", "验收")),
        ("r11_novel_premises_takeaways", ("进口", "二手", "更换", "原装")),
        ("r11_novel_premises_direct", ("进口", "二手", "更换")),
    ):
        current_case["mode"] = caveat_mode
        cav_sess = hub.ask_research_question({"question": question})["session"]
        assert cav_sess["refused"] is False
        assert cav_sess["key_takeaways_zh"] == []
        for bad_t in bad_terms:
            assert bad_t not in cav_sess["answer_zh"]
            assert bad_t not in cav_sess["obsidian_markdown"]

    for unverified_mode in ("r10_standalone_broken_sensors", "r10_standalone_approved_budget"):
        current_case["mode"] = unverified_mode
        uv_sess = hub.ask_research_question({"question": question})["session"]
        assert uv_sess["refused"] is True
        assert uv_sess["fact_verification_state"] == "UNSUPPORTED_CLAIM_UNVERIFIED"
        assert uv_sess["citations"] == []

    # Standalone swapped/wrong parallel & wrong-time E6 cases MUST fail closed with CITATION_FACT_CONFLICT & 0 citations
    for fail_closed_mode in (
        "parallel_lhs_comma_swapped",
        "parallel_shared_unit_swapped",
        "parallel_shared_unit_wrong_meter",
        "parallel_scope_comma_wrong_time",
        "parallel_semicolon_swapped",
        "parallel_inline_refs_swapped_values",
        "parallel_inline_refs_swapped_cites",
        "e6_wrong_time_prefix",
        "clock_noon_eleven",
        "clock_noon_one",
        "clock_morning_eleven",
        "clock_morning_nine",
        "clock_morning_ascii_nine",
        "clock_noon_ascii_eleven",
        "clock_place_noon_one",
        "clock_place_morning_nine",
        "clock_nonnumeric_noon_one",
        "pair_explicit_nonnumeric_bad",
        "wrong_single_group_time_b",
        "c7_transition_swapped",
        "r9_ordered_pair_swap",
        "r9_ordered_pair_swap_2",
        "r9_ordered_pair_swap_3",
        "r9_clock_parentheses_swap",
        "r9_joint_swap",
        "trailing_attr_tag_wrong_group",
        "r10_clause_leading_conflict",
        "r11_according_to_conflict",
    ):
        current_case["mode"] = fail_closed_mode
        fc_res = hub.ask_research_question({"question": question})["session"]
        assert fc_res["refused"] is True, f"{fail_closed_mode} should refuse: {fc_res}"
        assert fc_res["fact_verification_state"] == "CITATION_FACT_CONFLICT"
        assert fc_res["citations"] == []
        for leaked in ("8°C", "9°C", "24°C", "32°C", "26°C", "35°C", "8、", "9 米", "日照处更热", "表面温差", "在树荫处记录表面温度", "记录了表面温度", "记录表面温度", "依据是 B 组记录数据", "指出上午十点时", "据 ["):
            assert leaked not in fc_res["answer_zh"], f"{fail_closed_mode} leaked {leaked}: {fc_res}"

    current_case["mode"] = "cross_comma_wrong_group_time"
    cross_comma_res = hub.ask_research_question({"question": question})["session"]
    assert "B 组" not in cross_comma_res["answer_zh"]

    # Swapped inner temperatures (`树荫 35°C / 日照 26°C`) MUST be pruned while 8°C survives
    for inner_swap_mode in ("single_sentence_multi_fact_swapped", "paired_reversed"):
        current_case["mode"] = inner_swap_mode
        swapped_mf_res = hub.ask_research_question({"question": question})["session"]
        assert "35°C" not in swapped_mf_res["answer_zh"]
        assert "26°C" not in swapped_mf_res["answer_zh"]
        assert "8°C" in swapped_mf_res["answer_zh"]

    # Precision: unsupported piggyback assertions, causal inversions & wrong units MUST be pruned
    for bad_mode, forbidden_terms in (
        ("ye_zhengshi_medical", ("药物", "死亡率")),
        ("no_connector_medical", ("药物", "死亡率")),
        ("hai_award", ("创新奖", "市级")),
        ("non_numeric_ye_medical", ("药物", "死亡率")),
        ("carbon_short_non_numeric_causal", ("药物", "死亡率")),
        ("carbon_long_prefix_causal", ("药物", "死亡率")),
        ("carbon_long_prefix_cure", ("新药", "治愈")),
        ("source_causal_inversion", ("足以论证因果效应",)),
        ("swapped_group_attribution", ("B 组", "8°C")),
        ("nonnumeric_clause_causal", ("导致了这次温差",)),
        ("wrong_unit_meter", ("8 米",)),
        ("wrong_unit_fahrenheit", ("8°F",)),
        ("bad_prefix_yinwei", ("药物", "治愈", "癌症")),
        ("trailing_attr_tag_medical", ("药物", "死亡率", "根据证据")),
    ):
        current_case["mode"] = bad_mode
        res = hub.ask_research_question({"question": question})
        sess = res["session"]
        for term in forbidden_terms:
            assert term not in sess["answer_zh"], f"{bad_mode} leaked {term}: {sess['answer_zh']}"
        assert "9°C" in sess["answer_zh"]

    for key, src_text, wrong_num, right_num, prompt in (
        ("analysts", "会场共有三位数据员", "四位数据员", "三位数据员", "会场共有几位数据员？"),
        ("mathematician", "会场只有一位数学家", "三位数学家", "一位数学家", "会场有几位数学家？"),
        ("cnc", "会场共有两位数控工程师", "三位数控工程师", "两位数控工程师", "会场共有几位数控工程师？"),
        ("extra_reports", "档案员收到两份额外的报告", "三份额外的报告", "两份额外的报告", "档案员共收到几份额外的报告？"),
        ("textbooks", "学校购入三本地理教材", "四本地理教材", "三本地理教材", "学校购入几本地理教材？"),
        ("solar", "研究小组完成两次日照测量", "三次日照测量", "两次日照测量", "研究小组完成几次日照测量？"),
        ("regulations", "材料附有三条条例", "四条条例", "三条条例", "材料附有多少条条例？"),
    ):
        sub_state = {"answer_text": ""}

        def _count_stub(
            *, system_prompt: str, user_prompt: str, **_kw: object
        ) -> tuple[dict[str, object], str, str]:
            del system_prompt
            m_lbl = re.search(r"\[(E\d+)\]", user_prompt)
            ref_lbl = m_lbl.group(1) if m_lbl is not None else "E1"
            ans_text = sub_state["answer_text"].replace("[SOURCE]", f"[{ref_lbl}]")
            return (
                {
                    "answerable": True,
                    "answer_zh": ans_text,
                    "key_takeaways_zh": [],
                    "action_items_zh": [],
                    "citations": [{"ref": ref_lbl, "note_zh": ""}],
                },
                "ollama",
                "qwen3.5:9b",
            )

        sub_dir = tmp_path / f"r13_cnt_{key}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        sub_env = _build_env(sub_dir, monkeypatch, completer=_StubCompleter(_count_stub))
        sub_hub = sub_env["hub"]
        sub_hub._now = _advancing_now
        sub_imp = LocalContentProvider(sub_env["repo"], sub_env["data_root"], now=lambda: NOW)
        doc_bytes = f"{src_text}。".encode("utf-8")
        sub_imp.import_stream("会议实录.txt", io.BytesIO(doc_bytes), len(doc_bytes))

        sub_state["answer_text"] = f"{src_text} [SOURCE]。"
        ok_sess = sub_hub.ask_research_question({"question": prompt})["session"]
        ok_md = re.search(r"^## 综合结论\n(.*?)(?=\n## |\Z)", ok_sess["obsidian_markdown"], re.M | re.S)
        assert ok_md is not None
        assert ok_sess["refused"] is False
        assert ok_sess["answer_zh"].startswith(f"{src_text} [")
        assert ok_md.group(1).strip() == ok_sess["answer_zh"]
        assert len(ok_sess["citations"]) >= 1

        wrong_clause = src_text.replace(right_num, wrong_num)
        sub_state["answer_text"] = f"{wrong_clause} [SOURCE]。"
        bad_sess = sub_hub.ask_research_question({"question": prompt})["session"]
        assert bad_sess["refused"] is True, f"{key} wrong count should refuse: {bad_sess}"
        assert bad_sess["fact_verification_state"] == "CITATION_FACT_CONFLICT"
        assert bad_sess["citations"] == []
        assert wrong_num not in bad_sess["answer_zh"]
        assert wrong_num not in bad_sess["obsidian_markdown"]

    # Round 14: phantom-1 blockers (`统一口径`, `偕同/伙同`) refuse on mismatch while valid paraphrases retain verbatim
    for r14_key, r14_src, r14_claim, r14_prompt, r14_expect_refuse in (
        ("r14_phantom_stated", "三位专家采用统一口径核算收入", "一位专家采用统一口径核算收入", "几位专家采用了统一口径？", True),
        ("r14_phantom_stated_short", "三位专家统一口径核算全部收入", "一位专家统一口径核算全部收入", "几位专家核算收入？", True),
        ("r14_phantom_unstated", "专家采用统一口径核算收入", "一位专家采用统一口径核算收入", "有几位专家核算收入？", True),
        ("r14_phantom_cnc", "数控工程师采用统一口径测量", "一位数控工程师采用统一口径测量", "有几位数控工程师测量？", True),
        ("r14_escort_xietong", "负责人偕同三位专家出席会议", "负责人偕同一位专家出席会议", "负责人偕同几位专家出席会议？", True),
        ("r14_escort_huotong", "调查员伙同三位同事伪造了记录", "调查员伙同一位同事伪造了记录", "调查员伙同几位同事伪造了记录？", True),
        ("r14_para_accounting", "各部门采用相同口径核算月度收入", "各部门采用统一口径核算月度收入", "各部门如何核算月度收入？", False),
        ("r14_para_unified_deploy", "中心统一进行部署", "中心统一部署", "中心如何部署？", False),
        ("r14_para_unified_process", "中心统一进行处理", "中心统一处理", "中心如何处理？", False),
        ("r14_para_centralized", "中心集中部署全部设备", "中心统一部署全部设备", "中心怎样部署全部设备？", False),
        ("r14_para_monday_deploy", "每周一，部署监测软件", "每周一部署监测软件", "何时部署监测软件？", False),
        ("r14_para_monday_process", "每周一，处理采购申请", "每周一处理采购申请", "何时处理采购申请？", False),
        ("r14_para_monday_deploy_verbatim", "每周一，部署监测软件", "每周一，部署监测软件", "何时部署监测软件？", False),
        ("r14_para_monday_process_verbatim", "每周一，处理采购申请", "每周一，处理采购申请", "何时处理采购申请？", False),
        ("r15_weekday_deploy_wrong", "运维团队每周一部署监测软件", "运维团队每周二部署监测软件", "运维团队每周几部署监测软件？", True),
        ("r15_weekday_proc_wrong", "财务部每星期三处理采购申请", "财务部每星期五处理采购申请", "财务部每星期几处理采购申请？", True),
        ("r15_weekday_review_wrong", "编辑每周二，审核来稿", "编辑每周四，审核来稿", "编辑每周几审核来稿？", True),
        ("r15_weekday_plain_wrong", "药房每周一开门", "药房每周三开门", "药房每周几开门？", True),
        ("r15_insurance_wrong", "客户提交保单三份", "客户提交保单一份", "客户提交了几份保单？", True),
        ("r15_vice_president_wrong", "工作人员赠送副总统三本画册", "工作人员赠送副总统一本画册", "工作人员赠送副总统几本画册？", True),
        ("r15_week_extra_wrong", "本周六名额外招募的志愿者抵达现场", "本周三名额外招募的志愿者抵达现场", "本周有几名额外招募的志愿者抵达现场？", True),
        ("r15_week_three_wrong", "上周六人均已到岗", "上周三人均已到岗", "上周几人已到岗？", True),
        ("r15_weekday_deploy_right", "运维团队每周一部署监测软件", "运维团队每周一部署监测软件", "运维团队每周几部署监测软件？", False),
        ("r15_weekday_review_right", "编辑每周二，审核来稿", "编辑每周二，审核来稿", "编辑每周几审核来稿？", False),
        ("r15_insurance_right", "客户提交保单一份", "客户提交保单一份", "客户提交了几份保单？", False),
        ("r15_vice_president_right", "工作人员赠送副总统一本画册", "工作人员赠送副总统一本画册", "工作人员赠送副总统几本画册？", False),
    ):
        r14_state = {"answer_text": f"{r14_claim} [SOURCE]。"}

        def _r14_stub(
            *, system_prompt: str, user_prompt: str, **_kw: object
        ) -> tuple[dict[str, object], str, str]:
            del system_prompt
            m_lbl = re.search(r"\[(E\d+)\]", user_prompt)
            ref_lbl = m_lbl.group(1) if m_lbl is not None else "E1"
            ans_text = r14_state["answer_text"].replace("[SOURCE]", f"[{ref_lbl}]")
            return (
                {
                    "answerable": True,
                    "answer_zh": ans_text,
                    "key_takeaways_zh": [],
                    "action_items_zh": [],
                    "citations": [{"ref": ref_lbl, "note_zh": ""}],
                },
                "ollama",
                "qwen3.5:9b",
            )

        r14_dir = tmp_path / f"r14_{r14_key}"
        r14_dir.mkdir(parents=True, exist_ok=True)
        r14_env = _build_env(r14_dir, monkeypatch, completer=_StubCompleter(_r14_stub))
        r14_hub = r14_env["hub"]
        r14_hub._now = _advancing_now
        r14_imp = LocalContentProvider(r14_env["repo"], r14_env["data_root"], now=lambda: NOW)
        r14_bytes = f"{r14_src}。".encode("utf-8")
        r14_imp.import_stream("研究实录.txt", io.BytesIO(r14_bytes), len(r14_bytes))

        r14_sess = r14_hub.ask_research_question({"question": r14_prompt})["session"]
        if r14_expect_refuse:
            assert r14_sess["refused"] is True, f"{r14_key} should refuse: {r14_sess}"
            assert r14_sess["fact_verification_state"] == "CITATION_FACT_CONFLICT"
            assert r14_sess["citations"] == []
            assert r14_claim not in r14_sess["answer_zh"]
            assert r14_claim not in r14_sess["obsidian_markdown"]
        else:
            r14_md = re.search(r"^## 综合结论\n(.*?)(?=\n## |\Z)", r14_sess["obsidian_markdown"], re.M | re.S)
            assert r14_sess["refused"] is False, f"{r14_key} should not refuse: {r14_sess}"
            assert r14_sess["answer_zh"].startswith(f"{r14_claim} [")
            assert len(r14_sess["citations"]) >= 1
            assert r14_md is not None and r14_md.group(1).strip() == r14_sess["answer_zh"]


def test_r3_p1_03b_scoped_obsidian_bundle_filters_research_qa_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    def _completer(
        *, system_prompt: str, user_prompt: str, **_kw: object
    ) -> tuple[dict[str, object], str, str]:
        if "WEEKLY_BRIEF_SCHEMA" in system_prompt:
            return (
                {
                    "title_zh": "《本周测温研究周报》",
                    "executive_summary_zh": "汇总必看、收藏及范围外样本（[[private.md]]）。",
                    "top_shifts_zh": [
                        {
                            "title_zh": "测温观测演进",
                            "detail_zh": "含范围外样本 private.md 总结。",
                            "topic_name": "测温研究",
                        }
                    ],
                    "product_opportunities_zh": ["测温对比工具"],
                    "business_monetization_zh": ["研究周报订阅"],
                },
                "ollama",
                "qwen3.5:9b",
            )
        del system_prompt
        if "R3_OUTSIDE_ONLY" in user_prompt:
            return (
                {
                    "answerable": True,
                    "answer_zh": "内部样本读数为 17°C [E1]。",
                    "key_takeaways_zh": ["内部样本读数为 17°C [E1]"],
                    "action_items_zh": [],
                    "citations": [{"ref": "E1", "note_zh": "17°C"}],
                },
                "ollama",
                "qwen3.5:9b",
            )
        if "R3_CROSS_MIXED" in user_prompt:
            return (
                {
                    "answerable": True,
                    "answer_zh": "必看为 24°C [E1]，范围外为 31°C [E2]。",
                    "key_takeaways_zh": [],
                    "action_items_zh": [],
                    "citations": [{"ref": "E1", "note_zh": "24°C"}, {"ref": "E2", "note_zh": "31°C"}],
                },
                "ollama",
                "qwen3.5:9b",
            )
        if "R3_MUST_ONLY" in user_prompt:
            return (
                {
                    "answerable": True,
                    "answer_zh": "必看读数为 24°C [E1]。",
                    "key_takeaways_zh": [],
                    "action_items_zh": [],
                    "citations": [{"ref": "E1", "note_zh": "24°C"}],
                },
                "ollama",
                "qwen3.5:9b",
            )

        is_must = "MUST_24C" in user_prompt
        is_star = "STAR_26C" in user_prompt
        return (
            {
                "headline_zh": "必看笔记" if is_must else ("收藏笔记" if is_star else "范围外笔记"),
                "summary_zh": "测温观测。",
                "score": 9.0 if is_must else 6.5,
                "score_reason_zh": "测温记录",
                "recommendation_tier": "MUST_WATCH" if is_must else "WORTH_SKIMMING",
                "content_bucket": "DEEP_DIVE",
                "topics_zh": ["测温研究"],
                "topic_cluster_zh": "测温研究",
                "core_points": [
                    {
                        "text_zh": "核心证据。",
                        "section_index": 0,
                        "evidence_quote": "MUST_24C" if is_must else ("STAR_26C" if is_star else "INTERNAL_17C"),
                    }
                ],
                "product_opportunities_zh": [],
                "business_opportunities_zh": [],
                "filtered_noise_zh": [],
            },
            "ollama",
            "qwen3.5:9b",
        )

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_completer))
    hub = env["hub"]
    fast_app = env["fast_app"]
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)

    must_b = "必看材料 MUST_24C 树荫测得 24°C。".encode("utf-8")
    star_b = "收藏材料 STAR_26C 树荫测得 26°C。".encode("utf-8")
    priv_b = "内部材料 INTERNAL_17C 与 OUTSIDE_31C 读数 17°C 和 31°C。".encode("utf-8")

    must_imp = provider.import_stream("must.md", io.BytesIO(must_b), len(must_b))
    star_imp = provider.import_stream("star.md", io.BytesIO(star_b), len(star_b))
    priv_imp = provider.import_stream("private.md", io.BytesIO(priv_b), len(priv_b))

    hub.distill_video(must_imp.content_id)
    hub.distill_video(star_imp.content_id)
    hub.distill_video(priv_imp.content_id)
    hub.generate_weekly_brief()
    star_status, _ = fast_app.handle(
        "POST",
        "/api/v1/workspace-ai/curation/batch",
        json.dumps({"video_ids": [star_imp.content_id], "starred": True}).encode("utf-8"),
    )
    assert star_status == 200

    # 1. Session citing ONLY must
    hub.ask_research_question(
        {
            "question": "R3_MUST_ONLY 必看读数是多少？",
            "video_ids": [must_imp.content_id],
        }
    )
    # 2. Cross-scope session citing must + private
    hub.ask_research_question(
        {
            "question": "R3_CROSS_MIXED 必看与范围外分别多少？",
            "video_ids": [must_imp.content_id, priv_imp.content_id],
        }
    )
    # 3. Outside-scope session citing ONLY private
    hub.ask_research_question(
        {
            "question": "R3_OUTSIDE_ONLY 内部样本读数是多少？",
            "video_ids": [priv_imp.content_id],
        }
    )

    def _qa_entries(scope: str) -> tuple[list[str], dict[str, object], bytes]:
        _, zbytes, counts, _ = hub.build_obsidian_vault_zip(scope=scope)
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            qas = [n for n in zf.namelist() if n.startswith("04-跨视频深度问答/")]
        return qas, counts, zbytes

    # Seed pre-existing DB sessions with incomplete IDs / count mismatch referencing private.md (Round 4 P1-03b)
    wconn = hub._connect_write()
    try:
        incomplete_md = (
            "---\ntitle: \"R4_INCOMPLETE_MIXED\"\n---\n"
            "> **核验覆盖材料（2 份）**：[[must.md]] (`文档`) · [[private.md]] (`文档`)\n\n"
            "上午 24°C [E1]。内部 PRIVATE_17C [E2]。\n"
            "- **[E1]** [[must.md]] `P1`：MUST_24C\n"
            "- **[E2]** [[private.md]] `P1`：PRIVATE_17C\n"
        )
        wconn.execute(
            """
            INSERT INTO research_qa_sessions (
                session_id, question, answer_zh, key_takeaways_json,
                action_items_json, citations_json, video_count,
                provider, model, obsidian_markdown, created_at, scope_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "qa-r4-incomplete-must-other",
                "R4_INCOMPLETE_MUST_OTHER 读数",
                "上午 24°C [E1]。内部 PRIVATE_17C [E2]。",
                "[]",
                "[]",
                json.dumps(
                    [
                        {"video_id": must_imp.content_id, "video_title": "must.md"},
                        {"video_id": None, "video_title": "private.md"},
                    ]
                ),
                2,
                "ollama",
                "qwen3.5:9b",
                incomplete_md,
                format_utc_datetime(NOW + timedelta(seconds=10)),
                json.dumps(
                    {
                        "covered_sources": [
                            {"video_id": must_imp.content_id, "title": "must.md"},
                            {"title": "private.md"},
                        ],
                        "covered_source_count": 2,
                    }
                ),
            ),
        )
        wconn.execute(
            """
            INSERT INTO research_qa_sessions (
                session_id, question, answer_zh, key_takeaways_json,
                action_items_json, citations_json, video_count,
                provider, model, obsidian_markdown, created_at, scope_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "qa-r4-star-count-mismatch",
                "R4_COUNT_MISMATCH_STAR_OTHER 读数",
                "收藏 26°C [E1]。",
                "[]",
                "[]",
                json.dumps([{"video_id": star_imp.content_id, "video_title": "star.md"}]),
                2,
                "ollama",
                "qwen3.5:9b",
                "- **[E1]** [[star.md]] `P1`：PRIVATE_17C\n",
                format_utc_datetime(NOW + timedelta(seconds=11)),
                json.dumps(
                    {
                        "covered_sources": [{"video_id": star_imp.content_id, "title": "star.md"}],
                        "covered_source_count": 2,
                    }
                ),
            ),
        )
        wconn.execute(
            """
            INSERT INTO research_qa_sessions (
                session_id, question, answer_zh, key_takeaways_json,
                action_items_json, citations_json, video_count,
                provider, model, obsidian_markdown, created_at, scope_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "qa-r5-repeated-cover-must",
                "R5_REPEATED_COVER_MUST",
                "来源外研究记录为 PRIVATE_17C [E1]。",
                "[]",
                "[]",
                json.dumps([{"video_id": must_imp.content_id, "video_title": "must.md"}]),
                1,
                "ollama",
                "qwen3.5:9b",
                "## 综合结论\n来源外研究记录为 PRIVATE_17C [E1]。\n",
                format_utc_datetime(NOW + timedelta(seconds=12)),
                json.dumps(
                    {
                        "covered_sources": [
                            {"video_id": must_imp.content_id, "title": "must.md"},
                            {"video_id": must_imp.content_id, "title": "must.md"},
                        ],
                        "covered_source_count": 2,
                    }
                ),
            ),
        )
        wconn.execute(
            """
            INSERT INTO research_qa_sessions (
                session_id, question, answer_zh, key_takeaways_json,
                action_items_json, citations_json, video_count,
                provider, model, obsidian_markdown, created_at, scope_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "qa-r5-body-wikilink-must",
                "R5_BODY_WIKILINK_MUST",
                "综合结论见 [[private.md]]。PRIVATE_17C [E1]。",
                "[]",
                "[]",
                json.dumps([{"video_id": must_imp.content_id, "video_title": "must.md"}]),
                1,
                "ollama",
                "qwen3.5:9b",
                "## 综合结论\n综合结论见 [[private.md]]。PRIVATE_17C [E1]。\n",
                format_utc_datetime(NOW + timedelta(seconds=13)),
                json.dumps(
                    {
                        "covered_sources": [
                            {"video_id": must_imp.content_id, "title": "must.md"},
                        ],
                        "covered_source_count": 1,
                    }
                ),
            ),
        )
        wconn.execute(
            """
            INSERT INTO research_qa_sessions (
                session_id, question, answer_zh, key_takeaways_json,
                action_items_json, citations_json, video_count,
                provider, model, obsidian_markdown, created_at, scope_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "qa-r5-quote-wikilink-star",
                "R5_QUOTE_WIKILINK_STAR",
                "收藏 26°C [E1]。\n> 摘录引用 [[private.md]]：PRIVATE_17C [E1]。",
                "[]",
                "[]",
                json.dumps([{"video_id": star_imp.content_id, "video_title": "star.md"}]),
                1,
                "ollama",
                "qwen3.5:9b",
                "## 原文证据链\n> 摘录引用 [[private.md]]：PRIVATE_17C\n",
                format_utc_datetime(NOW + timedelta(seconds=14)),
                json.dumps(
                    {
                        "covered_sources": [
                            {"video_id": star_imp.content_id, "title": "star.md"},
                        ],
                        "covered_source_count": 1,
                    }
                ),
            ),
        )
        wconn.commit()
    finally:
        wconn.close()

    all_qas, all_counts, all_zip = _qa_entries("all")
    assert len(all_qas) == 8
    assert all_counts["research_sessions"] == 8
    with zipfile.ZipFile(io.BytesIO(all_zip), "r") as zf_all:
        all_moc_md = zf_all.read("02-专题演化MOC/测温研究.md").decode("utf-8")
        assert "[[must.md]]" in all_moc_md
        assert "[[star.md]]" in all_moc_md
        assert "[[private.md]]" in all_moc_md
        assert "范围外笔记" in all_moc_md
        assert any(n.startswith("01-AI情报周报/") for n in zf_all.namelist())

    must_qas, must_counts, must_zip = _qa_entries("must_watch")
    assert len(must_qas) == 1
    assert "R3_MUST_ONLY" in must_qas[0]
    assert not any(
        "R3_CROSS_MIXED" in q
        or "R3_OUTSIDE_ONLY" in q
        or "R4_INCOMPLETE_MUST_OTHER" in q
        or "R5_REPEATED_COVER_MUST" in q
        or "R5_BODY_WIKILINK_MUST" in q
        for q in must_qas
    )
    assert must_counts["research_sessions"] == 1
    assert b"PRIVATE_17C" not in must_zip
    with zipfile.ZipFile(io.BytesIO(must_zip), "r") as zf_must:
        for member in zf_must.namelist():
            body = zf_must.read(member).decode("utf-8", errors="replace")
            for forbidden in ("private.md", "范围外", "star.md", "收藏笔记"):
                assert forbidden not in body, f"must_watch leaked {forbidden} in {member}"
        must_moc_md = zf_must.read("02-专题演化MOC/测温研究.md").decode("utf-8")
        assert "video_count: 1" in must_moc_md
        assert "[[must.md]]" in must_moc_md

    star_qas, star_counts, star_zip = _qa_entries("starred")
    assert star_qas == []
    assert star_counts["research_sessions"] == 0
    assert b"PRIVATE_17C" not in star_zip
    with zipfile.ZipFile(io.BytesIO(star_zip), "r") as zf_star:
        for member in zf_star.namelist():
            body = zf_star.read(member).decode("utf-8", errors="replace")
            for forbidden in ("private.md", "范围外", "must.md", "必看笔记"):
                assert forbidden not in body, f"starred leaked {forbidden} in {member}"
        star_moc_md = zf_star.read("02-专题演化MOC/测温研究.md").decode("utf-8")
        assert "video_count: 1" in star_moc_md
        assert "[[star.md]]" in star_moc_md


def test_r8_weekly_brief_scoped_zip_lifecycle_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Round 8 P1: scoped ZIPs must exclude historical weekly briefs whose >6th input
    was later re-distilled or downgraded out of MUST_WATCH/starred scope, without
    overblocking valid scoped weekly briefs generated before unrelated docs."""
    import json

    clock = {"now": NOW}

    def _completer(
        *, system_prompt: str, user_prompt: str, **_kw: object
    ) -> tuple[dict[str, object], str, str]:
        if "WEEKLY_BRIEF_SCHEMA" in system_prompt:
            if "DOC7_DOWNGRADED_MARKER" in user_prompt:
                detail = "第七站降级前观测到异常峰值。"
            elif "DOC7_PRIV_MARKER" in user_prompt:
                detail = "第七站测温观测显示地下管廊升温。"
            else:
                detail = "仅包含范围内核心观测结论。"
            return (
                {
                    "title_zh": "《本周站区观测周报》",
                    "executive_summary_zh": detail,
                    "top_shifts_zh": [
                        {
                            "title_zh": "观测变化",
                            "detail_zh": detail,
                            "topic_name": "站区测温",
                        }
                    ],
                    "product_opportunities_zh": ["站区温差对比"],
                    "business_monetization_zh": ["周报订阅"],
                },
                "ollama",
                "qwen3.5:9b",
            )
        is_priv_v2 = "PRIV_REDISTILL_V2" in user_prompt
        is_priv = "DOC7_PRIV_MARKER" in user_prompt
        is_priv_r9 = "PRIVATE_R9_WORTH_SKIMMING" in user_prompt
        is_down_v1 = "DOC7_DOWNGRADED_MARKER" in user_prompt
        is_down_v2 = "DOC7_NOW_SKIMMING" in user_prompt
        is_later = "LATER_UNRELATED" in user_prompt
        if is_priv_v2 or is_priv:
            headline = "第七站内部样本"
            summary = "第七站复测更新。" if is_priv_v2 else "第七站测温观测显示地下管廊升温。"
            score, tier = 6.0, "WORTH_SKIMMING"
            quote = "DOC7_PRIV_MARKER"
        elif is_priv_r9:
            headline = "第十三站低分内部样本"
            summary = "第十三站地下管廊低分记录。"
            score, tier = 5.2, "WORTH_SKIMMING"
            quote = "PRIVATE_R9_WORTH_SKIMMING"
        elif is_down_v2:
            headline = "第七站复审样本"
            summary = "第七站复审已降级为略读。"
            score, tier = 6.2, "WORTH_SKIMMING"
            quote = "DOC7_NOW_SKIMMING"
        elif is_down_v1:
            headline = "第七站待降级样本"
            summary = "第七站降级前观测到异常峰值。"
            score, tier = 8.6, "MUST_WATCH"
            quote = "DOC7_DOWNGRADED_MARKER"
        elif is_later:
            headline = "后续无关样本"
            summary = "后续新增范围外材料。"
            score, tier = 5.5, "WORTH_SKIMMING"
            quote = "LATER_UNRELATED"
        else:
            headline = "核心观测站"
            summary = "范围内高分站区观测。"
            score, tier = 9.2, "MUST_WATCH"
            quote = "IN_SCOPE_STATION"
        return (
            {
                "headline_zh": headline,
                "summary_zh": summary,
                "score": score,
                "score_reason_zh": "观测质量",
                "recommendation_tier": tier,
                "content_bucket": "DEEP_DIVE",
                "topics_zh": ["站区测温"],
                "topic_cluster_zh": "站区测温",
                "core_points": [{"text_zh": summary, "section_index": 0, "evidence_quote": quote}],
                "product_opportunities_zh": [],
                "business_opportunities_zh": [],
                "filtered_noise_zh": [],
            },
            "ollama",
            "qwen3.5:9b",
        )

    def _run_scenario(case_name: str, case_fn: object) -> None:
        sub_dir = tmp_path / case_name
        sub_dir.mkdir(parents=True, exist_ok=True)
        clock["now"] = NOW
        env = _build_env(sub_dir, monkeypatch, completer=_StubCompleter(_completer))
        hub = env["hub"]
        hub._now = lambda: clock["now"]
        provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: clock["now"])
        case_fn(hub, provider, env["fast_app"])  # type: ignore[operator]

    # Scenario A: 6 must_watch starred + 7th unstarred doc -> brief -> +1 day re-distill 7th
    def _scenario_a(hub, provider, fast_app) -> None:
        must_ids: list[str] = []
        for idx in range(1, 7):
            raw = f"站区{idx} IN_SCOPE_STATION 测温观测。".encode("utf-8")
            imp = provider.import_stream(f"station-{idx}.md", io.BytesIO(raw), len(raw))
            hub.distill_video(imp.content_id)
            must_ids.append(imp.content_id)
        priv_v1 = "内部站 DOC7_PRIV_MARKER 第七站测温观测显示地下管廊升温。".encode("utf-8")
        priv_imp = provider.import_stream("private.md", io.BytesIO(priv_v1), len(priv_v1))
        hub.distill_video(priv_imp.content_id)
        status, _ = fast_app.handle(
            "POST",
            "/api/v1/workspace-ai/curation/batch",
            json.dumps({"video_ids": must_ids, "starred": True}).encode("utf-8"),
        )
        assert status == 200
        brief_res_a = hub.generate_weekly_brief()
        pick_ids_a = [p["video_id"] for p in brief_res_a["weekly_brief"]["must_watch_picks"]]
        assert len(pick_ids_a) == 6
        assert priv_imp.content_id not in pick_ids_a
        rconn_a = hub._connect_read()
        try:
            f_row_a = rconn_a.execute(
                "SELECT funnel_stats_json FROM weekly_ai_briefs WHERE brief_id = ?",
                (brief_res_a["weekly_brief"]["brief_id"],),
            ).fetchone()
        finally:
            rconn_a.close()
        assert priv_imp.content_id in json.loads(str(f_row_a["funnel_stats_json"]))["source_video_ids"]

        # Re-distill 7th doc 1 day later so updated_at > brief.created_at
        clock["now"] = NOW + timedelta(days=1)
        hub.distill_video(priv_imp.content_id)

        _, all_bytes, _, _ = hub.build_obsidian_vault_zip(scope="all")
        with zipfile.ZipFile(io.BytesIO(all_bytes), "r") as zf_all:
            assert any(n.startswith("01-AI情报周报/") for n in zf_all.namelist())

        for scoped in ("starred", "must_watch"):
            _, zbytes, counts, _ = hub.build_obsidian_vault_zip(scope=scoped)
            assert counts["weekly_briefs"] == 0
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                assert not any(n.startswith("01-AI情报周报/") for n in zf.namelist())
                for member in zf.namelist():
                    body = zf.read(member).decode("utf-8", errors="replace")
                    for leaked in ("地下管廊", "private.md", "第七站内部样本"):
                        assert leaked not in body, f"{scoped} leaked {leaked} in {member}"

        # Damaged/truncated manifest boundary: source_video_ids shortened to 6 picks while window had 7 inputs -> fail closed
        damaged_payload = json.loads(str(f_row_a["funnel_stats_json"]))
        damaged_payload["source_video_ids"] = pick_ids_a
        wconn_dam = hub._connect_write()
        try:
            wconn_dam.execute(
                "UPDATE weekly_ai_briefs SET funnel_stats_json = ? WHERE brief_id = ?",
                (json.dumps(damaged_payload), brief_res_a["weekly_brief"]["brief_id"]),
            )
            wconn_dam.commit()
        finally:
            wconn_dam.close()
        for scoped in ("starred", "must_watch"):
            _, zbytes_dam, counts_dam, _ = hub.build_obsidian_vault_zip(scope=scoped)
            assert counts_dam["weekly_briefs"] == 0
            with zipfile.ZipFile(io.BytesIO(zbytes_dam), "r") as zf_dam:
                assert not any(n.startswith("01-AI情报周报/") for n in zf_dam.namelist())
                for member in zf_dam.namelist():
                    body = zf_dam.read(member).decode("utf-8", errors="replace")
                    assert "地下管廊" not in body

    # Scenario B: 7 MUST_WATCH docs (6 starred + 7th unstarred) -> brief -> re-distill 7th as WORTH_SKIMMING
    def _scenario_b(hub, provider, fast_app) -> None:
        must_ids: list[str] = []
        for idx in range(1, 7):
            raw = f"站区{idx} IN_SCOPE_STATION 测温观测。".encode("utf-8")
            imp = provider.import_stream(f"mw-{idx}.md", io.BytesIO(raw), len(raw))
            hub.distill_video(imp.content_id)
            must_ids.append(imp.content_id)
        raw7 = "站区7 IN_SCOPE_STATION DOC7_DOWNGRADED_MARKER 观测到异常峰值。".encode("utf-8")
        imp7 = provider.import_stream("doc7_downgraded.md", io.BytesIO(raw7), len(raw7))
        hub.distill_video(imp7.content_id)
        status, _ = fast_app.handle(
            "POST",
            "/api/v1/workspace-ai/curation/batch",
            json.dumps({"video_ids": must_ids, "starred": True}).encode("utf-8"),
        )
        assert status == 200
        brief_res_b = hub.generate_weekly_brief()
        pick_ids_b = [p["video_id"] for p in brief_res_b["weekly_brief"]["must_watch_picks"]]
        assert len(pick_ids_b) == 6
        assert imp7.content_id not in pick_ids_b
        rconn_b = hub._connect_read()
        try:
            f_row_b = rconn_b.execute(
                "SELECT funnel_stats_json FROM weekly_ai_briefs WHERE brief_id = ?",
                (brief_res_b["weekly_brief"]["brief_id"],),
            ).fetchone()
        finally:
            rconn_b.close()
        assert imp7.content_id in json.loads(str(f_row_b["funnel_stats_json"]))["source_video_ids"]

        # Re-distill 7th doc into WORTH_SKIMMING 1 day later
        clock["now"] = NOW + timedelta(days=1)
        hub.distill_video(imp7.content_id)
        wconn = hub._connect_write()
        try:
            wconn.execute(
                "UPDATE video_ai_briefs SET recommendation_tier = 'WORTH_SKIMMING', score = 6.2, updated_at = ? WHERE video_id = ?",
                (format_utc_datetime(clock["now"]), imp7.content_id),
            )
            wconn.commit()
        finally:
            wconn.close()

        _, mw_bytes, mw_counts, _ = hub.build_obsidian_vault_zip(scope="must_watch")
        assert mw_counts["weekly_briefs"] == 0
        with zipfile.ZipFile(io.BytesIO(mw_bytes), "r") as zf_mw:
            assert not any(n.startswith("01-AI情报周报/") for n in zf_mw.namelist())
            for member in zf_mw.namelist():
                body = zf_mw.read(member).decode("utf-8", errors="replace")
                for leaked in ("异常峰值", "doc7_downgraded"):
                    assert leaked not in body, f"must_watch leaked {leaked} in {member}"

    # Scenario C: Valid scoped weekly brief generated when only in-scope docs exist stays exported even after unrelated doc distilled later
    def _scenario_c(hub, provider, fast_app) -> None:
        in_ids: list[str] = []
        for idx in range(1, 3):
            raw = f"站区{idx} IN_SCOPE_STATION 测温观测。".encode("utf-8")
            imp = provider.import_stream(f"valid-{idx}.md", io.BytesIO(raw), len(raw))
            hub.distill_video(imp.content_id)
            in_ids.append(imp.content_id)
        status, _ = fast_app.handle(
            "POST",
            "/api/v1/workspace-ai/curation/batch",
            json.dumps({"video_ids": in_ids, "starred": True}).encode("utf-8"),
        )
        assert status == 200
        brief_res = hub.generate_weekly_brief()
        brief_id = str(brief_res["weekly_brief"]["brief_id"])

        clock["now"] = NOW + timedelta(days=1)
        later_raw = "后续 LATER_UNRELATED 范围外材料。".encode("utf-8")
        later_imp = provider.import_stream("later_out.md", io.BytesIO(later_raw), len(later_raw))
        hub.distill_video(later_imp.content_id)

        for scoped in ("must_watch", "starred"):
            _, zbytes, counts, _ = hub.build_obsidian_vault_zip(scope=scoped)
            assert counts["weekly_briefs"] == 1, f"{scoped} should retain valid brief {brief_id}"
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                w_files = [n for n in zf.namelist() if n.startswith("01-AI情报周报/")]
                assert len(w_files) == 1
                assert "later_out" not in zf.read(w_files[0]).decode("utf-8")

        # Legacy row without source_video_ids + 6 picks must fail closed
        wconn = hub._connect_write()
        try:
            raw_picks = json.dumps([{"video_id": vid} for vid in (in_ids * 3)])
            raw_funnel = json.dumps({"must_watch_count": 7, "worth_skimming_count": 0, "window": {"in_window_count": 7}})
            wconn.execute(
                "UPDATE weekly_ai_briefs SET must_watch_picks_json = ?, funnel_stats_json = ? WHERE brief_id = ?",
                (raw_picks, raw_funnel, brief_id),
            )
            wconn.commit()
        finally:
            wconn.close()
        _, zbytes_legacy, counts_legacy, _ = hub.build_obsidian_vault_zip(scope="starred")
        assert counts_legacy["weekly_briefs"] == 0
        with zipfile.ZipFile(io.BytesIO(zbytes_legacy), "r") as zf_leg:
            assert not any(n.startswith("01-AI情报周报/") for n in zf_leg.namelist())

    # Scenario D: 12 high-score MUST_WATCH starred docs + 13th low-score WORTH_SKIMMING doc ->
    # brief inputs = top 12 only; both starred AND must_watch ZIPs must keep this valid weekly brief
    def _scenario_d(hub, provider, fast_app) -> None:
        public_ids: list[str] = []
        for idx in range(1, 13):
            raw = f"公共站{idx} IN_SCOPE_STATION 测温观测。".encode("utf-8")
            imp = provider.import_stream(f"public-{idx}.md", io.BytesIO(raw), len(raw))
            hub.distill_video(imp.content_id)
            public_ids.append(imp.content_id)
        priv13_raw = "第十三站 PRIVATE_R9_WORTH_SKIMMING 地下管廊低分记录。".encode("utf-8")
        priv13_imp = provider.import_stream("private-r9.md", io.BytesIO(priv13_raw), len(priv13_raw))
        hub.distill_video(priv13_imp.content_id)
        status, _ = fast_app.handle(
            "POST",
            "/api/v1/workspace-ai/curation/batch",
            json.dumps({"video_ids": public_ids, "starred": True}).encode("utf-8"),
        )
        assert status == 200
        brief_res_d = hub.generate_weekly_brief()
        rconn_d = hub._connect_read()
        try:
            f_row_d = rconn_d.execute(
                "SELECT funnel_stats_json FROM weekly_ai_briefs WHERE brief_id = ?",
                (brief_res_d["weekly_brief"]["brief_id"],),
            ).fetchone()
        finally:
            rconn_d.close()
        source_ids_d = json.loads(str(f_row_d["funnel_stats_json"]))["source_video_ids"]
        assert len(source_ids_d) == 12
        assert priv13_imp.content_id not in source_ids_d
        assert set(source_ids_d) == set(public_ids)

        for scoped in ("must_watch", "starred"):
            _, zbytes, counts, _ = hub.build_obsidian_vault_zip(scope=scoped)
            assert counts["weekly_briefs"] == 1, f"{scoped} should retain valid 12-source brief"
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                assert len([n for n in zf.namelist() if n.startswith("01-AI情报周报/")]) == 1
                for member in zf.namelist():
                    body = zf.read(member).decode("utf-8", errors="replace")
                    for leaked in ("private-r9", "第十三站低分内部样本", "地下管廊低分"):
                        assert leaked not in body, f"{scoped} leaked {leaked} in {member}"

    _run_scenario("scenario_a", _scenario_a)
    _run_scenario("scenario_b", _scenario_b)
    _run_scenario("scenario_c", _scenario_c)
    _run_scenario("scenario_d", _scenario_d)


def test_r3_p1_05_cancel_commit_mutual_exclusion_research_and_visual(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3
    import subprocess
    import threading

    from youtube_intel.local_api import ApiError
    from youtube_intel.offline_transcription import media_tool

    def _fast_qa(
        *, system_prompt: str, user_prompt: str, **_kw: object
    ) -> tuple[dict[str, object], str, str]:
        del system_prompt, user_prompt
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

    env = _build_env(tmp_path, monkeypatch, completer=_StubCompleter(_fast_qa))
    hub = env["hub"]
    provider = LocalContentProvider(env["repo"], env["data_root"], now=lambda: NOW)
    b1 = "上午十点树荫 24°C，日照 32°C，两处相差 8°C。".encode("utf-8")
    provider.import_stream("temp.md", io.BytesIO(b1), len(b1))

    # 1. Cancel fires BETWEEN last pre-write check and INSERT commit on Research Q&A
    insert_entered = threading.Event()
    release_insert = threading.Event()
    orig_connect_write = hub._connect_write

    def _traced_qa_connect() -> sqlite3.Connection:
        conn = orig_connect_write()

        def _trace(sql: str) -> None:
            if "INSERT INTO research_qa_sessions" in sql:
                insert_entered.set()
                release_insert.wait(timeout=3.0)

        conn.set_trace_callback(_trace)
        return conn

    monkeypatch.setattr(hub, "_connect_write", _traced_qa_connect)
    qa_box: dict[str, object] = {}

    def _run_qa() -> None:
        try:
            qa_box["res"] = hub.ask_research_question(
                {
                    "question": "R3_COMMIT_BARRIER_QA 上午温差是多少？",
                    "client_request_id": "qa-r3-barrier",
                }
            )
        except Exception as exc:  # noqa: BLE001
            qa_box["exc"] = exc

    t_qa = threading.Thread(target=_run_qa)
    t_qa.start()
    assert insert_entered.wait(timeout=3.0)
    cancel_res = hub.cancel_client_request("qa-r3-barrier")
    assert cancel_res["cancelled"] is True
    release_insert.set()
    t_qa.join(timeout=3.0)

    exc = qa_box.get("exc")
    assert isinstance(exc, ApiError) and exc.code == "REQUEST_CANCELLED"
    assert hub.list_research_sessions()["sessions"] == []
    _, zip_bytes, _, _ = hub.build_obsidian_vault_zip(scope="all")
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        assert not any("R3_COMMIT_BARRIER_QA" in n for n in zf.namelist())

    # 2. Visual Keyframe Analysis cancelled during INSERT trace before commit
    monkeypatch.undo()
    ffmpeg = media_tool("ffmpeg")
    if ffmpeg is not None:
        mp4 = tmp_path / "vis-barrier.mp4"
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
        imp = provider.import_stream("vis-barrier.mp4", io.BytesIO(raw_mp4), len(raw_mp4))
        monkeypatch.setattr(
            hub,
            "_complete_vision_json",
            lambda *, image_paths, **_kw: (
                {
                    "visual_summary_zh": "R3_VIS_COMMIT_BARRIER",
                    "visual_takeaways_zh": ["包含图表"],
                    "frames": [
                        {
                            "frame_index": i + 1,
                            "frame_kind": "CHART",
                            "has_visual_info": True,
                            "title_zh": "测试图",
                            "visual_detail_zh": "测试细节",
                        }
                        for i in range(len(image_paths))
                    ],
                },
                "ollama",
                "qwen3.5:9b",
            ),
        )

        vis_insert = threading.Event()
        vis_release = threading.Event()
        orig_cw2 = hub._connect_write

        def _traced_vis_connect() -> sqlite3.Connection:
            conn = orig_cw2()

            def _trace(sql: str) -> None:
                if "INSERT INTO video_visual_analyses" in sql:
                    vis_insert.set()
                    vis_release.wait(timeout=3.0)

            conn.set_trace_callback(_trace)
            return conn

        monkeypatch.setattr(hub, "_connect_write", _traced_vis_connect)
        vis_box: dict[str, object] = {}

        def _run_vis() -> None:
            try:
                vis_box["res"] = hub.analyze_video_keyframes(
                    imp.content_id,
                    client_request_id="vis-r3-barrier",
                )
            except Exception as exc2:  # noqa: BLE001
                vis_box["exc"] = exc2

        t_vis = threading.Thread(target=_run_vis)
        t_vis.start()
        assert vis_insert.wait(timeout=5.0)
        vis_cancel = hub.cancel_client_request("vis-r3-barrier")
        assert vis_cancel["cancelled"] is True
        vis_release.set()
        t_vis.join(timeout=5.0)

        vis_exc = vis_box.get("exc")
        assert isinstance(vis_exc, ApiError) and vis_exc.code == "REQUEST_CANCELLED"
        assert hub.get_video_visual_analysis(imp.content_id) is None

    # 3. Late cancel DURING COMMITTING MUST report commit_in_progress=True & already_committed=False;
    #    late cancel AFTER committed MUST report already_committed=True & commit_in_progress=False
    monkeypatch.undo()
    hub._enter_commit_or_raise_cancelled("qa-r4-in-progress", threading.Event(), "cancelled")
    in_prog_cancel = hub.cancel_client_request("qa-r4-in-progress")
    assert in_prog_cancel["cancelled"] is False
    assert in_prog_cancel["already_committed"] is False
    assert in_prog_cancel["commit_in_progress"] is True
    hub._finish_commit("qa-r4-in-progress", succeeded=False)
    hub._end_cancellable_request("qa-r4-in-progress")

    committed_out = hub.ask_research_question(
        {
            "question": "R3_COMMITTED_OK 上午温差是多少？",
            "client_request_id": "qa-r3-committed",
        }
    )
    assert committed_out["session"]["refused"] is False
    late_cancel = hub.cancel_client_request("qa-r3-committed")
    assert late_cancel["cancelled"] is False
    assert late_cancel.get("already_committed") is True
    assert late_cancel.get("commit_in_progress") is False


def test_r3_p1_04_whisper_weight_structural_integrity(tmp_path: Path) -> None:
    import json
    import struct

    from youtube_intel.workspace_intelligence_hub import _validate_whisper_model_dir

    def _dir(name: str) -> Path:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text('{"model_type":"whisper"}', encoding="utf-8")
        return d

    # Valid .npz and valid .safetensors
    ok_npz = _dir("ok_npz")
    with zipfile.ZipFile(ok_npz / "weights.npz", "w") as zf:
        zf.writestr("layer.npy", _make_valid_npy_bytes(shape=(4,), descr="<f4"))
    assert _validate_whisper_model_dir(ok_npz) is True

    ok_st = _dir("ok_st")
    (ok_st / "model.safetensors").write_bytes(_make_valid_safetensors_bytes(shape=(2, 2)))
    assert _validate_whisper_model_dir(ok_st) is True

    # 1. Truncated outer NPZ
    trunc_outer = _dir("trunc_outer")
    (trunc_outer / "weights.npz").write_bytes((ok_npz / "weights.npz").read_bytes()[:-12])
    assert _validate_whisper_model_dir(trunc_outer) is False

    # 2. Truncated NPY member inside valid ZIP (declares shape=(4,) = 16 bytes data, delivers only 12)
    trunc_member = _dir("trunc_member")
    with zipfile.ZipFile(trunc_member / "weights.npz", "w") as zf:
        zf.writestr("layer.npy", _make_valid_npy_bytes(shape=(4,), descr="<f4")[:-4])
    assert _validate_whisper_model_dir(trunc_member) is False

    # 3. Header-only NPY array (no tensor payload bytes) & 6-byte magic-only stub
    header_only = _dir("header_only")
    with zipfile.ZipFile(header_only / "weights.npz", "w") as zf:
        zf.writestr("layer.npy", _make_valid_npy_bytes(shape=(4,), descr="<f4")[:-16])
    assert _validate_whisper_model_dir(header_only) is False

    magic_only = _dir("magic_only")
    with zipfile.ZipFile(magic_only / "weights.npz", "w") as zf:
        zf.writestr("layer.npy", b"\x93NUMPY\x01\x00")
    assert _validate_whisper_model_dir(magic_only) is False

    # 4. Empty safetensors (`{}` or metadata-only with 0 tensors)
    empty_st = _dir("empty_st")
    (empty_st / "model.safetensors").write_bytes(struct.pack("<Q", 2) + b"{}")
    assert _validate_whisper_model_dir(empty_st) is False

    meta_only_st = _dir("meta_only_st")
    meta_hdr = json.dumps({"__metadata__": {"format": "mlx"}}).encode("utf-8")
    (meta_only_st / "model.safetensors").write_bytes(
        struct.pack("<Q", len(meta_hdr)) + meta_hdr
    )
    assert _validate_whisper_model_dir(meta_only_st) is False

    # 5. Safetensors buffer partition checks (Round 4 P1-04):
    #    Valid contiguous 2-tensor buffer passes, gap or overlap MUST be rejected
    ok_2t = _dir("ok_2t")
    hdr_2t = json.dumps(
        {
            "a": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]},
            "b": {"dtype": "F32", "shape": [2], "data_offsets": [8, 16]},
        }
    ).encode("utf-8")
    (ok_2t / "model.safetensors").write_bytes(
        struct.pack("<Q", len(hdr_2t)) + hdr_2t + (b"\x01" * 16)
    )
    assert _validate_whisper_model_dir(ok_2t) is True

    gap_st = _dir("gap_st")
    hdr_gap = json.dumps(
        {
            "a": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]},
            "b": {"dtype": "F32", "shape": [2], "data_offsets": [12, 20]},
        }
    ).encode("utf-8")
    (gap_st / "model.safetensors").write_bytes(
        struct.pack("<Q", len(hdr_gap)) + hdr_gap + (b"\x01" * 20)
    )
    assert _validate_whisper_model_dir(gap_st) is False

    overlap_st = _dir("overlap_st")
    hdr_overlap = json.dumps(
        {
            "a": {"dtype": "F32", "shape": [3], "data_offsets": [0, 12]},
            "b": {"dtype": "F32", "shape": [2], "data_offsets": [8, 16]},
        }
    ).encode("utf-8")
    (overlap_st / "model.safetensors").write_bytes(
        struct.pack("<Q", len(hdr_overlap)) + hdr_overlap + (b"\x01" * 16)
    )
    assert _validate_whisper_model_dir(overlap_st) is False


def test_r3_p1_07_and_p2_04_pinned_https_download_no_proxy_and_single_budgeted_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types
    import urllib.error
    import urllib.request

    from youtube_intel import workspace_intelligence_hub as hub_mod

    env = _build_env(tmp_path, monkeypatch)
    hub = env["hub"]

    # 1. Opener disables ambient proxies and pins redirect target IPs atomically
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:10808")
    opener = hub._build_whisper_https_opener()
    assert not any(
        isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in opener.handlers
    )
    assert [type(h) for h in opener.handle_open.get("https", [])] == [
        hub_mod._PinnedHTTPSHandler
    ]
    assert [type(h) for h in opener.handle_open.get("http", [])] == [
        hub_mod._RejectHttpHandler
    ]

    dns_calls: list[str] = []

    def _fake_dns(url: str) -> tuple[str, int, tuple[str, ...]]:
        dns_calls.append(url)
        return ("cdn-lfs.huggingface.co", 443, ("151.101.1.91",))

    monkeypatch.setattr(hub_mod, "_verify_cloud_endpoint_dns", _fake_dns)
    redir = next(
        h for h in opener.handlers if isinstance(h, hub_mod._StrictHttpsRedirectHandler)
    )
    req0 = urllib.request.Request("https://huggingface.co/m", method="GET")
    next_req = redir.redirect_request(
        req0, None, 302, "Found", {}, "https://cdn-lfs.huggingface.co/weights.npz"
    )
    assert next_req is not None
    assert getattr(next_req, "_pinned_dns_target", None) == (
        "cdn-lfs.huggingface.co",
        443,
        ("151.101.1.91",),
    )

    pinned_handler = next(h for h in opener.handlers if isinstance(h, hub_mod._PinnedHTTPSHandler))
    seen_ips: list[tuple[str, int, tuple[str, ...]]] = []

    def _fake_do_open(
        http_class: object, req: urllib.request.Request, **kwargs: object
    ) -> object:
        conn = http_class("cdn-lfs.huggingface.co", **kwargs)  # type: ignore[operator]
        seen_ips.append((conn.host, conn.port, conn._pinned_ips))
        return object()

    monkeypatch.setattr(pinned_handler, "do_open", _fake_do_open)
    dns_calls.clear()
    pinned_handler.https_open(next_req)
    assert dns_calls == []  # Reused pinned IPs from redirect without a 2nd DNS resolution!
    assert seen_ips == [("cdn-lfs.huggingface.co", 443, ("151.101.1.91",))]

    # Plain HTTP is rejected even without redirect
    with pytest.raises(urllib.error.URLError):
        opener.open(urllib.request.Request("http://huggingface.co/m", method="GET"), timeout=5)

    # 2. Optional huggingface_hub cannot bypass stdlib cumulative byte/file budget
    fake_hf = types.ModuleType("huggingface_hub")
    fake_hf.HfApi = lambda **_kw: (_ for _ in ()).throw(AssertionError("must not call HfApi"))  # type: ignore[attr-defined]
    fake_hf.hf_hub_download = lambda **_kw: (_ for _ in ()).throw(AssertionError("must not call hf_hub_download"))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "huggingface_hub", fake_hf)

    stdlib_called: list[str] = []

    def _fake_stdlib_dl(**kwargs: object) -> None:
        stdlib_called.append(str(kwargs.get("endpoint")))
        raise RuntimeError("CUMULATIVE_BUDGET_REACHED")

    monkeypatch.setattr(hub, "_download_hf_repo_via_urllib", _fake_stdlib_dl)
    with pytest.raises(RuntimeError):
        hub._default_whisper_download(
            "mlx-community/whisper-small-mlx", "small-mlx", "cn_mirror", lambda _p: None
        )
    assert stdlib_called

    # 3. Cross-mirror cumulative byte budget MUST NOT reset when falling back to mirror 2 (Round 4 P2-04)
    import io as _io
    import json as _json

    monkeypatch.undo()
    monkeypatch.setattr(hub_mod, "MAX_WHISPER_TOTAL_BYTES", 242)
    meta_bytes = _json.dumps(
        {
            "siblings": [
                {"rfilename": "config.json"},
                {"rfilename": "weights.npz"},
            ]
        }
    ).encode("utf-8")
    cfg_bytes = b'{"model_type":"whisper"}'
    assert len(cfg_bytes) == 24
    # Mirror 1 sends 24 (config) + 217 (truncated bad npz) = 241 bytes total -> fails validation
    # Mirror 2 sends Content-Length 24 (or 1st chunk) -> crosses cumulative 242 cap and MUST abort!
    total_streamed = {"bytes": 0}
    opened_urls: list[str] = []

    class _FakeResp:
        def __init__(self, url: str, data: bytes) -> None:
            self._url = url
            self._buf = _io.BytesIO(data)
            self.headers: dict[str, str] = {}

        def geturl(self) -> str:
            return self._url

        def read(self, n: int = -1) -> bytes:
            chunk = self._buf.read(n)
            if "/resolve/" in self._url:
                total_streamed["bytes"] += len(chunk)
            return chunk

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

    class _FakeOpener:
        def open(self, req: urllib.request.Request, timeout: float = 30.0) -> _FakeResp:
            del timeout
            url = req.full_url
            opened_urls.append(url)
            if "/api/models/" in url:
                return _FakeResp(url, meta_bytes)
            if url.endswith("/config.json"):
                return _FakeResp(url, cfg_bytes)
            if url.startswith("https://hf-mirror.com"):
                return _FakeResp(url, b"BAD_NPZ_" + (b"x" * (217 - 8)))
            return _FakeResp(url, b"x" * 220)

    monkeypatch.setattr(hub, "_build_whisper_https_opener", lambda: _FakeOpener())
    with pytest.raises(RuntimeError):
        hub._default_whisper_download(
            "mlx-community/whisper-small-mlx", "small-mlx", "auto", lambda _p: None
        )
    # 241/242 bytes spent on Mirror 1 -> remaining < min_valid_repo_bytes -> Mirror 2 reads 0 B!
    assert total_streamed["bytes"] == 241
    assert any("hf-mirror.com" in u for u in opened_urls)
    assert not any("huggingface.co" in u for u in opened_urls)
    assert not list((hub._project_root / ".local-transcription" / "models").glob(".staging-*"))

    # Case B: Mirror 1 spends 100B, Mirror 2 has no Content-Length and tries to stream 500B -> bounded reads cap <= 242+1
    total_streamed["bytes"] = 0
    opened_urls.clear()
    mirror2_max_read_req = {"max": 0}

    class _FakeRespBounded(_FakeResp):
        def read(self, n: int = -1) -> bytes:
            if "huggingface.co" in self._url and "/resolve/" in self._url:
                mirror2_max_read_req["max"] = max(mirror2_max_read_req["max"], n)
            return super().read(n)

    class _FakeOpenerCaseB(_FakeOpener):
        def open(self, req: urllib.request.Request, timeout: float = 30.0) -> _FakeResp:
            del timeout
            url = req.full_url
            opened_urls.append(url)
            if "/api/models/" in url:
                return _FakeRespBounded(url, meta_bytes)
            if url.endswith("/config.json"):
                return _FakeRespBounded(url, cfg_bytes)
            if url.startswith("https://hf-mirror.com"):
                return _FakeRespBounded(url, b"BAD_NPZ_" + (b"x" * (76 - 8)))  # 24+76 = 100B
            return _FakeRespBounded(url, b"x" * 500)

    monkeypatch.setattr(hub, "_build_whisper_https_opener", lambda: _FakeOpenerCaseB())
    with pytest.raises(RuntimeError):
        hub._default_whisper_download(
            "mlx-community/whisper-small-mlx", "small-mlx", "auto", lambda _p: None
        )
    assert any("hf-mirror.com" in u for u in opened_urls)
    assert any("huggingface.co" in u for u in opened_urls)
    assert 0 < mirror2_max_read_req["max"] <= 142
    assert 100 < total_streamed["bytes"] <= 242 + 1
    assert total_streamed["bytes"] == 243
    assert not list((hub._project_root / ".local-transcription" / "models").glob(".staging-*"))

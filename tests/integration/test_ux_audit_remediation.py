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

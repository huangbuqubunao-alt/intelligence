"""Single-snapshot read accelerator for hot Content and Intelligence GET routes.

Preserves 100% payload, error, and fail-closed verification parity with
``LocalApiApplication`` without touching sealed qualification files or holding
persistent SQLite locks between HTTP requests.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
import re
import signal
import sqlite3
import stat
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from http import HTTPStatus
from pathlib import Path, PurePosixPath
from types import FrameType
from typing import TYPE_CHECKING, Any, BinaryIO, cast
from urllib.parse import parse_qs, quote, unquote, urlparse

if TYPE_CHECKING:
    from youtube_intel.config import AppConfig
    from youtube_intel.runtime_composition import LocalSourceRunRuntime

from youtube_intel.backup_restore import BackupRestoreError
from youtube_intel.brief import WeeklyBriefService
from youtube_intel.content_summary_read import (
    AuthoritativeContentSummaryReader,
    ContentSummaryReadRejected,
)
from youtube_intel.domain import (
    AnalysisCompleted,
    JobStatus,
    PipelineStatus,
    ProcessingStage,
)
from youtube_intel.evidence_translation import (
    EvidenceTranslationPresentationService,
    source_matches_target,
)
from youtube_intel.extractive_summary import (
    PROVIDER as EXTRACTIVE_PROVIDER,
)
from youtube_intel.extractive_summary import (
    ExtractiveSummaryService,
)
from youtube_intel.following_tracking import FollowingTrackingService
from youtube_intel.intelligence_read import (
    AuthoritativeIntelligenceReader,
    IntelligenceReadRejected,
    VerifiedIntelligenceRead,
)
from youtube_intel.local_api import (
    MAX_WORKSPACE_AI_BACKUP_BYTES,
    ApiError,
    LocalApiApplication,
    _escape_sql_like,
    _filter_decision_dto,
    _parse_video_evidence_query,
    _parse_videos_query,
    _saved_item_dto,
    _saved_relation_dto,
    _source_dto,
    _source_policy_dto,
    _source_run_dto,
    _timestamp,
    _topic_dto,
    _video_dto,
    serve_loopback,
)
from youtube_intel.model_settings import CredentialStoreError
from youtube_intel.offline_transcription import OfflineError
from youtube_intel.operations import ExitCode
from youtube_intel.orchestration import ScheduleFrequency, next_scheduled_for
from youtube_intel.saved_intelligence import SavedIntelligenceService
from youtube_intel.source_authority import (
    IO_CHUNK_BYTES,
    MAX_MEDIA_BYTES,
    MAX_TEXT_BYTES,
    ManagedMediaError,
    ManagedMediaFile,
    managed_open_error,
    open_managed,
    read_managed,
    resolve_source_range,
    verify_source,
)
from youtube_intel.source_policy import SourcePolicyApplicationService
from youtube_intel.source_run import SourceRunChildState, SourceRunRecord
from youtube_intel.state import (
    ArtifactKind,
    ArtifactRecord,
    AutomationScheduleRecord,
    CurrentLocalSummaryPointer,
    EvidenceLineageKind,
    EvidenceRecord,
    IntegrityConflict,
    JobRecord,
    SavedIntelligenceRecord,
    SourceSubscriptionRecord,
    SQLiteStateRepository,
    VerifiedEvidenceText,
    VerifiedTimedTranscript,
    VideoRecord,
)
from youtube_intel.summary_evidence_authority import LegacySummaryNotCurrentAuthority
from youtube_intel.topic import TopicApplicationService, TopicRead
from youtube_intel.tracked_content_retry import TrackedContentRetryService
from youtube_intel.tracked_retry_context import RetryIntegrity
from youtube_intel.workspace_intelligence_hub import WorkspaceIntelligenceHub
from youtube_intel.youtube_auth_fallback import YouTubeAuthFallbackService

try:
    import resource as _resource
except ImportError:
    _resource = None  # type: ignore[assignment]

_VIDEO_DETAIL_ROUTE = re.compile(r"^/api/v1/videos/([^/]+)$")
_VIDEO_EVIDENCE_ROUTE = re.compile(r"^/api/v1/videos/([^/]+)/evidence$")
_SOURCE_DETAIL_ROUTE = re.compile(r"^/api/v1/sources/([^/]+)$")
_TOPIC_DETAIL_ROUTE = re.compile(r"^/api/v1/topics/([^/]+)$")
_INTEL_DETAIL_ROUTE = re.compile(r"^/api/v1/intelligence/([^/]+)$")
_WS_AI_DISTILL_ROUTE = re.compile(r"^/api/v1/workspace-ai/videos/([^/]+)/distill$")
_WS_AI_TRANSCRIBE_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/videos/([^/]+)/transcribe$"
)
_WS_AI_TRANSCRIBE_STATUS_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/videos/([^/]+)/transcribe-status$"
)
_WS_AI_OBSIDIAN_ROUTE = re.compile(r"^/api/v1/workspace-ai/videos/([^/]+)/obsidian$")
_WS_AI_CURATION_ROUTE = re.compile(r"^/api/v1/workspace-ai/videos/([^/]+)/curation$")
_WS_AI_VISUAL_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/videos/([^/]+)/visual-analysis$"
)
_WS_AI_KEYFRAME_IMG_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/videos/([^/]+)/keyframes/([^/]+)\.jpg$"
)
_LOCAL_MEDIA_ROUTE = re.compile(r"^/api/v1/videos/([^/]+)/media$")
_LOCAL_MEDIA_MIME: dict[str, str] = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".m4v": "video/x-m4v",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
}
_WS_AI_VISUAL_ZIP_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/videos/([^/]+)/visual-pack\.zip$"
)
_WS_AI_QA_PIN_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/research/sessions/([^/]+)/pin$"
)
_WS_AI_QA_DELETE_POST_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/research/sessions/([^/]+)/delete$"
)
_WS_AI_QA_ITEM_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/research/sessions/([^/]+)$"
)
_WS_AI_REQUEST_CANCEL_ROUTE = re.compile(
    r"^/api/v1/workspace-ai/requests/([^/]+)/cancel$"
)
_YT_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_INLINE_HASH_MAX_BYTES = 65_536
_INLINE_DIGEST_MEMO_LOCK = threading.Lock()
_INLINE_DIGEST_MEMO: dict[tuple[object, ...], bytes] = {}


def _media_fast_token(path: Path) -> tuple[object, ...] | None:
    try:
        st = os.stat(path)
        with path.open("rb") as handle:
            head = handle.read(65_536)
            if st.st_size > 65_536:
                handle.seek(max(0, st.st_size - 65_536))
                tail = handle.read(65_536)
            else:
                tail = b""
        return (
            st.st_dev,
            st.st_ino,
            st.st_size,
            st.st_mtime_ns,
            st.st_ctime_ns,
            hashlib.sha256(head + tail).digest(),
        )
    except OSError:
        return None


def _sqlite_state_token(db_path: object) -> tuple[object, ...] | None:
    if not isinstance(db_path, Path):
        return None
    try:
        db_st = os.stat(db_path)
        with db_path.open("rb") as db_file:
            db_file.seek(24)
            header_24_40 = db_file.read(16)
    except OSError:
        return None
    wal_path = Path(f"{db_path}-wal")
    wal_token: tuple[object, ...] = ()
    try:
        wal_st = os.stat(wal_path)
        if wal_st.st_size > 0:
            with wal_path.open("rb") as wal_file:
                wal_head = wal_file.read(32)
                if wal_st.st_size > 64:
                    wal_file.seek(wal_st.st_size - 64)
                else:
                    wal_file.seek(0)
                wal_tail = wal_file.read(64)
            wal_token = (
                wal_st.st_dev,
                wal_st.st_ino,
                wal_st.st_size,
                wal_st.st_mtime_ns,
                wal_head,
                wal_tail,
            )
    except OSError:
        wal_token = ()
    journal_exists = os.path.exists(f"{db_path}-journal")
    return (
        db_st.st_dev,
        db_st.st_ino,
        db_st.st_size,
        db_st.st_mtime_ns,
        header_24_40,
        wal_token,
        journal_exists,
    )


def _data_root_token(data_root: Path | None) -> tuple[object, ...]:
    if data_root is None or data_root.is_symlink() or not data_root.is_dir():
        return ("__SYMLINK_ROOT__",) if (data_root is not None and data_root.is_symlink()) else ()
    entries: list[tuple[object, ...]] = []
    root_str = str(data_root)
    dir_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    file_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )

    def _walk_fd(cur_fd: int, prefix: str) -> None:
        names = sorted(os.listdir(cur_fd))
        for fname in names:
            rel_path = f"{prefix}/{fname}"
            try:
                st = os.stat(fname, dir_fd=cur_fd, follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    entries.append(
                        (
                            rel_path,
                            "SYMLINK",
                            st.st_dev,
                            st.st_ino,
                            st.st_mtime_ns,
                        )
                    )
                    continue
                if stat.S_ISDIR(st.st_mode):
                    child_fd = os.open(fname, dir_flags, dir_fd=cur_fd)
                    try:
                        _walk_fd(child_fd, rel_path)
                    finally:
                        os.close(child_fd)
                    continue
                if stat.S_ISREG(st.st_mode) and st.st_size <= _INLINE_HASH_MAX_BYTES:
                    fpath = f"{root_str}{rel_path}"
                    stat_key = (
                        fpath,
                        st.st_dev,
                        st.st_ino,
                        st.st_size,
                        st.st_mtime_ns,
                        st.st_ctime_ns,
                    )
                    with _INLINE_DIGEST_MEMO_LOCK:
                        digest = _INLINE_DIGEST_MEMO.get(stat_key)
                    if digest is None:
                        file_fd = os.open(fname, file_flags, dir_fd=cur_fd)
                        try:
                            f_st1 = os.fstat(file_fd)
                            if not stat.S_ISREG(f_st1.st_mode) or f_st1.st_size > _INLINE_HASH_MAX_BYTES:
                                entries.append((rel_path, None))
                                continue
                            chunks: list[bytes] = []
                            total = 0
                            while chunk := os.read(file_fd, 65536):
                                total += len(chunk)
                                if total > _INLINE_HASH_MAX_BYTES:
                                    break
                                chunks.append(chunk)
                            f_st2 = os.fstat(file_fd)
                            if (
                                total > _INLINE_HASH_MAX_BYTES
                                or (f_st1.st_ino, f_st1.st_size, f_st1.st_mtime_ns)
                                != (f_st2.st_ino, f_st2.st_size, f_st2.st_mtime_ns)
                                or total != f_st1.st_size
                            ):
                                entries.append((rel_path, None))
                                continue
                            digest = hashlib.sha256(b"".join(chunks)).digest()
                        finally:
                            os.close(file_fd)
                        with _INLINE_DIGEST_MEMO_LOCK:
                            if len(_INLINE_DIGEST_MEMO) > 4096:
                                _INLINE_DIGEST_MEMO.clear()
                            _INLINE_DIGEST_MEMO[stat_key] = digest
                    entries.append(
                        (
                            rel_path,
                            st.st_dev,
                            st.st_ino,
                            st.st_size,
                            digest,
                        )
                    )
                else:
                    entries.append(
                        (
                            rel_path,
                            st.st_dev,
                            st.st_ino,
                            st.st_size,
                            st.st_mtime_ns,
                            st.st_ctime_ns,
                        )
                    )
            except OSError:
                entries.append((rel_path, None))

    try:
        root_fd = os.open(data_root, dir_flags)
    except OSError:
        return (("__UNOPENABLE__",),)
    try:
        _walk_fd(root_fd, "")
    finally:
        os.close(root_fd)
    return tuple(entries)


class _PinnedSnapshotConnection:
    """Non-closing wrapper over a caller-owned read-snapshot ``sqlite3.Connection``."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def __enter__(self) -> _PinnedSnapshotConnection:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def close(self) -> None:
        return None

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql.strip().upper() == "BEGIN" and self._connection.in_transaction:
            return self._connection.cursor()
        return self._connection.execute(sql, *args)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)


class _SnapshotReadRepository:
    """Read-only repository view executing within a single SQLite read snapshot."""

    def __init__(
        self,
        repository: SQLiteStateRepository,
        connection: sqlite3.Connection,
        *,
        videos_by_id: dict[str, VideoRecord] | None = None,
        verified_source_fn: Callable[[str], dict[str, Any] | None] | None = None,
    ) -> None:
        self._repository = repository
        self._connection = connection
        self._pinned = _PinnedSnapshotConnection(connection)
        self._verified_source_fn = verified_source_fn
        self._user_version: int | None = None
        self._videos: dict[str, VideoRecord | None] = (
            {} if videos_by_id is None else dict(videos_by_id)
        )
        self._artifacts: dict[str, ArtifactRecord | None] = {}
        self._evidence: dict[str, EvidenceRecord | None] = {}
        self._timed: dict[str, VerifiedTimedTranscript | None] = {}
        self._verified_text: dict[str, VerifiedEvidenceText | None] = {}
        self._source_hashes: dict[str, str | None] = {}

    def _connect(self, *, read_only: bool = False) -> sqlite3.Connection:  # noqa: ARG002
        return cast(sqlite3.Connection, self._pinned)

    def _schema_user_version(self) -> int:
        if self._user_version is None:
            row = self._connection.execute("PRAGMA user_version").fetchone()
            self._user_version = 0 if row is None else int(row[0])
        return self._user_version

    def bind_source_storage(self, data_root: Path) -> None:
        self._repository.bind_source_storage(data_root)

    def get_video(self, video_id: str) -> VideoRecord | None:
        if video_id in self._videos:
            return self._videos[video_id]
        row = self._connection.execute(
            "SELECT * FROM videos WHERE video_id = :video_id",
            {"video_id": video_id},
        ).fetchone()
        record = None if row is None else self._repository._video_from_row(row)
        self._videos[video_id] = record
        return record

    def get_artifact(self, artifact_id: str) -> ArtifactRecord | None:
        if artifact_id in self._artifacts:
            return self._artifacts[artifact_id]
        row = self._connection.execute(
            "SELECT * FROM artifacts WHERE artifact_id = :artifact_id",
            {"artifact_id": artifact_id},
        ).fetchone()
        record = None if row is None else self._repository._artifact_from_row(row)
        self._artifacts[artifact_id] = record
        return record

    def latest_artifact(
        self, video_id: str, kind: ArtifactKind
    ) -> ArtifactRecord | None:
        row = self._connection.execute(
            "SELECT * FROM artifacts WHERE video_id = :video_id AND kind = :kind "
            "AND deleted_at IS NULL ORDER BY created_at DESC, artifact_id DESC LIMIT 1",
            {"video_id": video_id, "kind": kind.value},
        ).fetchone()
        if row is None:
            return None
        record = self._repository._artifact_from_row(row)
        self._artifacts[record.artifact_id] = record
        return record

    def get_evidence(self, evidence_id: str) -> EvidenceRecord | None:
        if evidence_id in self._evidence:
            return self._evidence[evidence_id]
        row = self._connection.execute(
            "SELECT * FROM evidence WHERE evidence_id = :evidence_id",
            {"evidence_id": evidence_id},
        ).fetchone()
        record = None if row is None else self._repository._evidence_from_row(row)
        self._evidence[evidence_id] = record
        return record

    def list_evidence_for_presentation(self, video_id: str) -> tuple[str, ...]:
        promoted = self._repository._evidence_ids_for_lineages_in_snapshot(
            self._connection,
            video_id,
            lineage_kinds=(EvidenceLineageKind.EXTRACTION,),
        )
        canonical = self._repository._evidence_ids_for_lineages_in_snapshot(
            self._connection,
            video_id,
            lineage_kinds=(EvidenceLineageKind.ORIGINAL_TRANSCRIPT,),
        )
        return promoted + canonical

    def get_verified_timed_transcript(
        self, *, video_id: str
    ) -> VerifiedTimedTranscript | None:
        if (
            not isinstance(video_id, str)
            or not video_id.strip()
            or video_id != video_id.strip()
            or len(video_id) > 512
        ):
            raise ValueError("video identity is invalid")
        if video_id not in self._timed:
            self._timed[video_id] = (
                self._repository._get_verified_timed_transcript_in_transaction(
                    self._connection, video_id
                )
            )
        return self._timed[video_id]

    def _resolve_verified_evidence_text_in_transaction(
        self, connection: sqlite3.Connection, evidence_id: str
    ) -> VerifiedEvidenceText | None:
        if evidence_id in self._verified_text:
            return self._verified_text[evidence_id]
        ev = self.get_evidence(evidence_id)
        if ev is None:
            self._verified_text[evidence_id] = None
            return None
        vid = self.get_video(ev.video_id)
        u_ver = self._schema_user_version()
        if u_ver >= 32:
            if getattr(ev, "locator_type", None) == "TEXT_RANGE" or ev.start_ms is None:
                src_range = resolve_source_range(
                    cast(SQLiteStateRepository, self), connection, evidence_id
                )
                if src_range is not None:
                    self._verified_text[evidence_id] = src_range
                    return src_range
            if vid is not None and vid.provider in {"LOCAL", "BILIBILI"}:
                if getattr(ev, "locator_type", None) != "TIMED_MEDIA":
                    self._verified_text[evidence_id] = None
                    return None
                verified_src = (
                    self._verified_source_fn(vid.video_id)
                    if self._verified_source_fn is not None
                    else verify_source(
                        cast(SQLiteStateRepository, self), connection, vid.video_id
                    )
                )
                if verified_src is None:
                    self._verified_text[evidence_id] = None
                    return None
        row = connection.execute(
            "SELECT e.evidence_id, e.video_id, e.artifact_id, e.start_ms, e.end_ms, e.availability, "
            "a.kind, a.deleted_at, a.video_id AS artifact_video_id, b.timed_transcript_id, "
            "b.start_cue_index, b.end_cue_index, b.excerpt, b.excerpt_hash, b.timed_transcript_hash, "
            "t.video_id AS timed_video_id, t.canonical_artifact_id, t.timed_transcript_hash AS actual_timed_hash "
            "FROM evidence e "
            "JOIN artifacts a ON a.artifact_id = e.artifact_id "
            "JOIN evidence_text_bindings b ON b.evidence_id = e.evidence_id "
            "JOIN timed_transcripts t ON t.timed_transcript_id = b.timed_transcript_id "
            "WHERE e.evidence_id = ?",
            (evidence_id,),
        ).fetchone()
        if row is None:
            self._verified_text[evidence_id] = None
            return None
        cues = connection.execute(
            "SELECT cue_index, start_ms, end_ms, cue_text, cue_text_hash "
            "FROM timed_transcript_cues "
            "WHERE timed_transcript_id = ? AND cue_index >= ? AND cue_index < ? "
            "ORDER BY cue_index ASC",
            (row["timed_transcript_id"], row["start_cue_index"], row["end_cue_index"]),
        ).fetchall()
        verified = self._repository._verified_evidence_text_from_rows(row, cues)
        if verified is not None and u_ver >= 32:
            if verified.video_id not in self._source_hashes:
                src_hash_row = connection.execute(
                    "SELECT source_hash FROM content_source_snapshots WHERE content_id=?",
                    (verified.video_id,),
                ).fetchone()
                self._source_hashes[verified.video_id] = (
                    None if src_hash_row is None else str(src_hash_row[0])
                )
            src_hash = self._source_hashes[verified.video_id]
            if src_hash is not None:
                verified = replace(verified, source_content_hash=src_hash)
        self._verified_text[evidence_id] = verified
        return verified

    def resolve_verified_evidence_text(
        self, evidence_id: str
    ) -> VerifiedEvidenceText | None:
        return self._resolve_verified_evidence_text_in_transaction(
            self._connection, evidence_id
        )

    def __getattr__(self, name: str) -> Any:
        if name in self._repository.__dict__:
            return self._repository.__dict__[name]
        for base in type(self._repository).__mro__:
            if name in base.__dict__:
                raw_desc = base.__dict__[name]
                if isinstance(raw_desc, (staticmethod, classmethod)):
                    return getattr(self._repository, name)
                if hasattr(raw_desc, "__get__"):
                    return raw_desc.__get__(self, type(self))
                return raw_desc
        return getattr(self._repository, name)


class _MemoizedSnapshotIntelligenceReader(AuthoritativeIntelligenceReader):
    """Per-snapshot memoized wrapper over ``AuthoritativeIntelligenceReader``."""

    def __init__(self, repository: SQLiteStateRepository) -> None:
        super().__init__(repository)
        self._memo: dict[str, VerifiedIntelligenceRead | IntelligenceReadRejected] = {}

    def read_current(self, intelligence_id: str) -> VerifiedIntelligenceRead:
        if intelligence_id in self._memo:
            cached = self._memo[intelligence_id]
            if isinstance(cached, IntelligenceReadRejected):
                raise cached
            return cached
        try:
            verified = super().read_current(intelligence_id)
        except IntelligenceReadRejected as error:
            self._memo[intelligence_id] = error
            raise
        self._memo[intelligence_id] = verified
        return verified


class _RequestSnapshotContext:
    """Per-request read projection context sharing one SQLite snapshot."""

    def __init__(
        self,
        inner: LocalApiApplication,
        connection: sqlite3.Connection,
        *,
        videos_by_id: dict[str, VideoRecord] | None = None,
        verified_source_memo: dict[tuple[object, ...], dict[str, Any] | None] | None = None,
        memo_lock: threading.Lock | None = None,
        note_projection_memo: dict[tuple[object, ...], str] | None = None,
        note_memo_token: tuple[object, ...] | None = None,
    ) -> None:
        self.inner = inner
        self.repo = inner._repository
        self.conn = connection
        self._verified_source_memo = (
            {} if verified_source_memo is None else verified_source_memo
        )
        self._memo_lock = memo_lock
        self._note_projection_memo = note_projection_memo
        self._note_memo_token = note_memo_token
        self.snap_repo = _SnapshotReadRepository(
            self.repo,
            connection,
            videos_by_id=videos_by_id,
            verified_source_fn=self.verified_source,
        )
        self._sources: tuple[SourceSubscriptionRecord, ...] | None = None
        self._sources_by_id: dict[str, SourceSubscriptionRecord] | None = None
        self._runs: tuple[SourceRunRecord, ...] | None = None
        self._runs_by_source: dict[str, list[SourceRunRecord]] | None = None
        self._yt_retry_sources: dict[str, tuple[SourceSubscriptionRecord, ...]] | None = None
        self._local_pointers: dict[str, CurrentLocalSummaryPointer] | None = None
        self._notes: dict[str, dict[str, object]] = {}
        self._jobs_loaded = False
        self._newest_any_job: dict[str, JobRecord] = {}
        self._newest_transcript_job: dict[str, JobRecord] = {}
        self._retry_video_ids: set[str] | None = None
        self._snap_retry_service: TrackedContentRetryService | None = None
        self._intel_reader: _MemoizedSnapshotIntelligenceReader | None = None
        self._intel_projections: dict[str, dict[str, object]] = {}
        self._snap_translation_service: EvidenceTranslationPresentationService | None = None
        self._snap_topic_service: TopicApplicationService | None = None
        self._snap_tracking_service: FollowingTrackingService | None = None
        self._snap_policy_service: SourcePolicyApplicationService | None = None
        self._snap_saved_service: SavedIntelligenceService | None = None
        self._snap_weekly_service: WeeklyBriefService | None = None
        self._target_language: str | None = None

    def sources(self) -> tuple[SourceSubscriptionRecord, ...]:
        if self._sources is None:
            self._sources = tuple(
                self.repo._source_from_row(row)
                for row in self.conn.execute(
                    "SELECT * FROM source_subscriptions ORDER BY created_at DESC, source_id"
                )
            )
        return self._sources

    def yt_retry_sources_by_video(
        self,
    ) -> dict[str, tuple[SourceSubscriptionRecord, ...]]:
        if self._yt_retry_sources is None:
            grouped: dict[str, list[SourceSubscriptionRecord]] = {}
            for source in self.sources():
                if (
                    source.enabled
                    and source.source_type.value == "VIDEO_URL"
                    and source.video_id is not None
                ):
                    grouped.setdefault(source.video_id, []).append(source)
            self._yt_retry_sources = {k: tuple(v) for k, v in grouped.items()}
        return self._yt_retry_sources

    def runs_by_source(self) -> dict[str, list[SourceRunRecord]]:
        if self._runs_by_source is None:
            grouped: dict[str, list[SourceRunRecord]] = {}
            rows = self.conn.execute(
                "SELECT * FROM source_runs ORDER BY created_at ASC, run_id ASC"
            )
            for row in rows:
                run = self.repo._source_run_from_row(row)
                grouped.setdefault(run.source_id, []).append(run)
            self._runs_by_source = grouped
        return self._runs_by_source

    def local_summary_pointer(self, video_id: str) -> CurrentLocalSummaryPointer | None:
        if self._local_pointers is None:
            pointers: dict[str, CurrentLocalSummaryPointer] = {}
            for row in self.conn.execute(
                "SELECT video_id, analysis_artifact_id, output_language "
                "FROM current_content_summaries WHERE analysis_artifact_id IS NOT NULL"
            ):
                pointers[str(row["video_id"])] = CurrentLocalSummaryPointer(
                    artifact_id=str(row["analysis_artifact_id"]),
                    output_language=str(row["output_language"]),
                )
            self._local_pointers = pointers
        return self._local_pointers.get(video_id)

    def latest_content_job(self, video_id: str) -> JobRecord | None:
        if not self._jobs_loaded:
            for row in self.conn.execute(
                "SELECT * FROM jobs WHERE job_type = 'VIDEO_STAGE' AND video_id IS NOT NULL "
                "ORDER BY updated_at DESC, CASE WHEN status = 'SUCCEEDED' THEN 1 ELSE 0 END, job_id DESC"
            ):
                vid = str(row["video_id"])
                if vid not in self._newest_any_job:
                    self._newest_any_job[vid] = self.repo._job_from_row(row)
                if (
                    row["target_stage"] == ProcessingStage.TRANSCRIPT.value
                    and vid not in self._newest_transcript_job
                ):
                    self._newest_transcript_job[vid] = self.repo._job_from_row(row)
            self._jobs_loaded = True
        job = self._newest_any_job.get(video_id)
        if (
            job is not None
            and job.status is JobStatus.SUCCEEDED
            and job.target_stage is ProcessingStage.METADATA
        ):
            caption = self._newest_transcript_job.get(video_id)
            if caption is not None and caption.status is not JobStatus.SUCCEEDED:
                return caption
        return job

    def note_projection(self, video_id: str) -> dict[str, object]:
        if video_id in self._notes:
            return self._notes[video_id]
        projected = self._compute_note_projection(video_id)
        self._notes[video_id] = projected
        return projected

    def _compute_note_projection(self, video_id: str) -> dict[str, object]:
        local_pointer = self.local_summary_pointer(video_id)
        analysis_reader = self.inner._analysis_reader
        snap_repo_typed = cast(SQLiteStateRepository, self.snap_repo)
        extractive_memo_key: tuple[object, ...] | None = None
        if local_pointer is not None:
            artifact = self.snap_repo.get_artifact(local_pointer.artifact_id)
            if (
                artifact is not None
                and artifact.provider == EXTRACTIVE_PROVIDER
                and self.inner._data_root is not None
            ):
                if (
                    self._note_projection_memo is not None
                    and self._note_memo_token is not None
                ):
                    extractive_memo_key = (
                        self._note_memo_token,
                        video_id,
                        local_pointer.artifact_id,
                        local_pointer.output_language,
                    )
                    if self._memo_lock is not None:
                        with self._memo_lock:
                            cached_note = self._note_projection_memo.get(
                                extractive_memo_key
                            )
                    else:
                        cached_note = self._note_projection_memo.get(
                            extractive_memo_key
                        )
                    if cached_note is not None:
                        return cast(dict[str, object], json.loads(cached_note))
                analysis_reader = ExtractiveSummaryService(
                    snap_repo_typed, self.inner._data_root
                ).read
            if analysis_reader is None:
                return {
                    "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
                    "v2": {"status": "UNAVAILABLE", "code": "CURRENT_SUMMARY_INVALID"},
                }
            try:
                outcome = analysis_reader(video_id, local_pointer.artifact_id)
            except LegacySummaryNotCurrentAuthority:
                return {
                    "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
                    "v2": {
                        "status": "UNAVAILABLE",
                        "code": "CURRENT_SUMMARY_LEGACY_REGENERATION_REQUIRED",
                    },
                }
            except (ValueError, OSError):
                outcome = None
            if not isinstance(outcome, AnalysisCompleted):
                return {
                    "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
                    "v2": {"status": "UNAVAILABLE", "code": "CURRENT_SUMMARY_INVALID"},
                }
            result = outcome.result
            summary_language = local_pointer.output_language
            content = self.snap_repo.get_video(video_id)
            if result.provider == EXTRACTIVE_PROVIDER:
                summary_language = (
                    "und" if content is None else content.default_language or "und"
                )
            verified_refs = (
                {
                    item.evidence_id: self.snap_repo.resolve_verified_evidence_text(
                        item.evidence_id
                    )
                    for item in result.evidence
                }
                if content is not None and content.provider in {"LOCAL", "BILIBILI"}
                else {}
            )
            timed_points: list[dict[str, object]] = []
            for point in result.core_points:
                spans = [
                    verified_refs[eid]
                    for eid in point.evidence_ids
                    if verified_refs.get(eid) is not None
                ]
                if spans and all(
                    span is not None
                    and span.video_id == video_id
                    and span.start_ms is not None
                    and span.end_ms is not None
                    for span in spans
                ):
                    timed_points.append(
                        {
                            "text": point.text,
                            "start_seconds": min(
                                span.start_ms
                                for span in spans
                                if span is not None and span.start_ms is not None
                            )
                            / 1000,
                            "end_seconds": max(
                                span.end_ms
                                for span in spans
                                if span is not None and span.end_ms is not None
                            )
                            / 1000,
                            "evidence_ids": list(point.evidence_ids),
                        }
                    )
            projected_note: dict[str, object] = {
                "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
                "v2": {
                    "status": "AVAILABLE",
                    "note_identity": f"analysis/{result.request_hash}/structured",
                    "result_identity": result.request_hash,
                    "language": summary_language,
                    "summary": result.one_sentence_summary,
                    "method": (
                        "SOURCE_EXCERPTS"
                        if result.provider == EXTRACTIVE_PROVIDER
                        else "MODEL_SUMMARY"
                    ),
                    "core_points": [point.text for point in result.core_points],
                    "timestamped_key_points": timed_points,
                    "evidence_references": [
                        {
                            "evidence_id": item.evidence_id,
                            "source": item.source.value,
                            "excerpt": item.excerpt,
                            "start_seconds": (
                                None
                                if (ref := verified_refs.get(item.evidence_id)) is None
                                or ref.start_ms is None
                                else ref.start_ms / 1000
                            ),
                            "end_seconds": (
                                None
                                if ref is None or ref.end_ms is None
                                else ref.end_ms / 1000
                            ),
                        }
                        for item in result.evidence
                    ],
                },
            }
            if (
                extractive_memo_key is not None
                and self._note_projection_memo is not None
            ):
                serialized_note = json.dumps(projected_note, ensure_ascii=False)
                if self._memo_lock is not None:
                    with self._memo_lock:
                        if len(self._note_projection_memo) > 2048:
                            self._note_projection_memo.clear()
                        self._note_projection_memo[extractive_memo_key] = serialized_note
                else:
                    if len(self._note_projection_memo) > 2048:
                        self._note_projection_memo.clear()
                    self._note_projection_memo[extractive_memo_key] = serialized_note
            return projected_note
        try:
            current = AuthoritativeContentSummaryReader(snap_repo_typed).read_current(
                video_id
            )
        except ContentSummaryReadRejected as error:
            return {
                "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
                "v2": {"status": "UNAVAILABLE", "code": error.code},
            }
        note = current.note
        summary = next(
            (
                section.entries[0].text
                for section in note.sections
                if section.kind.value == "SUMMARY" and section.entries
            ),
            None,
        )
        core_point_entries = next(
            (
                tuple(section.entries)
                for section in note.sections
                if section.kind.value == "CORE_POINTS"
            ),
            (),
        )
        core_points = [entry.text for entry in core_point_entries]
        references_by_id = {
            reference.evidence_id: reference for reference in note.evidence_references
        }
        timestamped_key_points: list[dict[str, object]] = []
        for entry in core_point_entries:
            timed = [
                references_by_id[evidence_id]
                for evidence_id in entry.evidence_ids
                if evidence_id in references_by_id
                and references_by_id[evidence_id].start_seconds is not None
            ]
            if not timed:
                continue
            start_seconds = min(
                float(reference.start_seconds)
                for reference in timed
                if reference.start_seconds is not None
            )
            end_seconds = max(
                float(
                    reference.end_seconds
                    if reference.end_seconds is not None
                    else reference.start_seconds
                )
                for reference in timed
                if reference.start_seconds is not None
            )
            timestamped_key_points.append(
                {
                    "text": entry.text,
                    "start_seconds": start_seconds,
                    "end_seconds": end_seconds,
                    "evidence_ids": [
                        reference.evidence_id
                        for reference in sorted(
                            timed,
                            key=lambda item: (
                                float(item.start_seconds or 0),
                                item.evidence_id,
                            ),
                        )
                    ],
                }
            )
        return {
            "v1": {"status": "UNAVAILABLE", "code": "NOTE_REF_NOT_PERSISTED"},
            "v2": {
                "status": "AVAILABLE",
                "note_identity": note.identity,
                "result_identity": current.result_identity,
                "language": note.language,
                "summary": summary,
                "core_points": core_points,
                "timestamped_key_points": timestamped_key_points,
                "evidence_references": [
                    {
                        "evidence_id": reference.evidence_id,
                        "source": reference.source,
                        "excerpt": reference.excerpt,
                        "start_seconds": reference.start_seconds,
                        "end_seconds": reference.end_seconds,
                    }
                    for reference in note.evidence_references
                ],
            },
        }

    def manual_content_source(self, video_id: str) -> str | None:
        video = self.snap_repo.get_video(video_id)
        note = self.note_projection(video_id).get("v2")
        if video is not None and video.provider == "LOCAL":
            snapshot = self.verified_source(video_id)
            if (
                snapshot is None
                or snapshot.get("status") != "READY"
                or self.local_summary_pointer(video_id) is None
            ):
                return None
            target_source_id = snapshot.get("source_id")
            for source in self.sources():
                if (
                    source.provider != "LOCAL"
                    or source.source_id != target_source_id
                ):
                    continue
                if snapshot.get("media_kind") == "TEXT":
                    if (
                        self.repo._manual_local_text_context_hash(
                            self.conn, source.source_id, video_id
                        )
                        is not None
                    ):
                        return source.source_id
                elif (
                    self.repo._manual_local_timed_context_hash(
                        self.conn, source.source_id, video_id
                    )
                    is not None
                ):
                    return source.source_id
            return None
        if (
            video is None
            or video.provider != "YOUTUBE"
            or not isinstance(note, dict)
            or note.get("status") != "AVAILABLE"
        ):
            return None
        if self.snap_repo.get_verified_timed_transcript(video_id=video_id) is None:
            return None
        row = self.conn.execute(
            "SELECT s.source_id FROM source_subscriptions AS s "
            "JOIN source_video_links AS l ON l.source_id = s.source_id "
            "WHERE l.video_id = ? ORDER BY s.created_at DESC, s.source_id LIMIT 1",
            (video_id,),
        ).fetchone()
        return None if row is None else str(row[0])

    def tracked_retry_status(self, video: VideoRecord) -> dict[str, object]:
        assert self.inner._tracked_content_retry is not None
        if self._retry_video_ids is None:
            self._retry_video_ids = {
                str(row[0])
                for row in self.conn.execute(
                    "SELECT DISTINCT video_id FROM tracked_content_retry_requests"
                )
            }
        if video.video_id not in self._retry_video_ids:
            if video.pipeline_status is not PipelineStatus.METADATA_READY:
                return {
                    "request": None,
                    "retry_allowed": False,
                    "expected_job_id": None,
                }
            latest_job = self.latest_content_job(video.video_id)
            if (
                latest_job is None
                or latest_job.status is not JobStatus.FAILED_FINAL
                or latest_job.target_stage is not ProcessingStage.TRANSCRIPT
            ):
                return {
                    "request": None,
                    "retry_allowed": False,
                    "expected_job_id": None,
                }
        if self._snap_retry_service is None:
            orig_retry = self.inner._tracked_content_retry
            self._snap_retry_service = TrackedContentRetryService(
                cast(SQLiteStateRepository, self.snap_repo),
                orig_retry.data_root,
                adapter_factory=orig_retry.adapter_factory,
                language_preferences=orig_retry.languages,
                metadata_for_video=orig_retry.metadata_for_video,
                now=orig_retry.now,
            )
        try:
            return self._snap_retry_service.status(video.video_id)
        except (RetryIntegrity, ValueError, OSError, sqlite3.Error):
            return {
                "request": None,
                "retry_allowed": False,
                "expected_job_id": None,
                "error_code": "RETRY_INTEGRITY_INVALID",
            }

    def video_dto_with_deep_analysis(
        self,
        video: VideoRecord,
        *,
        shared_da_status: tuple[str, str | None] | None = None,
    ) -> dict[str, object]:
        if self.inner._deep_analysis_service is None:
            projection = _video_dto(
                video,
                deep_analysis_status="UNAVAILABLE",
                deep_analysis_reason="Deep Analysis is unavailable.",
            )
        elif shared_da_status is not None:
            projection = _video_dto(
                video,
                deep_analysis_status=shared_da_status[0],
                deep_analysis_reason=shared_da_status[1],
            )
        else:
            da = self.inner._deep_analysis_service.status(content_id=video.video_id)
            projection = _video_dto(
                video,
                deep_analysis_status=da.availability.value,
                deep_analysis_reason=da.reason,
            )
        if video.provider in {"LOCAL", "BILIBILI"}:
            source = self.verified_source(video.video_id)
            if source is None:
                projection["processing_status"] = "SOURCE_UNAVAILABLE"
            else:
                projection.update(
                    {
                        "processing_status": source["status"],
                        "filename": source["filename"],
                        "media_kind": source["media_kind"],
                        "format": source["format"],
                        "imported_at": source["imported_at"],
                        "source_language": source["language"],
                        "duration_seconds": source["duration_seconds"],
                    }
                )
                if video.provider == "BILIBILI" and self.inner._data_root is not None:
                    artifact = self.snap_repo.get_artifact(
                        str(source["snapshot_artifact_id"])
                    )
                    if artifact is not None:
                        metadata = json.loads(
                            read_managed(
                                self.inner._data_root,
                                artifact.relative_path,
                                maximum=256 * 1024,
                            )
                        )
                        projection.update(
                            source_url=metadata["canonical_url"],
                            channel_name=metadata["uploader_name"],
                            uploader_id=metadata["uploader_id"],
                            published_at=metadata["published_at"],
                        )
        if (
            video.provider == "LOCAL"
            and self.inner._transcription_jobs is not None
            and projection.get("media_kind") in {"AUDIO", "VIDEO"}
            and projection.get("processing_status") != "SOURCE_UNAVAILABLE"
        ):
            tx_job_row = self.conn.execute(
                "SELECT status, last_error_code FROM jobs WHERE video_id=? "
                "AND pipeline_version LIKE 'offline-transcription:%' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (video.video_id,),
            ).fetchone()
            if tx_job_row is not None and str(tx_job_row["status"]) in {
                "PENDING",
                "RUNNING",
                "RETRY_PENDING",
            }:
                try:
                    state = self.inner._transcription_jobs.status(video.video_id)[
                        "status"
                    ]
                    if state in {"RUNNING", "FAILED", "INTERRUPTED"}:
                        projection["processing_status"] = (
                            "TRANSCRIPTION_FAILED" if state == "FAILED" else state
                        )
                except OfflineError:
                    projection["processing_status"] = "SOURCE_UNAVAILABLE"
            elif projection.get("processing_status") == "READY":
                if self.local_summary_pointer(video.video_id) is None:
                    projection["processing_status"] = "INTERRUPTED"
            elif tx_job_row is not None and str(tx_job_row["status"]) == "FAILED_FINAL":
                projection["processing_status"] = (
                    "INTERRUPTED"
                    if tx_job_row["last_error_code"] == "INTERRUPTED"
                    else "TRANSCRIPTION_FAILED"
                )
        if video.provider == "YOUTUBE":
            retry_sources = self.yt_retry_sources_by_video().get(video.video_id, ())
            if retry_sources:
                projection["source_id"] = retry_sources[0].source_id
                if retry_sources[0].last_error_code:
                    projection["import_error_code"] = retry_sources[0].last_error_code
                if retry_sources[0].last_error_message:
                    projection["import_error_message"] = retry_sources[0].last_error_message
            job = self.latest_content_job(video.video_id)
            projection["processing_job"] = (
                None
                if job is None
                else {
                    "status": job.status.value,
                    "stage": (
                        job.target_stage.value if job.target_stage is not None else None
                    ),
                    "retry_at": _timestamp(job.available_at),
                    "error_code": job.last_error_code,
                }
            )
            projection["retry_allowed"] = not (
                job is not None
                and job.status.value == "FAILED_FINAL"
                and job.last_error_code
                in {"CAPABILITY_UNAVAILABLE", "TRUST_INTEGRITY_INVALID"}
            )
            has_local_summary = self.local_summary_pointer(video.video_id) is not None
            if job is not None and job.status.value in {
                "PENDING",
                "RUNNING",
                "RETRY_PENDING",
                "FAILED_FINAL",
            }:
                projection["processing_status"] = (
                    ("RETRY_REQUIRED" if retry_sources else "RETRY_PENDING")
                    if job.status.value == "RETRY_PENDING"
                    else "FAILED"
                    if job.status.value == "FAILED_FINAL"
                    else "READING_CAPTIONS"
                    if job.target_stage is not None
                    and job.target_stage.value == "TRANSCRIPT"
                    else "FETCHING"
                )
            elif has_local_summary:
                summary = self.note_projection(video.video_id).get("v2")
                projection["processing_status"] = (
                    "ORGANIZED"
                    if isinstance(summary, dict) and summary.get("status") == "AVAILABLE"
                    else "NEEDS_ATTENTION"
                )
            elif (
                video.pipeline_status is PipelineStatus.TRANSCRIPT_READY
                and self.snap_repo.get_verified_timed_transcript(video_id=video.video_id)
                is None
            ):
                projection["processing_status"] = "NEEDS_ATTENTION"
                projection["caption_timing_status"] = "UNAVAILABLE"

            if retry_sources:
                runs_map = self.runs_by_source()
                source_runs_list: list[SourceRunRecord] = []
                for retry_src in retry_sources:
                    source_runs_list.extend(runs_map.get(retry_src.source_id, ()))
                source_runs_list.sort(key=lambda item: (item.created_at, item.run_id))
                source_runs = tuple(source_runs_list)
            else:
                source_runs = ()
            active_source = any(
                run.state.value in {"QUEUED", "RUNNING"} for run in source_runs
            )
            latest_run = source_runs[-1] if source_runs else None
            if (
                not active_source
                and latest_run is not None
                and latest_run.state.value == "NEEDS_ATTENTION"
                and any(
                    source.source_id == latest_run.source_id
                    and source.processing_policy.value == "DISCOVER_ONLY"
                    for source in retry_sources
                )
                and job is not None
                and job.status is JobStatus.SUCCEEDED
                and video.pipeline_status is PipelineStatus.TRANSCRIPT_READY
                and not has_local_summary
                and self.snap_repo.get_verified_timed_transcript(video_id=video.video_id)
                is not None
            ):
                projection["processing_status"] = "RETRY_REQUIRED"
                projection["summary_preparation_status"] = "NEEDS_ATTENTION"
            if (
                retry_sources
                and not active_source
                and job is not None
                and job.status is JobStatus.PENDING
                and job.last_error_code is not None
            ):
                projection["processing_status"] = "RETRY_REQUIRED"
            if active_source:
                projection["processing_status"] = "WAITING"
        if video.provider == "YOUTUBE" and self.inner._tracked_content_retry is not None:
            projection["tracked_content_retry"] = self.tracked_retry_status(video)
        return projection

    def pending_content_work(self) -> list[dict[str, object]]:
        rows = self.conn.execute(
            "SELECT s.source_id,s.video_id,s.canonical_url,s.created_at,NULL AS enrollment,s.last_error_code,s.last_error_message "
            "FROM source_subscriptions s LEFT JOIN videos v ON v.video_id=s.video_id "
            "WHERE s.provider='YOUTUBE' AND s.source_type='VIDEO_URL' AND s.enabled=1 AND v.video_id IS NULL "
            "UNION ALL SELECT o.source_id,o.canonical_identity,'https://www.youtube.com/watch?v='||o.canonical_identity,o.observed_at,o.enrollment,NULL AS last_error_code,NULL AS last_error_message "
            "FROM source_observations o JOIN source_subscriptions s USING(source_id) "
            "LEFT JOIN videos v ON v.video_id=o.canonical_identity "
            "WHERE s.provider='YOUTUBE' AND o.baseline=0 AND v.video_id IS NULL LIMIT 100"
        ).fetchall()
        if not rows:
            return []
        runs_map = self.runs_by_source()
        items: dict[str, dict[str, object]] = {}
        for row in rows:
            video_id = row["video_id"]
            if _YT_VIDEO_ID.fullmatch(video_id or "") is None:
                continue
            own_runs = runs_map.get(str(row["source_id"]), [])
            latest = own_runs[-1] if own_runs else None
            state = "WAITING"
            if row["enrollment"] in {"UNSUPPORTED", "UNAVAILABLE"} or (
                latest
                and latest.state.value in {"FAILED", "NEEDS_ATTENTION", "AMBIGUOUS"}
            ):
                state = "NEEDS_ATTENTION"
            elif latest and latest.state.value == "RUNNING":
                state = "FETCHING"
            item: dict[str, object] = {
                "video_id": video_id,
                "provider": "YOUTUBE",
                "title": row["canonical_url"],
                "source_url": row["canonical_url"],
                "channel_id": None,
                "channel_name": None,
                "published_at": None,
                "last_updated": row["created_at"],
                "processing_status": state,
                "work_kind": "DURABLE_CONTENT_IDENTITY",
                "source_id": row["source_id"],
            }
            if row["last_error_code"]:
                item["import_error_code"] = str(row["last_error_code"])
            if row["last_error_message"]:
                item["import_error_message"] = str(row["last_error_message"])
            items[str(video_id)] = item
        return list(items.values())

    def verified_source(self, content_id: str) -> dict[str, Any] | None:
        snap_repo_typed = cast(SQLiteStateRepository, self.snap_repo)
        root = self.repo._source_data_root
        if root is not None:
            snap_row = self.conn.execute(
                "SELECT * FROM content_source_snapshots WHERE content_id=?",
                (content_id,),
            ).fetchone()
            if (
                snap_row is not None
                and snap_row["provider"] == "LOCAL"
                and snap_row["media_kind"] != "TEXT"
            ):
                vid_row = self.conn.execute(
                    "SELECT provider, availability FROM videos WHERE video_id=?",
                    (content_id,),
                ).fetchone()
                sub_row = self.conn.execute(
                    "SELECT provider FROM source_subscriptions WHERE source_id=?",
                    (snap_row["source_id"],),
                ).fetchone()
                art_row = self.conn.execute(
                    "SELECT * FROM artifacts WHERE artifact_id=?",
                    (snap_row["snapshot_artifact_id"],),
                ).fetchone()
                can_row = (
                    self.conn.execute(
                        "SELECT * FROM artifacts WHERE artifact_id=?",
                        (snap_row["canonical_artifact_id"],),
                    ).fetchone()
                    if snap_row["status"] == "READY"
                    and snap_row["canonical_artifact_id"] is not None
                    else None
                )
                media_token = (
                    None
                    if art_row is None
                    else _media_fast_token(root / str(art_row["relative_path"]))
                )
                can_token = (
                    None
                    if can_row is None
                    else _media_fast_token(root / str(can_row["relative_path"]))
                )
                if media_token is not None:
                    memo_key: tuple[object, ...] = (
                        content_id,
                        tuple(snap_row),
                        None if vid_row is None else tuple(vid_row),
                        None if sub_row is None else tuple(sub_row),
                        None if art_row is None else tuple(art_row),
                        None if can_row is None else tuple(can_row),
                        media_token,
                        can_token,
                    )
                    if self._memo_lock is not None:
                        with self._memo_lock:
                            if memo_key in self._verified_source_memo:
                                return self._verified_source_memo[memo_key]
                    elif memo_key in self._verified_source_memo:
                        return self._verified_source_memo[memo_key]
                    raw_verified = verify_source(snap_repo_typed, self.conn, content_id)
                    cached_val = None if raw_verified is None else dict(raw_verified)
                    if self._memo_lock is not None:
                        with self._memo_lock:
                            if len(self._verified_source_memo) > 512:
                                self._verified_source_memo.clear()
                            self._verified_source_memo[memo_key] = cached_val
                    else:
                        self._verified_source_memo[memo_key] = cached_val
                    return cached_val
        raw_res = verify_source(snap_repo_typed, self.conn, content_id)
        return None if raw_res is None else dict(raw_res)

    def source_by_id(self, source_id: str) -> SourceSubscriptionRecord | None:
        if self._sources_by_id is None:
            self._sources_by_id = {src.source_id: src for src in self.sources()}
        return self._sources_by_id.get(source_id)

    def intel_reader(self) -> _MemoizedSnapshotIntelligenceReader:
        if self._intel_reader is None:
            self._intel_reader = _MemoizedSnapshotIntelligenceReader(
                cast(SQLiteStateRepository, self.snap_repo)
            )
        return self._intel_reader

    def is_intelligence_available(self, intelligence_id: str) -> bool:
        try:
            self.intel_reader().read_current(intelligence_id)
            return True
        except IntelligenceReadRejected:
            return False

    def target_output_language(self) -> str:
        if self._target_language is None:
            from youtube_intel.output_language import OutputLanguagePreferenceService

            orig_out = self.inner._output_language_service
            snap_out = OutputLanguagePreferenceService(
                cast(SQLiteStateRepository, self.snap_repo),
                bootstrap_default=orig_out._bootstrap_default,
            )
            self._target_language = snap_out.effective().value
        return self._target_language

    def translation_service(self) -> EvidenceTranslationPresentationService | None:
        orig_trans = self.inner._evidence_translation_service
        if orig_trans is None:
            return None
        if self._snap_translation_service is None:
            self._snap_translation_service = EvidenceTranslationPresentationService(
                cast(SQLiteStateRepository, self.snap_repo),
                orig_trans._translator,
                now=orig_trans._now,
            )
        return self._snap_translation_service

    def intelligence_projection(self, intelligence_id: str) -> dict[str, object]:
        if intelligence_id in self._intel_projections:
            return self._intel_projections[intelligence_id]
        reader = self.intel_reader()
        try:
            verified = reader.read_current(intelligence_id)
        except IntelligenceReadRejected as error:
            rejected = {"status": "UNAVAILABLE", "trusted": False, "code": error.code}
            self._intel_projections[intelligence_id] = rejected
            return rejected
        projection: dict[str, object] = {
            "status": "AVAILABLE",
            "trusted": True,
            "intelligence_id": verified.intelligence_id,
            "revision_id": verified.revision_id,
            "claim_kind": verified.claim_kind.value,
            "state": verified.state.value,
            "evidence_ids": list(verified.evidence_ids),
            "confirmed": verified.is_confirmed,
        }
        provenance: list[dict[str, object]] = []
        for evidence_id in verified.evidence_ids:
            evidence = self.snap_repo.get_evidence(evidence_id)
            text = self.snap_repo.resolve_verified_evidence_text(evidence_id)
            if evidence is None or text is None:
                continue
            content = self.snap_repo.get_video(evidence.video_id)
            provenance.append(
                {
                    "evidence_id": evidence_id,
                    "content_id": evidence.video_id,
                    "provider": None
                    if content is None
                    else getattr(content, "provider", "YOUTUBE"),
                    "locator_type": getattr(text, "locator_type", "TIMED_MEDIA"),
                    "start_ms": text.start_ms,
                    "end_ms": text.end_ms,
                    "start_line": getattr(text, "start_line", None),
                    "end_line": getattr(text, "end_line", None),
                    "excerpt": text.excerpt,
                }
            )
        if provenance:
            projection["source_provenance"] = provenance
        try:
            card = reader._read_card(verified)
        except IntelligenceReadRejected:
            self._intel_projections[intelligence_id] = projection
            return projection
        video = self.snap_repo.get_video(card.video_id)
        source = self.source_by_id(card.source_id)
        relations = {
            item.evidence_id: item
            for item in self.snap_repo.list_intelligence_revision_evidence_relations(
                card.verified.revision_id
            )
        }
        if set(relations) != set(card.verified.evidence_ids):
            self._intel_projections[intelligence_id] = projection
            return projection
        target_language = self.target_output_language()
        trans_svc = self.translation_service()
        evidence_links: list[dict[str, object]] = []
        for evidence_id in card.verified.evidence_ids:
            evidence = self.snap_repo.get_evidence(evidence_id)
            verified_text = self.snap_repo.resolve_verified_evidence_text(evidence_id)
            relation = relations.get(evidence_id)
            if (
                evidence is None
                or relation is None
                or evidence.video_id != card.video_id
            ):
                self._intel_projections[intelligence_id] = projection
                return projection
            translation = None
            if trans_svc is not None and not source_matches_target(
                evidence.language, target_language
            ):
                translation = trans_svc.read(
                    evidence_id=evidence_id,
                    target_language=target_language,
                )
            evidence_links.append(
                {
                    "evidence_id": evidence.evidence_id,
                    "artifact_id": evidence.artifact_id,
                    "start_ms": evidence.start_ms,
                    "end_ms": evidence.end_ms,
                    **(
                        {
                            "locator_type": verified_text.locator_type,
                            "start_offset": verified_text.start_offset,
                            "end_offset": verified_text.end_offset,
                            "start_line": verified_text.start_line,
                            "end_line": verified_text.end_line,
                        }
                        if verified_text is not None
                        and verified_text.locator_type == "TEXT_RANGE"
                        else {}
                    ),
                    "language": evidence.language,
                    "lineage_kind": evidence.lineage_kind.value,
                    "role": evidence.role.value,
                    "original_excerpt": (
                        verified_text.excerpt
                        if verified_text is not None
                        else evidence.source_excerpt
                    ),
                    "translated_excerpt": (
                        None if translation is None else translation.translated_excerpt
                    ),
                    "translated_language": (
                        None if translation is None else translation.target_language
                    ),
                    "translation_target_language": target_language,
                    "stance": None
                    if relation.stance is None
                    else relation.stance.value,
                }
            )
        source_display_name = None
        raw_source_type = None if source is None else getattr(source, "source_type", None)
        source_type_val = getattr(raw_source_type, "value", raw_source_type)
        if source_type_val == "VIDEO_URL" and video is not None and video.channel_name:
            source_display_name = video.channel_name
        elif source is not None and source.display_name:
            source_display_name = source.display_name
        elif video is not None and video.channel_name:
            source_display_name = video.channel_name
        elif source is not None:
            source_display_name = source.channel_id or source.video_id
        projection["card"] = {
            "core_conclusion": card.core_conclusion,
            "user_relevant_information": list(card.user_relevant_information),
            "important_new_information": list(card.important_new_information),
            "meaningful_details": list(card.meaningful_details),
            "filtered_noise": list(card.filtered_noise),
            "source_id": card.source_id,
            "source_display_name": source_display_name,
            "source_url": None
            if source is None or getattr(source, "provider", None) == "LOCAL"
            else source.canonical_url,
            "video_id": card.video_id,
            "video_title": None if video is None else video.title,
            "original_video_url": None
            if video is None or getattr(video, "provider", None) == "LOCAL"
            else video.source_url,
            "evidence_links": evidence_links,
            "preference_ids": list(card.preference_ids),
            "source_policy_revision_id": card.source_policy_revision_id,
        }
        self._intel_projections[intelligence_id] = projection
        return projection

    def tracking_service(self) -> FollowingTrackingService | None:
        orig_tracking = self.inner._source_tracking
        if orig_tracking is None:
            return None
        if self._snap_tracking_service is None:
            import copy

            cloned = copy.copy(orig_tracking)
            object.__setattr__(
                cloned, "repository", cast(SQLiteStateRepository, self.snap_repo)
            )
            self._snap_tracking_service = cloned
        return self._snap_tracking_service

    def source_projection(self, source: SourceSubscriptionRecord) -> dict[str, object]:
        projection = _source_dto(source)
        tracking_svc = self.tracking_service()
        projection["tracking"] = (
            None if tracking_svc is None else tracking_svc.projection(source.source_id)
        )
        projection["tracking_parent_source_ids"] = (
            [
                row[0]
                for row in self.conn.execute(
                    "SELECT source_id FROM source_observations "
                    "WHERE content_id=? AND enrollment='ENROLLED' ORDER BY source_id",
                    (source.video_id,),
                )
            ]
            if source.video_id is not None
            else []
        )
        candidates = tuple(
            str(row[0])
            for row in self.conn.execute(
                "SELECT DISTINCT i.intelligence_id FROM intelligences i "
                "JOIN intelligence_revision_evidence r ON r.revision_id=i.current_revision_id "
                "JOIN evidence e USING(evidence_id) "
                "JOIN source_video_links l ON l.video_id=e.video_id "
                "WHERE l.source_id=? LIMIT 100",
                (source.source_id,),
            )
        )
        projection["insight_count"] = sum(
            self.is_intelligence_available(identity) for identity in candidates
        )
        friendly_name = source.display_name
        if friendly_name is None:
            vid_row = self.conn.execute(
                "SELECT v.title, v.channel_name FROM source_video_links AS link "
                "JOIN videos AS v ON v.video_id = link.video_id "
                "WHERE link.source_id = ? "
                "ORDER BY link.discovered_at DESC, v.video_id DESC LIMIT 1",
                (source.source_id,),
            ).fetchone()
            if vid_row is not None:
                friendly_name = (
                    vid_row["title"]
                    if source.video_id is not None
                    else vid_row["channel_name"]
                )
        projection["friendly_name"] = (
            friendly_name
            or (
                urlparse(source.canonical_url).path.split("/")[1]
                if "/@" in source.canonical_url
                else None
            )
            or source.channel_id
            or source.video_id
        )
        projection["needs_attention"] = (
            source.source_type.value == "CHANNEL" and not projection["tracking"]
        )
        return projection

    def topic_service(self) -> TopicApplicationService:
        if self._snap_topic_service is None:
            orig_topic = self.inner._topic_service
            svc = TopicApplicationService(
                cast(SQLiteStateRepository, self.snap_repo),
                now=orig_topic._now,
            )
            svc._reader = self.intel_reader()
            self._snap_topic_service = svc
        return self._snap_topic_service

    def read_topic(self, topic_id: str) -> TopicRead:
        return self.topic_service().read_topic(topic_id)

    def policy_service(self) -> SourcePolicyApplicationService:
        if self._snap_policy_service is None:
            orig_pol = self.inner._source_policy_service
            self._snap_policy_service = SourcePolicyApplicationService(
                cast(SQLiteStateRepository, self.snap_repo),
                now=orig_pol._now,
            )
        return self._snap_policy_service

    def saved_service(self) -> SavedIntelligenceService:
        if self._snap_saved_service is None:
            orig_saved = self.inner._saved_service
            svc = SavedIntelligenceService(
                cast(SQLiteStateRepository, self.snap_repo),
                now=orig_saved._now,
            )
            svc._reader = self.intel_reader()
            self._snap_saved_service = svc
        return self._snap_saved_service

    def weekly_service(self) -> WeeklyBriefService:
        if self._snap_weekly_service is None:
            orig_weekly = self.inner._weekly_brief_service
            svc = WeeklyBriefService(
                cast(SQLiteStateRepository, self.snap_repo),
                timezone=orig_weekly._timezone,
                now=orig_weekly._now,
            )
            svc._reader = self.intel_reader()
            self._snap_weekly_service = svc
        return self._snap_weekly_service

    def schedule_dto(
        self,
        schedule: AutomationScheduleRecord,
        *,
        completed_runs: Sequence[Any],
    ) -> dict[str, object]:
        next_run = next_scheduled_for(
            frequency=schedule.frequency,
            weekday=schedule.weekday,
            local_time=schedule.local_time,
            timezone=schedule.timezone,
            after=self.inner._now(),
        )
        matching = [
            run
            for run in completed_runs
            if run.schedule_id == schedule.schedule_id and run.finished_at is not None
        ]
        last_run = max(
            matching,
            key=lambda run: run.finished_at or run.scheduled_for,
            default=None,
        )
        return {
            "schedule_id": schedule.schedule_id,
            "target_type": schedule.target_type.value,
            "target_id": schedule.target_id,
            "frequency": schedule.frequency.value,
            "weekday": schedule.weekday,
            "local_time": schedule.local_time,
            "timezone": schedule.timezone,
            "enabled": schedule.enabled,
            "last_run": None if last_run is None else _timestamp(last_run.finished_at),
            "next_run": _timestamp(next_run),
        }

    def transcript_projection(self, video: VideoRecord) -> dict[str, object]:
        if video.provider in {"LOCAL", "BILIBILI"}:
            source = self.verified_source(video.video_id)
            if source is None:
                return {
                    "status": "UNAVAILABLE",
                    "code": f"{video.provider}_SOURCE_UNTRUSTED",
                }
            if source["status"] != "READY":
                return {"status": source["status"], "code": source["status"]}
        artifact = self.snap_repo.latest_artifact(
            video.video_id, ArtifactKind.TRANSCRIPT_CANONICAL
        )
        if artifact is not None:
            relative = PurePosixPath(artifact.relative_path)
            if (
                artifact.video_id != video.video_id
                or artifact.kind is not ArtifactKind.TRANSCRIPT_CANONICAL
                or artifact.deleted_at is not None
                or artifact.storage_root.value != "DATA"
                or relative.parts[:1] != ("transcripts",)
            ):
                text = None
            else:
                text = self.inner._safe_artifact_text(
                    self.inner._data_root,
                    artifact,
                    max_bytes=(
                        MAX_TEXT_BYTES
                        if video.provider in {"LOCAL", "BILIBILI"}
                        else 1_000_000
                    ),
                )
            if text is not None:
                timed = self.snap_repo.get_verified_timed_transcript(
                    video_id=video.video_id
                )
                return {
                    "status": "AVAILABLE",
                    **(
                        {
                            "timed_segments": [
                                {
                                    "start_ms": cue.start_ms,
                                    "end_ms": cue.end_ms,
                                    "text": cue.text,
                                }
                                for cue in timed.cues
                            ]
                        }
                        if timed is not None
                        else {}
                    ),
                    "text": text,
                    "created_at": _timestamp(artifact.created_at),
                    "content_length": len(text),
                }
            return {
                "status": "UNAVAILABLE",
                "code": "TRANSCRIPT_UNAVAILABLE",
                "reason": "The recorded canonical transcript cannot be safely read.",
            }
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE video_id = :video_id AND job_type = 'VIDEO_STAGE' "
            "AND target_stage = 'TRANSCRIPT' "
            "ORDER BY updated_at DESC, CASE WHEN status = 'SUCCEEDED' THEN 1 ELSE 0 END, job_id DESC LIMIT 1",
            {"video_id": video.video_id},
        ).fetchone()
        job = None if row is None else self.repo._job_from_row(row)
        if job is not None and job.status is JobStatus.FAILED_FINAL:
            return {
                "status": "FAILED",
                "code": job.last_error_code or "TRANSCRIPT_FAILED",
                "reason": "Transcript processing ended without a canonical transcript.",
            }
        return {
            "status": "NOT_PROCESSED",
            "reason": "No canonical transcript has been recorded for this video.",
        }


class FastReadApiApplication:
    """Drop-in wrapper around ``LocalApiApplication`` accelerating hot GET reads."""

    def __init__(
        self,
        inner: LocalApiApplication,
        *,
        workspace_hub: WorkspaceIntelligenceHub | None = None,
        youtube_auth_fallback: YouTubeAuthFallbackService | None = None,
    ) -> None:
        self._inner = inner
        self._workspace_hub = (
            workspace_hub
            if workspace_hub is not None
            else WorkspaceIntelligenceHub(
                repository=inner._repository,
                data_root=inner._data_root,
                now=inner._now,
            )
        )
        self._youtube_auth = (
            youtube_auth_fallback
            if youtube_auth_fallback is not None
            else YouTubeAuthFallbackService(
                project_root=self._workspace_hub._project_root,
                now=inner._now,
            )
        )
        self._cache_lock = threading.Lock()
        self._mutation_epoch = 0
        self._route_cache: dict[str, tuple[tuple[object, ...], str]] = {}
        self._last_read_timings: dict[str, dict[str, object]] = {}
        self._local_av_ids: tuple[str, ...] = ()
        self._verified_source_memo: dict[tuple[object, ...], dict[str, Any] | None] = {}
        self._note_projection_memo: dict[tuple[object, ...], str] = {}
        self._media_hash_cache: dict[tuple[object, ...], str] = {}
        self._active_tokens = threading.local()
        self._da_route_memo: (
            tuple[int, float, object | None, tuple[str, str | None] | None] | None
        ) = None

    def _bump_mutation_epoch(self) -> None:
        with self._cache_lock:
            self._mutation_epoch += 1
            self._route_cache.clear()
            self._note_projection_memo.clear()
            self._da_route_memo = None

    def _note_memo_token(self) -> tuple[object, ...] | None:
        active = getattr(self._active_tokens, "note_memo_token", None)
        if active is not None:
            return cast(tuple[object, ...], active)
        data_root = self._inner._data_root
        if data_root is None:
            return None
        db_token = _sqlite_state_token(
            getattr(self._inner._repository, "_database_path", None)
        )
        if db_token is None:
            return None
        return (db_token, _data_root_token(data_root))

    def _current_da_resolution(
        self,
    ) -> tuple[object | None, tuple[str, str | None] | None]:
        da_service = self._inner._deep_analysis_service
        if da_service is None:
            return None, None
        now_mono = time.monotonic()
        with self._cache_lock:
            epoch = self._mutation_epoch
            memo = self._da_route_memo
        if memo is not None and memo[0] == epoch and (now_mono - memo[1]) < 2.0:
            return memo[2], memo[3]
        cap = getattr(da_service, "_capability", None)
        shared_unavailable: tuple[str, str | None] | None = None
        if (
            cap is not None
            and getattr(cap, "authority", None) is not None
            and hasattr(cap, "_candidates")
            and hasattr(cap, "describe")
        ):
            states = tuple(cap.describe())
            candidates = tuple(cap._candidates)
            eligible = [
                route_obj
                for route_obj, st in zip(candidates, states)
                if bool(st.get("production_eligible"))
            ]
            resolved = next((r for r in eligible if r.is_local), None) or (
                eligible[0] if eligible else None
            )
            if resolved is None:
                qualified_route = next(
                    (st for st in states if bool(st.get("qualified"))), None
                )
                shared_unavailable = (
                    (
                        "UNAVAILABLE",
                        "A qualified Deep Analysis route cannot execute in this environment.",
                    )
                    if qualified_route is not None
                    else (
                        "NOT_QUALIFIED",
                        "No Deep Analysis model is currently qualified. "
                        "Deep Analysis is unavailable; Summary and Evidence remain usable.",
                    )
                )
        else:
            resolved = da_service._capability.execution_route()
        with self._cache_lock:
            if self._mutation_epoch == epoch:
                self._da_route_memo = (epoch, now_mono, resolved, shared_unavailable)
        return resolved, shared_unavailable

    def _current_da_execution_route(self) -> object | None:
        return self._current_da_resolution()[0]

    def _cache_fingerprint(
        self, *, include_da_route: bool = True
    ) -> tuple[object, ...] | None:
        repo = self._inner._repository
        if "latest_distillation_execution_for_video" in repo.__dict__:
            return None
        db_token = _sqlite_state_token(getattr(repo, "_database_path", None))
        if db_token is None:
            return None
        hub_token = (
            _sqlite_state_token(self._workspace_hub.db_path)
            if self._workspace_hub.has_sidecar_db()
            else None
        )
        data_token = _data_root_token(self._inner._data_root)
        da_service = self._inner._deep_analysis_service
        da_route = (
            None
            if not include_da_route or da_service is None
            else str(self._current_da_execution_route())
        )
        li_settings = self._inner._local_intelligence_settings
        li_adm = None if li_settings is None else li_settings.admission_allowed()
        tx_jobs = self._inner._transcription_jobs
        tx_cap: tuple[object, ...] | None = None
        if tx_jobs is not None:
            cap = tx_jobs.capability()
            tx_cap = (
                cap.get("state"),
                cap.get("checking"),
                cap.get("qualification_state"),
                cap.get("model_identity"),
            )
        ws_tx_fp = self._workspace_hub.transcribe_jobs_fingerprint()
        with self._cache_lock:
            mutation_epoch = self._mutation_epoch
        now_minute = int(self._inner._now().timestamp() // 60)
        return (
            mutation_epoch,
            db_token,
            hub_token,
            data_token,
            da_route,
            self._inner._cloud_execution_enabled,
            self._inner._cloud_intelligence_qualified,
            self._inner._cloud_credential_available,
            self._inner._local_distillation_available,
            li_adm,
            tx_cap,
            ws_tx_fp,
            now_minute,
        )

    def enable_native_import(
        self, origins: tuple[str, ...], *, picker_executable: Path
    ) -> None:
        self._inner.enable_native_import(origins, picker_executable=picker_executable)

    def shutdown_native_import(self) -> None:
        self._inner.shutdown_native_import()

    def native_request(
        self, method: str, route: str, body: bytes, origin: str
    ) -> tuple[int, dict[str, object]]:
        if method not in {"GET", "HEAD"}:
            self._bump_mutation_epoch()
        res = self._inner.native_request(method, route, body, origin)
        if method not in {"GET", "HEAD"}:
            self._bump_mutation_epoch()
        return res

    def handle_stream(
        self,
        path: str,
        stream: BinaryIO,
        length: int,
        *,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[int, dict[str, object]]:
        self._bump_mutation_epoch()
        try:
            return self._inner.handle_stream(path, stream, length, cancelled=cancelled)
        finally:
            self._bump_mutation_epoch()

    def _resolve_local_media_file(self, video_id: str) -> ManagedMediaFile | None:
        db_path = getattr(self._inner._repository, "_database_path", None)
        if not isinstance(db_path, Path) or not db_path.is_file():
            return None
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            row = conn.execute(
                """
                SELECT s.media_kind, s.byte_count, s.source_hash,
                       a.relative_path, a.storage_root, a.content_hash, a.deleted_at
                FROM content_source_snapshots AS s
                JOIN artifacts AS a ON a.artifact_id = s.snapshot_artifact_id
                WHERE s.content_id = ? AND s.provider = 'LOCAL' AND s.media_kind IN ('AUDIO', 'VIDEO')
                LIMIT 1
                """,
                (video_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None or row["deleted_at"] is not None:
            return None
        storage_root = str(row["storage_root"] or "")
        if storage_root == "SOURCE_DATA":
            base_root = getattr(self._inner._repository, "_source_data_root", None)
        elif storage_root == "DATA":
            base_root = self._inner._data_root
        else:
            raise ManagedMediaError(
                int(HTTPStatus.CONFLICT),
                "LOCAL_MEDIA_UNAVAILABLE",
                "Local media storage root is not trusted.",
            )
        if not isinstance(base_root, Path):
            return None
        rel_path = str(row["relative_path"] or "")
        if (
            not rel_path
            or rel_path.startswith("/")
            or "\\" in rel_path
            or ":" in rel_path
            or "\x00" in rel_path
            or any(part in {"", ".", ".."} for part in rel_path.split("/"))
            or ".." in PurePosixPath(rel_path).parts
        ):
            raise ManagedMediaError(
                int(HTTPStatus.CONFLICT),
                "LOCAL_MEDIA_UNAVAILABLE",
                "Local media path is outside managed containment.",
            )
        mime = _LOCAL_MEDIA_MIME.get(PurePosixPath(rel_path).suffix.lower())
        if mime is None:
            return None
        expected_size = int(row["byte_count"]) if row["byte_count"] is not None else None
        source_hash = str(row["source_hash"] or "").strip().lower()
        content_hash = str(row["content_hash"] or "").strip().lower()
        if source_hash and content_hash and source_hash != content_hash:
            raise ManagedMediaError(
                int(HTTPStatus.CONFLICT),
                "LOCAL_MEDIA_CORRUPTED",
                "Local media snapshot integrity metadata is inconsistent.",
            )
        expected_sha256 = source_hash or content_hash or None

        try:
            with open_managed(base_root, rel_path, maximum=MAX_MEDIA_BYTES) as stream:
                before = os.fstat(stream.fileno())
                if expected_size is not None and before.st_size != expected_size:
                    raise ManagedMediaError(
                        int(HTTPStatus.CONFLICT),
                        "LOCAL_MEDIA_CORRUPTED",
                        "Local media file size does not match recorded snapshot.",
                    )
                stat_identity = (
                    int(before.st_dev),
                    int(before.st_ino),
                    int(before.st_size),
                    int(before.st_mtime_ns),
                    int(before.st_ctime_ns),
                )
                if expected_sha256 is not None:
                    cache_key = (video_id, str(base_root), rel_path, stat_identity)
                    with self._cache_lock:
                        verified_digest = self._media_hash_cache.get(cache_key)
                    if verified_digest is None:
                        hasher = hashlib.sha256()
                        total_read = 0
                        while chunk := stream.read(IO_CHUNK_BYTES):
                            total_read += len(chunk)
                            if total_read > MAX_MEDIA_BYTES:
                                raise ManagedMediaError(
                                    int(HTTPStatus.REQUEST_ENTITY_TOO_LARGE),
                                    "LOCAL_FILE_TOO_LARGE",
                                    "Local media exceeds policy size limit.",
                                )
                            hasher.update(chunk)
                        after = os.fstat(stream.fileno())
                        if (
                            int(after.st_dev),
                            int(after.st_ino),
                            int(after.st_size),
                            int(after.st_mtime_ns),
                            int(after.st_ctime_ns),
                        ) != stat_identity or total_read != before.st_size:
                            raise ManagedMediaError(
                                int(HTTPStatus.CONFLICT),
                                "LOCAL_MEDIA_CHANGED",
                                "Local media changed during verification.",
                            )
                        verified_digest = hasher.hexdigest()
                        with self._cache_lock:
                            if len(self._media_hash_cache) >= 256:
                                self._media_hash_cache.clear()
                            self._media_hash_cache[cache_key] = verified_digest
                    if verified_digest != expected_sha256:
                        raise ManagedMediaError(
                            int(HTTPStatus.CONFLICT),
                            "LOCAL_MEDIA_CORRUPTED",
                            "Local media integrity verification failed.",
                        )
        except OSError as exc:
            raise managed_open_error(exc) from exc
        return ManagedMediaFile(
            root=base_root,
            relative_path=rel_path,
            mime_type=mime,
            expected_size=before.st_size,
            expected_sha256=expected_sha256,
            expected_stat=stat_identity,
            content_id=video_id,
        )

    def backup_download(
        self, path: str
    ) -> tuple[int, dict[str, str], bytes | Path | ManagedMediaFile] | None:
        parsed = urlparse(path)
        clean_path = parsed.path.rstrip("/")
        local_media_m = _LOCAL_MEDIA_ROUTE.fullmatch(clean_path)
        if local_media_m is not None:
            vid = unquote(local_media_m[1])
            try:
                resolved_media = self._resolve_local_media_file(vid)
            except ManagedMediaError as err:
                logging.getLogger(__name__).warning(
                    "Local media rejected before streaming (%s): %s",
                    err.code,
                    vid,
                )
                err_bytes = json.dumps(
                    {"error": {"code": err.code, "message": err.message}}
                ).encode("utf-8")
                return (
                    int(err.status_code),
                    {"Content-Type": "application/json; charset=utf-8"},
                    err_bytes,
                )
            if resolved_media is None:
                err_bytes = json.dumps(
                    {
                        "error": {
                            "code": "LOCAL_MEDIA_NOT_FOUND",
                            "message": "Playable local media file was not found.",
                        }
                    }
                ).encode("utf-8")
                return (
                    int(HTTPStatus.NOT_FOUND),
                    {"Content-Type": "application/json; charset=utf-8"},
                    err_bytes,
                )
            return (
                int(HTTPStatus.OK),
                {
                    "Content-Type": resolved_media.mime_type,
                    "Accept-Ranges": "bytes",
                },
                resolved_media,
            )
        if clean_path == "/api/v1/workspace-ai/obsidian-bundle.zip":
            q_params = parse_qs(parsed.query, keep_blank_values=False) if parsed.query else {}
            req_scope = (q_params.get("scope") or ["must_watch"])[0]
            try:
                filename, zip_bytes, _, _ = self._workspace_hub.build_obsidian_vault_zip(
                    scope=req_scope
                )
            except ValueError as err:
                err_bytes = json.dumps(
                    {
                        "error": {
                            "code": "VALIDATION_ERROR",
                            "message": str(err) or "Request values are invalid.",
                        }
                    }
                ).encode("utf-8")
                return (
                    int(HTTPStatus.UNPROCESSABLE_ENTITY),
                    {"Content-Type": "application/json; charset=utf-8"},
                    err_bytes,
                )
            return (
                int(HTTPStatus.OK),
                {
                    "Content-Type": "application/zip",
                    "Content-Disposition": f'attachment; filename="{filename}"',
                },
                zip_bytes,
            )
        img_m = _WS_AI_KEYFRAME_IMG_ROUTE.fullmatch(clean_path)
        if img_m is not None:
            vid = unquote(img_m[1])
            frame_id = unquote(img_m[2])
            found = self._workspace_hub.read_video_keyframe_image(vid, frame_id)
            if found is None:
                err_bytes = json.dumps(
                    {
                        "error": {
                            "code": "KEYFRAME_NOT_FOUND",
                            "message": "Visual keyframe image was not found.",
                        }
                    }
                ).encode("utf-8")
                return (
                    int(HTTPStatus.NOT_FOUND),
                    {"Content-Type": "application/json; charset=utf-8"},
                    err_bytes,
                )
            img_bytes, _ = found
            return (
                int(HTTPStatus.OK),
                {"Content-Type": "image/jpeg"},
                img_bytes,
            )
        zip_m = _WS_AI_VISUAL_ZIP_ROUTE.fullmatch(clean_path)
        if zip_m is not None:
            vid = unquote(zip_m[1])
            try:
                filename, zip_bytes, _ = self._workspace_hub.build_video_visual_obsidian_zip(
                    vid
                )
            except ApiError as err:
                err_bytes = json.dumps(
                    {"error": {"code": err.code, "message": err.message}}
                ).encode("utf-8")
                return (
                    int(err.status),
                    {"Content-Type": "application/json; charset=utf-8"},
                    err_bytes,
                )
            return (
                int(HTTPStatus.OK),
                {
                    "Content-Type": "application/zip",
                    "Content-Disposition": f'attachment; filename="{filename}"',
                },
                zip_bytes,
            )
        return self._inner.backup_download(path)

    @staticmethod
    def _run_with_sqlite_retry(compute: Callable[[], Any]) -> Any:
        delays = (0.04, 0.12, 0.25, 0.5)
        for attempt, delay in enumerate(delays):
            try:
                return compute()
            except sqlite3.OperationalError as err:
                msg = str(err).lower()
                if "unable to open" in msg or "too many open files" in msg:
                    gc.collect()
                    if attempt < len(delays) - 1:
                        time.sleep(delay)
                        continue
                if ("locked" in msg or "busy" in msg) and attempt < len(delays) - 1:
                    time.sleep(delay)
                    continue
                logging.getLogger(__name__).error(
                    "FastRead SQLite OperationalError exhausted retries: %r",
                    err,
                )
                raise
        return compute()

    def get_last_read_timings(self, route: str) -> dict[str, object] | None:
        with self._cache_lock:
            entry = self._last_read_timings.get(route)
            return None if entry is None else dict(entry)

    def _record_read_timing(self, route: str, metrics: dict[str, object]) -> None:
        with self._cache_lock:
            if len(self._last_read_timings) > 96:
                self._last_read_timings.clear()
            self._last_read_timings[route] = metrics

    def _cached_or_compute(
        self,
        route: str,
        compute: Callable[[], dict[str, object]],
        *,
        include_da_route: bool = True,
    ) -> dict[str, object]:
        t_total_start = time.perf_counter()
        t_fp1_start = time.perf_counter()
        fp_before = self._cache_fingerprint(include_da_route=include_da_route)
        fp_before_ms = round((time.perf_counter() - t_fp1_start) * 1000.0, 3)
        if fp_before is not None:
            with self._cache_lock:
                cached = self._route_cache.get(route)
            if cached is not None and cached[0] == fp_before:
                decoded = cast(dict[str, object], json.loads(cached[1]))
                self._record_read_timing(
                    route,
                    {
                        "cache_hit": True,
                        "published_to_cache": False,
                        "fingerprint_before_ms": fp_before_ms,
                        "compute_ms": 0.0,
                        "fingerprint_after_ms": 0.0,
                        "serialize_ms": 0.0,
                        "total_ms": round((time.perf_counter() - t_total_start) * 1000.0, 3),
                    },
                )
                return decoded
        active_token = (
            (fp_before[1], fp_before[3])
            if fp_before is not None and self._inner._data_root is not None
            else None
        )
        prev_token = getattr(self._active_tokens, "note_memo_token", None)
        self._active_tokens.note_memo_token = active_token
        t_comp_start = time.perf_counter()
        try:
            payload = cast(dict[str, object], self._run_with_sqlite_retry(compute))
        finally:
            self._active_tokens.note_memo_token = prev_token
        compute_ms = round((time.perf_counter() - t_comp_start) * 1000.0, 3)
        t_fp2_start = time.perf_counter()
        fp_after = self._cache_fingerprint(include_da_route=include_da_route)
        fp_after_ms = round((time.perf_counter() - t_fp2_start) * 1000.0, 3)
        serialize_ms = 0.0
        published = False
        if fp_before is not None and fp_after is not None and fp_after == fp_before:
            t_ser_start = time.perf_counter()
            serialized = json.dumps(payload, ensure_ascii=False)
            serialize_ms = round((time.perf_counter() - t_ser_start) * 1000.0, 3)
            with self._cache_lock:
                if len(self._route_cache) > 96:
                    self._route_cache.clear()
                self._route_cache[route] = (fp_after, serialized)
            published = True
        self._record_read_timing(
            route,
            {
                "cache_hit": False,
                "published_to_cache": published,
                "fingerprint_before_ms": fp_before_ms,
                "compute_ms": compute_ms,
                "fingerprint_after_ms": fp_after_ms,
                "serialize_ms": serialize_ms,
                "total_ms": round((time.perf_counter() - t_total_start) * 1000.0, 3),
            },
        )
        return payload

    def _handle_workspace_ai(
        self,
        method: str,
        route: str,
        body: bytes,
        *,
        query: str = "",
    ) -> tuple[int, dict[str, object]]:
        if method not in {"GET", "HEAD"}:
            self._bump_mutation_epoch()
        try:
            if route == "/api/v1/workspace-ai/settings":
                if method == "GET":
                    return HTTPStatus.OK, self._workspace_hub.get_settings()
                if method == "PUT":
                    data = self._inner._body(body)
                    return HTTPStatus.OK, self._workspace_hub.update_settings(data)
                raise ApiError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Route was not found.")
            if route == "/api/v1/workspace-ai/ollama/pull" and method == "POST":
                data = self._inner._body(body)
                return HTTPStatus.ACCEPTED, self._workspace_hub.start_ollama_pull(
                    str(data.get("model") or "")
                )
            if route == "/api/v1/workspace-ai/ollama/pull-status" and method == "GET":
                return HTTPStatus.OK, self._workspace_hub.get_ollama_pull_status()
            if route == "/api/v1/workspace-ai/whisper/download" and method == "POST":
                data = self._inner._body(body)

                def _sync_local_tx(model_path: str) -> None:
                    self._inner._require_transcription().configure(model_path)

                return HTTPStatus.ACCEPTED, self._workspace_hub.start_whisper_download(
                    str(data.get("model_id") or ""),
                    mirror=str(data.get("mirror") or "auto"),
                    on_ready=_sync_local_tx,
                )
            if route == "/api/v1/workspace-ai/whisper/download-status" and method == "GET":
                return HTTPStatus.OK, self._workspace_hub.get_whisper_download_status()
            if route == "/api/v1/workspace-ai/test-cloud" and method == "POST":
                data = self._inner._body(body) if body.strip() else {}
                return HTTPStatus.OK, self._workspace_hub.test_cloud_connection(data)
            if route == "/api/v1/workspace-ai/youtube-auth":
                if method == "GET":
                    q_params = parse_qs(query, keep_blank_values=False) if query else {}
                    vals = q_params.get("video_id")
                    req_video_id = vals[0].strip() if vals else None
                    return HTTPStatus.OK, self._youtube_auth.get_status(
                        video_id=req_video_id or None
                    )
                if method == "PUT":
                    data = self._inner._body(body)
                    return HTTPStatus.OK, self._youtube_auth.update_config(data)
                raise ApiError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Route was not found.")
            if route == "/api/v1/workspace-ai/youtube-auth/disconnect" and method == "POST":
                data = self._inner._body(body) if body.strip() else {}
                raw_scope = data.get("scope") if isinstance(data, dict) else None
                if not isinstance(raw_scope, str) or raw_scope.strip() not in {
                    "single_video",
                    "global",
                    "all",
                }:
                    raise ValueError("scope is required and must be 'single_video', 'global', or 'all'")
                scope = raw_scope.strip()
                if scope == "all" and data.get("confirm_all") is not True:
                    raise ValueError("Revoking all authorizations requires confirm_all=true")
                raw_vid = data.get("target_video_id")
                if scope == "single_video":
                    if not isinstance(raw_vid, str) or not raw_vid.strip():
                        raise ValueError("target_video_id is required when scope is 'single_video'")
                    return HTTPStatus.OK, self._youtube_auth.disconnect(
                        scope="single_video", target_video_id=raw_vid.strip()
                    )
                return HTTPStatus.OK, self._youtube_auth.disconnect(scope=scope)
            if route == "/api/v1/workspace-ai/research/sessions" and method == "GET":
                return HTTPStatus.OK, self._cached_or_compute(
                    route,
                    self._workspace_hub.list_research_sessions,
                    include_da_route=False,
                )
            if route == "/api/v1/workspace-ai/research/ask" and method == "POST":
                data = self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.ask_research_question(data)
            cancel_m = _WS_AI_REQUEST_CANCEL_ROUTE.fullmatch(route)
            if cancel_m is not None and method == "POST":
                if body.strip():
                    self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.cancel_client_request(
                    unquote(cancel_m[1])
                )
            if route == "/api/v1/workspace-ai/weekly-brief" and method == "GET":
                q_params = parse_qs(query, keep_blank_values=False) if query else {}
                vals = q_params.get("brief_id")
                req_brief_id = vals[0] if vals else None
                return HTTPStatus.OK, self._workspace_hub.get_latest_weekly_brief(
                    brief_id=req_brief_id
                )
            if (
                route == "/api/v1/workspace-ai/weekly-brief/generate"
                and method == "POST"
            ):
                self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.generate_weekly_brief()
            if route == "/api/v1/workspace-ai/sync-status" and method == "GET":
                return HTTPStatus.OK, self._workspace_hub.get_sync_status()
            if route == "/api/v1/workspace-ai/sync-pending" and method == "POST":
                data = self._inner._body(body) if body.strip() else {}
                raw_limit = data.get("limit", 20) if isinstance(data, dict) else 20
                return HTTPStatus.OK, self._workspace_hub.sync_pending_videos(
                    limit=int(cast(int, raw_limit))
                )
            if route == "/api/v1/workspace-ai/backup" and method == "GET":
                return HTTPStatus.OK, self._workspace_hub.export_backup_snapshot()
            if route == "/api/v1/workspace-ai/obsidian-bundle" and method in {"GET", "POST"}:
                q_params = parse_qs(query, keep_blank_values=False) if query else {}
                req_scope = (q_params.get("scope") or ["must_watch"])[0]
                personal_notes: dict[str, object] | None = None
                if method == "POST" and body.strip():
                    req_data = self._inner._body_with_limit(
                        body, max_bytes=MAX_WORKSPACE_AI_BACKUP_BYTES
                    )
                    if isinstance(req_data, dict):
                        if (
                            isinstance(req_data.get("scope"), str)
                            and str(req_data.get("scope")).strip()
                        ):
                            req_scope = str(req_data["scope"]).strip()
                        raw_pn = req_data.get("personal_notes")
                        if isinstance(raw_pn, dict):
                            personal_notes = raw_pn
                return HTTPStatus.OK, self._workspace_hub.export_obsidian_vault_bundle(
                    scope=req_scope,
                    personal_notes=personal_notes,
                )
            if route == "/api/v1/workspace-ai/restore" and method == "POST":
                data = self._inner._body_with_limit(
                    body, max_bytes=MAX_WORKSPACE_AI_BACKUP_BYTES
                )
                return HTTPStatus.OK, self._workspace_hub.restore_backup_snapshot(data)
            if route == "/api/v1/workspace-ai/curation/batch" and method == "POST":
                data = self._inner._body(body)
                return (
                    HTTPStatus.OK,
                    self._workspace_hub.batch_update_video_curation(data),
                )
            distill_m = _WS_AI_DISTILL_ROUTE.fullmatch(route)
            if distill_m is not None and method == "POST":
                self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.distill_video(distill_m[1])
            tx_status_m = _WS_AI_TRANSCRIBE_STATUS_ROUTE.fullmatch(route)
            if tx_status_m is not None and method == "GET":
                vid = tx_status_m[1]
                return HTTPStatus.OK, {
                    "video_id": vid,
                    "transcriber_ready": self._workspace_hub.has_media_transcriber(),
                    "job": self._workspace_hub.get_transcribe_job(vid),
                }
            tx_m = _WS_AI_TRANSCRIBE_ROUTE.fullmatch(route)
            if tx_m is not None and method == "POST":
                tx_data = self._inner._body(body) if body.strip() else {}
                if isinstance(tx_data, dict) and tx_data.get("async") is True:
                    return (
                        HTTPStatus.OK,
                        self._workspace_hub.start_async_transcribe_and_distill(
                            tx_m[1],
                            on_state_change=self._bump_mutation_epoch,
                        ),
                    )
                return HTTPStatus.OK, self._workspace_hub.transcribe_and_distill_local_video(
                    tx_m[1]
                )
            obs_m = _WS_AI_OBSIDIAN_ROUTE.fullmatch(route)
            if obs_m is not None and method == "GET":
                return HTTPStatus.OK, self._workspace_hub.get_video_obsidian_export(
                    obs_m[1]
                )
            cur_m = _WS_AI_CURATION_ROUTE.fullmatch(route)
            if cur_m is not None and method == "POST":
                data = self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.update_video_curation(
                    unquote(cur_m[1]), data
                )
            vis_m = _WS_AI_VISUAL_ROUTE.fullmatch(route)
            if vis_m is not None:
                vid = unquote(vis_m[1])
                if method == "GET":
                    cap = self._workspace_hub.get_video_visual_capability(vid)
                    cap["analysis"] = self._workspace_hub.get_video_visual_analysis(vid)
                    return HTTPStatus.OK, cap
                if method == "POST":
                    req_data = self._inner._body(body) if body.strip() else {}
                    raw_max = (
                        req_data.get("max_frames", 8)
                        if isinstance(req_data, dict)
                        else 8
                    )
                    if isinstance(raw_max, bool) or not isinstance(raw_max, int):
                        raise ValueError("max_frames must be an integer.")
                    raw_req_id = (
                        req_data.get("client_request_id")
                        if isinstance(req_data, dict)
                        else None
                    )
                    if raw_req_id is not None and not isinstance(raw_req_id, str):
                        raise ValueError("client_request_id must be a string.")
                    return HTTPStatus.OK, self._workspace_hub.analyze_video_keyframes(
                        vid,
                        max_frames=raw_max,
                        client_request_id=raw_req_id,
                    )
                raise ApiError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Route was not found.")
            qa_pin_m = _WS_AI_QA_PIN_ROUTE.fullmatch(route)
            if qa_pin_m is not None and method == "POST":
                data = self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.update_research_session_pin(
                    qa_pin_m[1], data
                )
            qa_del_post_m = _WS_AI_QA_DELETE_POST_ROUTE.fullmatch(route)
            if qa_del_post_m is not None and method == "POST":
                if body.strip():
                    self._inner._body(body)
                return HTTPStatus.OK, self._workspace_hub.delete_research_session(
                    qa_del_post_m[1]
                )
            qa_item_m = _WS_AI_QA_ITEM_ROUTE.fullmatch(route)
            if qa_item_m is not None and method == "DELETE":
                return HTTPStatus.OK, self._workspace_hub.delete_research_session(
                    qa_item_m[1]
                )
            raise ApiError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Route was not found.")
        except ApiError as err:
            return err.status, {
                "error": {"code": err.code, "message": err.message}
            }
        except CredentialStoreError:
            return HTTPStatus.SERVICE_UNAVAILABLE, {
                "error": {
                    "code": "CREDENTIAL_STORE_UNAVAILABLE",
                    "message": "System credential store is unavailable.",
                }
            }
        except (ValueError, KeyError, TypeError) as err:
            if route == "/api/v1/workspace-ai/restore":
                return HTTPStatus.UNPROCESSABLE_ENTITY, {
                    "error": {
                        "code": "RESTORE_INVALID_PAYLOAD",
                        "message": "备份快照格式或字段类型无效，已拒绝恢复。",
                    }
                }
            return HTTPStatus.UNPROCESSABLE_ENTITY, {
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": str(err) or "Request values are invalid.",
                }
            }
        finally:
            if method not in {"GET", "HEAD"}:
                self._bump_mutation_epoch()

    def handle(
        self, method: str, path: str, body: bytes = b""
    ) -> tuple[int, dict[str, object]]:
        parsed_url = urlparse(path)
        route = parsed_url.path.rstrip("/") or "/"
        if route.startswith("/api/v1/workspace-ai/"):
            return self._handle_workspace_ai(
                method, route, body, query=parsed_url.query
            )
        if method == "GET":
            detail_match = _VIDEO_DETAIL_ROUTE.fullmatch(route)
            evidence_match = _VIDEO_EVIDENCE_ROUTE.fullmatch(route)
            source_detail_match = _SOURCE_DETAIL_ROUTE.fullmatch(route)
            topic_detail_match = _TOPIC_DETAIL_ROUTE.fullmatch(route)
            intel_detail_match = _INTEL_DETAIL_ROUTE.fullmatch(route)
            if (
                route
                in {
                    "/api/v1/videos",
                    "/api/v1/intelligence",
                    "/api/v1/sources",
                    "/api/v1/topics",
                    "/api/v1/saved-intelligence",
                    "/api/v1/dashboard",
                }
                or detail_match is not None
                or evidence_match is not None
                or source_detail_match is not None
                or topic_detail_match is not None
                or intel_detail_match is not None
            ):
                try:
                    if route == "/api/v1/videos":
                        if parsed_url.query:
                            page_limit, page_offset, search_q = _parse_videos_query(path)
                            cache_key = (
                                f"{route}?limit={page_limit}&offset={page_offset}"
                                f"&q={quote(search_q, safe='')}"
                            )
                            return HTTPStatus.OK, self._cached_or_compute(
                                cache_key,
                                lambda: self._fast_get_videos(
                                    limit=page_limit,
                                    offset=page_offset,
                                    search_query=search_q,
                                    include_pagination=True,
                                ),
                                include_da_route=True,
                            )
                        return HTTPStatus.OK, self._cached_or_compute(
                            route, self._fast_get_videos, include_da_route=True
                        )
                    if route == "/api/v1/intelligence":
                        return HTTPStatus.OK, self._cached_or_compute(
                            route, self._fast_get_intelligence, include_da_route=False
                        )
                    if route == "/api/v1/sources":
                        return HTTPStatus.OK, self._cached_or_compute(
                            route, self._fast_get_sources, include_da_route=False
                        )
                    if route == "/api/v1/topics":
                        return HTTPStatus.OK, self._cached_or_compute(
                            route, self._fast_get_topics, include_da_route=False
                        )
                    if route == "/api/v1/saved-intelligence":
                        cache_key = (
                            f"{route}?{parsed_url.query}"
                            if parsed_url.query
                            else route
                        )
                        return HTTPStatus.OK, self._cached_or_compute(
                            cache_key,
                            lambda: self._fast_get_saved_intelligence(path),
                            include_da_route=False,
                        )
                    if route == "/api/v1/dashboard":
                        return HTTPStatus.OK, self._cached_or_compute(
                            route, self._fast_get_dashboard, include_da_route=False
                        )
                    if detail_match is not None:
                        vid = detail_match[1]
                        return HTTPStatus.OK, self._cached_or_compute(
                            route,
                            lambda: self._fast_get_video_detail(vid),
                            include_da_route=True,
                        )
                    if evidence_match is not None:
                        vid = evidence_match[1]
                        target_eid = (
                            _parse_video_evidence_query(path) if parsed_url.query else None
                        )
                        ev_cache_key = (
                            f"{route}?evidence_id={target_eid}"
                            if target_eid is not None
                            else route
                        )
                        return HTTPStatus.OK, self._cached_or_compute(
                            ev_cache_key,
                            lambda: self._fast_get_video_evidence(
                                vid, target_evidence_id=target_eid
                            ),
                            include_da_route=False,
                        )
                    if source_detail_match is not None:
                        sid = source_detail_match[1]
                        return HTTPStatus.OK, self._cached_or_compute(
                            route,
                            lambda: self._fast_get_source_detail(sid),
                            include_da_route=True,
                        )
                    if topic_detail_match is not None:
                        tid = topic_detail_match[1]
                        return HTTPStatus.OK, self._cached_or_compute(
                            route,
                            lambda: self._fast_get_topic_detail(tid),
                            include_da_route=False,
                        )
                    assert intel_detail_match is not None
                    iid = intel_detail_match[1]
                    return HTTPStatus.OK, self._cached_or_compute(
                        route,
                        lambda: self._fast_get_intelligence_detail(iid),
                        include_da_route=False,
                    )
                except OfflineError as error:
                    return HTTPStatus.CONFLICT, {
                        "error": {
                            "code": error.code,
                            "message": "Local transcription is unavailable or could not complete.",
                        }
                    }
                except ApiError:
                    raise
                except IntegrityConflict as error:
                    raise ApiError(
                        HTTPStatus.CONFLICT,
                        "CONFLICT",
                        "Preference or feedback command conflicts with existing history.",
                    ) from error
                except CredentialStoreError:
                    raise ApiError(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "CREDENTIAL_STORE_UNAVAILABLE",
                        "System credential store is unavailable.",
                    ) from None
                except BackupRestoreError as error:
                    raise ApiError(
                        HTTPStatus.CONFLICT,
                        "BACKUP_RESTORE_REJECTED",
                        str(error),
                    ) from error
                except (ValueError, KeyError) as error:
                    raise ApiError(
                        HTTPStatus.UNPROCESSABLE_ENTITY,
                        "VALIDATION_ERROR",
                        "Request values are invalid or unavailable.",
                    ) from error
        is_check_stale = method == "POST" and route == "/api/v1/sources/check-stale"
        if method not in {"GET", "HEAD"} and not is_check_stale:
            self._bump_mutation_epoch()
        mutated = method not in {"GET", "HEAD"} and not is_check_stale
        try:
            if method in {"GET", "HEAD"}:
                status_code, resp_payload = cast(
                    tuple[int, dict[str, object]],
                    self._run_with_sqlite_retry(
                        lambda: self._inner.handle(method, path, body)
                    ),
                )
            else:
                status_code, resp_payload = self._inner.handle(method, path, body)
            if is_check_stale and (
                status_code != HTTPStatus.ACCEPTED or bool(resp_payload.get("checks"))
            ):
                mutated = True
            if (
                method == "GET"
                and status_code == HTTPStatus.OK
                and self._workspace_hub.has_sidecar_db()
            ):
                if route == "/api/v1/settings":
                    resp_payload = {
                        **resp_payload,
                        "workspace_ai": self._workspace_hub.get_settings(),
                    }
            return status_code, resp_payload
        finally:
            if mutated:
                self._bump_mutation_epoch()

    def _read_saved_intelligence_ids(
        self, conn: sqlite3.Connection | None = None
    ) -> list[str]:
        own_conn = conn is None
        active_conn = (
            self._inner._repository._connect(read_only=True) if conn is None else conn
        )
        try:
            rows = active_conn.execute(
                "SELECT intelligence_id FROM saved_intelligences "
                "ORDER BY saved_at DESC, intelligence_id ASC LIMIT 200"
            ).fetchall()
            return [str(r[0]) for r in rows]
        except sqlite3.Error:
            return []
        finally:
            if own_conn:
                active_conn.close()

    def _filter_superseded_dashboard_attention(
        self,
        raw_items: object,
        *,
        conn: sqlite3.Connection | None = None,
        policy_svc: Any = None,
    ) -> list[dict[str, object]]:
        if not isinstance(raw_items, list):
            return []
        eff_policy_svc = (
            policy_svc
            if policy_svc is not None
            else getattr(self._inner, "_source_policy_service", None)
        )
        own_conn = conn is None
        active_conn = (
            self._inner._repository._connect(read_only=True) if conn is None else conn
        )
        try:
            briefs_map = self._workspace_hub.get_video_briefs_map(
                include_markdown=False,
                repo_conn=active_conn,
            )
            kept: list[dict[str, object]] = []
            for raw_item in raw_items:
                if not isinstance(raw_item, dict):
                    continue
                item = dict(raw_item)
                source_id = item.get("source_id")
                src_row = (
                    active_conn.execute(
                        "SELECT source_type, display_name, video_id, canonical_url, enabled "
                        "FROM source_subscriptions WHERE source_id = ?",
                        (source_id,),
                    ).fetchone()
                    if isinstance(source_id, str) and source_id
                    else None
                )
                if src_row is not None:
                    if int(src_row["enabled"]) == 0:
                        continue
                    item["source_type"] = str(src_row["source_type"])
                    if src_row["video_id"] is not None:
                        item["video_id"] = str(src_row["video_id"])
                    disp = (
                        str(src_row["display_name"]).strip()
                        if src_row["display_name"] is not None
                        else ""
                    )
                    if disp:
                        item["source_label"] = disp
                    elif src_row["video_id"] is not None:
                        item["source_label"] = f"YouTube 视频 ({src_row['video_id']})"
                    elif src_row["canonical_url"] is not None:
                        item["source_label"] = str(src_row["canonical_url"])
                if item.get("attention_reason") != "EXECUTION_CONDITION_UNRESOLVED":
                    kept.append(item)
                    continue
                run_id = item.get("run_id")
                if not isinstance(source_id, str) or not isinstance(run_id, str):
                    kept.append(item)
                    continue
                child_states = [
                    str(r[0])
                    for r in active_conn.execute(
                        "SELECT state FROM source_run_video_executions WHERE run_id = ?",
                        (run_id,),
                    ).fetchall()
                ]
                if any(
                    st not in {"COMPLETED", "FAILED", "SKIPPED"} for st in child_states
                ):
                    kept.append(item)
                    continue
                has_focus = False
                if eff_policy_svc is not None:
                    try:
                        eff_policy = eff_policy_svc.effective_policy(source_id)
                        has_focus = bool(getattr(eff_policy, "focus_rules", ()))
                    except Exception:
                        has_focus = False
                if has_focus and child_states:
                    continue
                linked_vids = [
                    str(r[0])
                    for r in active_conn.execute(
                        "SELECT video_id FROM source_video_links WHERE source_id = ?",
                        (source_id,),
                    ).fetchall()
                ]
                if linked_vids and all(vid in briefs_map for vid in linked_vids):
                    continue
                kept.append(item)
            return kept
        finally:
            if own_conn:
                active_conn.close()

    def _fast_get_sources(self) -> dict[str, object]:
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                sources_dto = [
                    ctx.source_projection(source) for source in ctx.sources()
                ]
                resp_payload: dict[str, object] = {"sources": sources_dto}
                if self._workspace_hub.has_sidecar_db():
                    resp_payload["ai_signal_by_source"] = (
                        self._workspace_hub.compute_source_ai_signals(
                            sources_dto, repo_conn=conn
                        )
                    )
                return resp_payload
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_source_detail(self, source_id: str) -> dict[str, object]:
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                source = ctx.source_by_id(source_id)
                if source is None:
                    raise ApiError(
                        HTTPStatus.NOT_FOUND, "NOT_FOUND", "Source was not found."
                    )
                effective_policy, source_policy_revision = (
                    ctx.policy_service().policy_snapshot(source.source_id)
                )
                all_schedules = ctx.snap_repo.list_automation_schedules()
                target_schedules = [
                    item
                    for item in all_schedules
                    if item.target_id == source.source_id
                ]
                completed_runs = (
                    ctx.snap_repo.list_automation_runs(limit=100)
                    if target_schedules
                    else ()
                )
                recent_records = ctx.snap_repo.list_source_videos(
                    source.source_id, limit=10
                )
                for v_rec in recent_records:
                    ctx.snap_repo._videos.setdefault(v_rec.video_id, v_rec)
                shared_da: tuple[str, str | None] | None = None
                da_service = self._inner._deep_analysis_service
                if (
                    da_service is not None
                    and recent_records
                    and da_service._capability.execution_route() is None
                ):
                    da_status = da_service.status(content_id=recent_records[0].video_id)
                    shared_da = (da_status.availability.value, da_status.reason)
                recent_videos: list[dict[str, object]] = []
                for video in recent_records:
                    decision = ctx.snap_repo.current_filter_decision(
                        source.source_id, video.video_id
                    )
                    recent_videos.append(
                        {
                            "video_id": video.video_id,
                            "title": video.title,
                            "published_at": _timestamp(video.published_at),
                            "processing_status": ctx.video_dto_with_deep_analysis(
                                video, shared_da_status=shared_da
                            )["processing_status"],
                            "filter": None
                            if decision is None
                            else _filter_decision_dto(decision),
                            "navigation": {"video_id": video.video_id},
                        }
                    )
                source_runs = [
                    _source_run_dto(run)
                    for run in ctx.snap_repo.list_source_runs()
                    if run.source_id == source.source_id
                ][-20:]
                return {
                    "source": ctx.source_projection(source),
                    "policy": _source_policy_dto(effective_policy),
                    "policy_modes": {
                        "focus": "INHERIT"
                        if source_policy_revision is None
                        else source_policy_revision.focus_mode.value,
                        "ignore": "INHERIT"
                        if source_policy_revision is None
                        else source_policy_revision.ignore_mode.value,
                        "style": "INHERIT"
                        if source_policy_revision is None
                        else source_policy_revision.distillation_style_mode.value,
                    },
                    "schedules": [
                        ctx.schedule_dto(item, completed_runs=completed_runs)
                        for item in target_schedules
                    ],
                    "recent_videos": recent_videos,
                    "source_runs": source_runs,
                }
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_topics(self) -> dict[str, object]:
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                topics = ctx.snap_repo.list_topics()
                resp_payload: dict[str, object] = {
                    "topics": [
                        _topic_dto(ctx.read_topic(topic.topic_id)) for topic in topics
                    ]
                }
                if self._workspace_hub.has_sidecar_db():
                    resp_payload = self._workspace_hub.enrich_topics_list_dto(
                        resp_payload, repo_conn=conn
                    )
                return resp_payload
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_topic_detail(self, topic_id: str) -> dict[str, object]:
        if not topic_id or "/" in topic_id:
            raise ApiError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "Route was not found.")
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                resp_payload: dict[str, object] = {
                    "topic": _topic_dto(ctx.read_topic(topic_id))
                }
                if self._workspace_hub.has_sidecar_db():
                    resp_payload = self._workspace_hub.enrich_topic_detail_dto(
                        resp_payload, repo_conn=conn
                    )
                return resp_payload
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_intelligence_detail(
        self, intelligence_id: str
    ) -> dict[str, object]:
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                projected = ctx.intelligence_projection(intelligence_id)
                if self._workspace_hub.has_sidecar_db():
                    projected = self._attach_linked_topics_to_intelligence(
                        conn, [projected]
                    )[0]
                return {"intelligence": projected}
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_saved_intelligence(self, path: str) -> dict[str, object]:
        query = parse_qs(
            urlparse(path).query, keep_blank_values=True, max_num_fields=3
        )
        if set(query) - {"limit", "after_id", "after_saved_at"} or any(
            len(v) != 1 for v in query.values()
        ):
            raise ValueError("unsupported Saved query")
        limit = int(query.get("limit", ["100"])[0])
        after = None
        if "after_id" in query or "after_saved_at" in query:
            if "after_id" not in query or "after_saved_at" not in query:
                raise ValueError("incomplete Saved cursor")
            after = SavedIntelligenceRecord(
                query["after_id"][0],
                self._inner._utc_timestamp(
                    {"saved_at": query["after_saved_at"][0]}, "saved_at"
                ),
            )
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                page = ctx.saved_service().list_saved(limit=limit, after=after)
                return {
                    "saved": [_saved_item_dto(item) for item in page.items],
                    "next_cursor": None
                    if page.next_cursor is None
                    else _saved_relation_dto(page.next_cursor),
                }
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_dashboard(self) -> dict[str, object]:
        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                sources = ctx.sources()
                source_runs = ctx.snap_repo.list_source_runs()
                current_ids = ctx.snap_repo.list_current_intelligence_ids(limit=5)
                topics = ctx.snap_repo.list_topics()
                schedules = ctx.snap_repo.list_automation_schedules()
                next_sched = next(
                    (
                        item
                        for item in schedules
                        if item.enabled and item.frequency is not ScheduleFrequency.MANUAL
                    ),
                    None,
                )
                completed_runs = (
                    ()
                    if next_sched is None
                    else ctx.snap_repo.list_automation_runs(limit=100)
                )
                resp_payload: dict[str, object] = {
                    "intelligence": [
                        ctx.intelligence_projection(iid) for iid in current_ids
                    ],
                    "pinned_topics": [
                        _topic_dto(ctx.read_topic(topic.topic_id))
                        for topic in topics
                        if topic.pinned
                    ],
                    "weekly_v1": [
                        self._inner._weekly_v1_dto(item)
                        for item in ctx.weekly_service().list_finalized()[:3]
                    ],
                    "needs_attention": [
                        _source_run_dto(run)
                        for run in source_runs
                        if run.attention_reason is not None
                        or run.state.value == "NEEDS_ATTENTION"
                    ][:10],
                    "operations": {
                        "source_count": len(sources),
                        "next_scheduled_run": None
                        if next_sched is None
                        else ctx.schedule_dto(
                            next_sched, completed_runs=completed_runs
                        ),
                    },
                }
                if self._workspace_hub.has_sidecar_db():
                    wb = self._workspace_hub.get_latest_weekly_brief(
                        repo_conn=conn
                    ).get("weekly_brief")
                    all_current_ids = ctx.snap_repo.list_current_intelligence_ids(
                        limit=100
                    )
                    top_intel = self._sort_enriched_intelligence_by_recency(
                        self._attach_linked_topics_to_intelligence(
                            conn,
                            [
                                ctx.intelligence_projection(iid)
                                for iid in all_current_ids
                            ],
                        )
                    )[:5]
                    filtered_attention = self._filter_superseded_dashboard_attention(
                        resp_payload.get("needs_attention"),
                        conn=conn,
                        policy_svc=ctx.policy_service(),
                    )
                    enriched_pinned = self._workspace_hub.enrich_topics_items(
                        resp_payload.get("pinned_topics"),
                        repo_conn=conn,
                    )
                    resp_payload = {
                        **resp_payload,
                        "intelligence": top_intel,
                        "pinned_topics": enriched_pinned,
                        "needs_attention": filtered_attention,
                        "saved_intelligence_ids": self._read_saved_intelligence_ids(
                            conn
                        ),
                        "workspace_sync_status": self._workspace_hub.get_sync_status(
                            repo_conn=conn
                        ),
                        "demo_mode": self._workspace_hub.is_demo_showcase_workspace(),
                    }
                    if wb is not None:
                        resp_payload["workspace_weekly_brief"] = wb
                elif self._workspace_hub.is_demo_showcase_workspace():
                    resp_payload["demo_mode"] = True
                return resp_payload
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_videos(
        self,
        *,
        limit: int = 200,
        offset: int = 0,
        search_query: str = "",
        include_pagination: bool = False,
    ) -> dict[str, object]:
        repo = self._inner._repository
        clean_q = search_query.strip()
        brief_match_ids = (
            sorted(self._workspace_hub.search_brief_video_ids(clean_q))
            if clean_q
            else []
        )
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                if not clean_q:
                    videos = [
                        repo._video_from_row(row)
                        for row in conn.execute(
                            "SELECT * FROM videos ORDER BY updated_at DESC, video_id LIMIT ? OFFSET ?",
                            (limit, offset),
                        )
                    ]
                    total_count = 0
                    if include_pagination:
                        count_fn = getattr(repo, "count_videos_in_connection", None)
                        total_count = (
                            int(count_fn(conn))
                            if callable(count_fn)
                            else int(
                                conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]
                            )
                        )
                else:
                    lower_q = clean_q.lower()
                    like_pat = f"%{_escape_sql_like(lower_q)}%"
                    clauses = [
                        "LOWER(video_id) LIKE ? ESCAPE '\\'",
                        "LOWER(COALESCE(title, '')) LIKE ? ESCAPE '\\'",
                        "LOWER(COALESCE(channel_name, '')) LIKE ? ESCAPE '\\'",
                        "LOWER(COALESCE(source_url, '')) LIKE ? ESCAPE '\\'",
                    ]
                    params: list[object] = [like_pat, like_pat, like_pat, like_pat]
                    for i in range(0, len(brief_match_ids), 400):
                        chunk = brief_match_ids[i : i + 400]
                        placeholders = ", ".join("?" for _ in chunk)
                        clauses.append(f"video_id IN ({placeholders})")
                        params.extend(chunk)
                    where_sql = " OR ".join(clauses)
                    total_count = int(
                        conn.execute(
                            f"SELECT COUNT(*) FROM videos WHERE {where_sql}",  # noqa: S608
                            params,
                        ).fetchone()[0]
                    )
                    videos = [
                        repo._video_from_row(row)
                        for row in conn.execute(
                            f"SELECT * FROM videos WHERE {where_sql} "  # noqa: S608
                            "ORDER BY updated_at DESC, video_id LIMIT ? OFFSET ?",
                            [*params, limit, offset],
                        )
                    ]
                videos_by_id = {video.video_id: video for video in videos}
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    videos_by_id=videos_by_id,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                    note_projection_memo=self._note_projection_memo,
                    note_memo_token=self._note_memo_token(),
                )
                shared_da: tuple[str, str | None] | None = None
                da_service = self._inner._deep_analysis_service
                resolved_route, memo_shared_da = self._current_da_resolution()
                if (
                    da_service is not None
                    and videos
                    and resolved_route is None
                ):
                    if memo_shared_da is not None:
                        shared_da = memo_shared_da
                    else:
                        da_status = da_service.status(content_id=videos[0].video_id)
                        shared_da = (da_status.availability.value, da_status.reason)
                projected = [
                    ctx.video_dto_with_deep_analysis(
                        video, shared_da_status=shared_da
                    )
                    for video in videos
                ]
                if not include_pagination and not clean_q:
                    next_local_av_ids = tuple(
                        str(item["video_id"])
                        for item in projected
                        if item.get("provider") == "LOCAL"
                        and item.get("media_kind") in {"AUDIO", "VIDEO"}
                    )
                    with self._cache_lock:
                        self._local_av_ids = next_local_av_ids
                briefs_map = self._workspace_hub.get_video_briefs_map_for_ids(
                    [str(item["video_id"]) for item in projected],
                    include_markdown=False,
                )
                if briefs_map:
                    projected = [
                        self._workspace_hub.enrich_video_list_item(item, brief)
                        if (brief := briefs_map.get(str(item["video_id"]))) is not None
                        else item
                        for item in projected
                    ]
                pending_work = ctx.pending_content_work() if offset == 0 else []
                if clean_q and pending_work:
                    lower_q = clean_q.lower()
                    pending_work = [
                        item
                        for item in pending_work
                        if lower_q
                        in " ".join(
                            str(item.get(k) or "")
                            for k in ("video_id", "title", "channel_name", "source_url")
                        ).lower()
                    ]
                items = projected + pending_work
                if include_pagination:
                    pagination: dict[str, object] = {
                        "limit": limit,
                        "offset": offset,
                        "total_count": total_count,
                        "returned_count": len(projected),
                        "has_more": (offset + len(projected)) < total_count,
                    }
                    if clean_q:
                        pagination["q"] = clean_q
                    return {
                        "videos": items,
                        "pagination": pagination,
                    }
                return {"videos": items}
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_intelligence(self) -> dict[str, object]:
        repo = self._inner._repository
        custom_latest_exec = "latest_distillation_execution_for_video" in repo.__dict__
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                current_ids = [
                    str(row["intelligence_id"])
                    for row in conn.execute(
                        "SELECT intelligence_id FROM intelligences "
                        "WHERE current_revision_id IS NOT NULL "
                        "ORDER BY created_at DESC, intelligence_id ASC LIMIT 100"
                    )
                ]
                top_videos = [
                    repo._video_from_row(row)
                    for row in conn.execute(
                        "SELECT * FROM videos ORDER BY updated_at DESC, video_id LIMIT 100"
                    )
                ]
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    videos_by_id={v.video_id: v for v in top_videos},
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                    note_projection_memo=self._note_projection_memo,
                    note_memo_token=self._note_memo_token(),
                )
                intelligence = [
                    ctx.intelligence_projection(intelligence_id)
                    for intelligence_id in current_ids
                ]
                checkpoint_video_ids = {
                    str(row[0])
                    for row in conn.execute(
                        "SELECT DISTINCT video_id FROM distillation_execution_checkpoints"
                    )
                }
                exec_lookup = (
                    repo.latest_distillation_execution_for_video
                    if custom_latest_exec
                    else ctx.snap_repo.latest_distillation_execution_for_video
                )
                activity: list[dict[str, object]] = []
                for video in top_videos:
                    if custom_latest_exec or video.video_id in checkpoint_video_ids:
                        execution = exec_lookup(video.video_id)
                        if execution is not None and execution.status != "SUCCEEDED":
                            activity.append(
                                {
                                    "video_id": video.video_id,
                                    "title": video.title,
                                    **self._inner._distillation_execution_dto(execution),
                                }
                            )
                seen: set[str] = {str(item["video_id"]) for item in activity}
                child_rows = conn.execute(
                    "SELECT child.video_id, v.title, child.state "
                    "FROM source_runs AS r "
                    "JOIN source_subscriptions AS s ON s.source_id = r.source_id "
                    "JOIN source_run_video_executions AS child ON child.run_id = r.run_id "
                    "JOIN videos AS v ON v.video_id = child.video_id "
                    "WHERE s.processing_policy = 'STANDARD_INTELLIGENCE' "
                    "AND child.distillation_execution_id IS NULL "
                    "AND child.state NOT IN ('COMPLETED', 'SKIPPED') "
                    "ORDER BY r.created_at ASC, r.run_id ASC, child.video_id ASC"
                ).fetchall()
                for child_row in child_rows:
                    vid = str(child_row["video_id"])
                    if vid in seen:
                        continue
                    state_value = SourceRunChildState(str(child_row["state"])).value
                    activity.append(
                        {
                            "video_id": vid,
                            "title": str(child_row["title"]),
                            "status": state_value,
                        }
                    )
                    seen.add(vid)

                tracked_std_sources = [
                    str(row[0])
                    for row in conn.execute(
                        "SELECT s.source_id FROM source_subscriptions AS s "
                        "WHERE s.processing_policy = 'STANDARD_INTELLIGENCE' "
                        "AND EXISTS ("
                        "  SELECT 1 FROM source_tracking_state AS t WHERE t.source_id = s.source_id"
                        ") "
                        "ORDER BY s.created_at DESC, s.source_id"
                    )
                ]
                if tracked_std_sources:
                    for source_id in tracked_std_sources:
                        src_videos = [
                            repo._video_from_row(row)
                            for row in conn.execute(
                                "SELECT v.* FROM source_video_links AS link "
                                "JOIN videos AS v ON v.video_id = link.video_id "
                                "WHERE link.source_id = :source_id "
                                "ORDER BY link.discovered_at DESC, v.video_id DESC LIMIT 100",
                                {"source_id": source_id},
                            )
                        ]
                        for video in src_videos:
                            if video.video_id in seen:
                                continue
                            ctx.snap_repo._videos.setdefault(video.video_id, video)
                            has_exec = False
                            if custom_latest_exec or video.video_id in checkpoint_video_ids:
                                has_exec = exec_lookup(video.video_id) is not None
                            if (
                                not has_exec
                                and ctx.manual_content_source(video.video_id) is None
                            ):
                                activity.append(
                                    {
                                        "video_id": video.video_id,
                                        "title": video.title,
                                        "status": "WAITING_CONTENT",
                                    }
                                )
                                seen.add(video.video_id)
                if self._workspace_hub.has_sidecar_db():
                    intelligence = self._sort_enriched_intelligence_by_recency(
                        self._attach_linked_topics_to_intelligence(
                            conn, intelligence
                        )
                    )
                    if activity:
                        activity = self._filter_superseded_intelligence_activity(
                            conn, intelligence, activity
                        )
                return {"intelligence": intelligence, "activity": activity}
            finally:
                conn.rollback()
        finally:
            conn.close()

    @staticmethod
    def _sort_enriched_intelligence_by_recency(
        items: Sequence[dict[str, object]],
    ) -> list[dict[str, object]]:
        available = [
            item
            for item in items
            if item.get("status") == "AVAILABLE" and item.get("trusted") is True
        ]
        other = [
            item
            for item in items
            if not (item.get("status") == "AVAILABLE" and item.get("trusted") is True)
        ]
        available.sort(
            key=lambda item: (
                str(item.get("effective_published_at") or ""),
                str(item.get("intelligence_id") or ""),
            ),
            reverse=True,
        )
        return available + other

    def _attach_linked_topics_to_intelligence(
        self,
        conn: sqlite3.Connection,
        items: Sequence[Mapping[str, object]],
    ) -> list[dict[str, object]]:
        available_ids = [
            str(item["intelligence_id"])
            for item in items
            if item.get("status") == "AVAILABLE"
            and item.get("trusted") is True
            and isinstance(item.get("intelligence_id"), str)
            and str(item["intelligence_id"]).strip()
        ]
        topics_by_intel: dict[str, list[dict[str, str]]] = {}
        intel_created_by_id: dict[str, str] = {}
        video_dates_by_id: dict[str, tuple[str | None, str | None, str | None]] = {}
        if available_ids:
            placeholders = ",".join("?" for _ in available_ids)
            rows = conn.execute(
                f"SELECT tm.intelligence_id, t.topic_id, t.name "
                f"FROM topic_memberships tm "
                f"JOIN topics t ON t.topic_id = tm.topic_id "
                f"WHERE tm.intelligence_id IN ({placeholders}) "
                f"AND t.lifecycle = 'ACTIVE' "
                f"ORDER BY t.pinned DESC, t.name ASC, t.topic_id ASC",
                tuple(available_ids),
            ).fetchall()
            seen_pairs: set[tuple[str, str]] = set()
            for row in rows:
                intel_id = str(row[0])
                topic_id = str(row[1])
                topic_name = str(row[2])
                if (intel_id, topic_id) in seen_pairs:
                    continue
                seen_pairs.add((intel_id, topic_id))
                topics_by_intel.setdefault(intel_id, []).append(
                    {"topic_id": topic_id, "name": topic_name}
                )
            for row in conn.execute(
                f"SELECT intelligence_id, created_at FROM intelligences "
                f"WHERE intelligence_id IN ({placeholders})",
                tuple(available_ids),
            ).fetchall():
                if row[1] is not None:
                    intel_created_by_id[str(row[0])] = str(row[1])
        video_ids: list[str] = []
        seen_vids: set[str] = set()
        for item in items:
            if item.get("status") != "AVAILABLE" or item.get("trusted") is not True:
                continue
            card = item.get("card")
            vid = card.get("video_id") if isinstance(card, Mapping) else None
            if isinstance(vid, str) and vid.strip() and vid not in seen_vids:
                seen_vids.add(vid)
                video_ids.append(vid)
        if video_ids:
            v_placeholders = ",".join("?" for _ in video_ids)
            for row in conn.execute(
                f"SELECT video_id, published_at, discovered_at, updated_at "
                f"FROM videos WHERE video_id IN ({v_placeholders})",
                tuple(video_ids),
            ).fetchall():
                video_dates_by_id[str(row[0])] = (
                    None if row[1] is None else str(row[1]),
                    None if row[2] is None else str(row[2]),
                    None if row[3] is None else str(row[3]),
                )
        enriched: list[dict[str, object]] = []
        for item in items:
            copied = dict(item)
            if (
                copied.get("status") == "AVAILABLE"
                and copied.get("trusted") is True
                and isinstance(copied.get("intelligence_id"), str)
            ):
                iid = str(copied["intelligence_id"])
                copied["linked_topics"] = topics_by_intel.get(iid, [])
                card = copied.get("card")
                vid = card.get("video_id") if isinstance(card, Mapping) else None
                pub_at, disc_at, upd_at = (
                    video_dates_by_id.get(str(vid), (None, None, None))
                    if isinstance(vid, str) and vid.strip()
                    else (None, None, None)
                )
                created_at = intel_created_by_id.get(iid)
                copied["effective_published_at"] = (
                    pub_at or disc_at or created_at or upd_at
                )
            enriched.append(copied)
        return enriched

    def _filter_superseded_intelligence_activity(
        self,
        conn: sqlite3.Connection,
        intelligence: Sequence[Mapping[str, object]],
        activity: Sequence[dict[str, object]],
    ) -> list[dict[str, object]]:
        available_vids: set[str] = set()
        for item in intelligence:
            if item.get("status") != "AVAILABLE" or item.get("trusted") is not True:
                continue
            card = item.get("card")
            if isinstance(card, dict) and isinstance(card.get("video_id"), str):
                available_vids.add(str(card["video_id"]))
            prov = item.get("source_provenance")
            if isinstance(prov, list):
                for p in prov:
                    if isinstance(p, dict) and isinstance(p.get("content_id"), str):
                        available_vids.add(str(p["content_id"]))
        briefs_map = self._workspace_hub.get_video_briefs_map(
            include_markdown=False,
            check_repo=False,
        )
        active_statuses = {
            "RUNNING",
            "PENDING",
            "FETCHING",
            "READING_CAPTIONS",
            "ORGANIZING",
            "WAITING_MODEL",
        }
        kept: list[dict[str, object]] = []
        for act in activity:
            vid = str(act.get("video_id") or "")
            status = str(act.get("status") or "")
            if act.get("can_cancel") is True or status in active_statuses:
                kept.append(act)
                continue
            if vid and vid in available_vids:
                continue
            brief = briefs_map.get(vid) if vid else None
            if brief is not None:
                if bool(brief.get("is_short_noise")) or (
                    brief.get("recommendation_tier") == "SKIP_NOISE"
                ):
                    continue
                if brief.get("source_basis") == "METADATA_ONLY":
                    has_timed = (
                        conn.execute(
                            "SELECT 1 FROM timed_transcripts WHERE video_id = ? LIMIT 1",
                            (vid,),
                        ).fetchone()
                        is not None
                    )
                    has_active_job = (
                        conn.execute(
                            "SELECT 1 FROM jobs WHERE video_id = ? "
                            "AND status IN ('PENDING', 'RUNNING') LIMIT 1",
                            (vid,),
                        ).fetchone()
                        is not None
                    )
                    if not has_timed and not has_active_job:
                        continue
            kept.append(act)
        return kept

    def _fast_get_video_detail(self, video_id: str) -> dict[str, object]:
        repo = self._inner._repository
        custom_latest_exec = "latest_distillation_execution_for_video" in repo.__dict__
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                video = ctx.snap_repo.get_video(video_id)
                if video is None:
                    pending = next(
                        (
                            item
                            for item in ctx.pending_content_work()
                            if item["video_id"] == video_id
                        ),
                        None,
                    )
                    if pending is not None:
                        return {
                            "video": pending,
                            "transcript": {"status": "NOT_AVAILABLE"},
                            "note": {"v2": {"status": "UNAVAILABLE"}},
                            "scoring": {"status": "NOT_AVAILABLE"},
                            "intelligence_result": self._inner._distillation_execution_dto(
                                None
                            ),
                            "history": [],
                            "cloud_intelligence_available": False,
                        }
                    raise ApiError(
                        HTTPStatus.NOT_FOUND, "NOT_FOUND", "Video was not found."
                    )
                manual_source = ctx.manual_content_source(video.video_id)
                has_checkpoint = (
                    conn.execute(
                        "SELECT 1 FROM distillation_execution_checkpoints WHERE video_id = ? LIMIT 1",
                        (video.video_id,),
                    ).fetchone()
                    is not None
                )
                latest_exec = (
                    repo.latest_distillation_execution_for_video(video.video_id)
                    if (custom_latest_exec or has_checkpoint)
                    else None
                )
                pending_synth_ids = [
                    str(row[0])
                    for row in conn.execute(
                        "SELECT execution_id FROM distillation_execution_checkpoints "
                        "WHERE video_id=? AND status='PENDING' AND invocation_count=0 "
                        "AND execution_id LIKE 'distillation:system-synthesis-%'",
                        (video.video_id,),
                    )
                ]
                pending_synth = [
                    self._inner._distillation_execution_dto(execution)
                    for identity in pending_synth_ids
                    if (execution := repo.get_distillation_execution(identity))
                    is not None
                ]
                waiting_execs = (
                    [
                        self._inner._distillation_execution_dto(wait)
                        for wait in repo.list_waiting_model_executions_for_video(
                            video.video_id
                        )
                    ]
                    if has_checkpoint
                    else []
                )
                detail_payload: dict[str, object] = {
                    "video": ctx.video_dto_with_deep_analysis(video),
                    "scoring": self._inner._scoring_projection(video.video_id),
                    "transcript": ctx.transcript_projection(video),
                    "note": ctx.note_projection(video.video_id),
                    "intelligence_result": self._inner._distillation_execution_dto(
                        latest_exec
                    ),
                    "manual_intelligence_eligible": manual_source is not None,
                    "local_intelligence": self._inner._content_local_intelligence_status(
                        video.video_id, manual_source
                    ),
                    "pending_synthesis_executions": pending_synth,
                    "waiting_model_executions": waiting_execs,
                    "cloud_intelligence_available": (
                        self._inner._cloud_execution_enabled
                        and video.provider == "YOUTUBE"
                        and self._inner._cloud_intelligence_qualified
                        and self._inner._cloud_credential_available
                    ),
                    "history": self._inner._history_projection(video.video_id),
                }
                brief = self._workspace_hub.get_video_brief(video.video_id)
                if brief is not None:
                    detail_payload = self._workspace_hub.enrich_video_detail(
                        detail_payload, brief
                    )
                visual_analysis = self._workspace_hub.get_video_visual_analysis(
                    video.video_id
                )
                if visual_analysis is not None:
                    detail_payload["visual_analysis"] = visual_analysis
                tx_job = self._workspace_hub.get_transcribe_job(video.video_id)
                if self._workspace_hub.has_sidecar_db() or tx_job is not None:
                    detail_payload["workspace_ai_capabilities"] = {
                        "ready": True,
                        "transcriber_ready": self._workspace_hub.has_media_transcriber(),
                        "transcribe_job": tx_job,
                        "visual_analysis_eligible": self._workspace_hub.is_video_visual_eligible(
                            video.video_id
                        ),
                        "ffmpeg_available": self._workspace_hub.has_ffmpeg(),
                    }
                return detail_payload
            finally:
                conn.rollback()
        finally:
            conn.close()

    def _fast_get_video_evidence(
        self, video_id: str, *, target_evidence_id: str | None = None
    ) -> dict[str, object]:
        """Single-snapshot fail-closed Evidence projection matching ``LocalApiApplication``."""

        repo = self._inner._repository
        conn = repo._connect(read_only=True)
        try:
            conn.execute("BEGIN")
            try:
                ctx = _RequestSnapshotContext(
                    self._inner,
                    conn,
                    verified_source_memo=self._verified_source_memo,
                    memo_lock=self._cache_lock,
                )
                video = ctx.snap_repo.get_video(video_id)
                if video is None:
                    raise ApiError(
                        HTTPStatus.NOT_FOUND, "NOT_FOUND", "Video was not found."
                    )
                target_language = ctx.target_output_language()
                trans_service = ctx.translation_service()

                def _to_card(
                    evidence: EvidenceRecord,
                    verified: VerifiedEvidenceText,
                    *,
                    targeted_extension: bool = False,
                ) -> dict[str, object]:
                    translated_excerpt: str | None = None
                    translated_language: str | None = None
                    translation_status = (
                        "NOT_REQUIRED"
                        if source_matches_target(evidence.language, target_language)
                        else "UNAVAILABLE"
                    )
                    if (
                        translation_status != "NOT_REQUIRED"
                        and trans_service is not None
                    ):
                        try:
                            presentation = trans_service.read(
                                evidence_id=evidence.evidence_id,
                                target_language=target_language,
                            )
                        except (IntegrityConflict, ValueError):
                            presentation = None
                        if presentation is not None:
                            translated_excerpt = presentation.translated_excerpt
                            translated_language = presentation.target_language
                            translation_status = "AVAILABLE"
                    card: dict[str, object] = {
                        "evidence_id": evidence.evidence_id,
                        "artifact_id": evidence.artifact_id,
                        "lineage_kind": evidence.lineage_kind.value,
                        "role": evidence.role.value,
                        "source_language": evidence.language,
                        "language": evidence.language,
                        "original_excerpt": verified.excerpt,
                        "translated_excerpt": translated_excerpt,
                        "translated_language": translated_language,
                        "translation_target_language": target_language,
                        "translation_status": translation_status,
                        "start_ms": verified.start_ms,
                        "end_ms": verified.end_ms,
                        "locator_type": verified.locator_type,
                        "start_offset": verified.start_offset,
                        "end_offset": verified.end_offset,
                        "start_line": verified.start_line,
                        "end_line": verified.end_line,
                        "provider": video.provider,
                        "created_at": _timestamp(evidence.created_at),
                        "source_url": video.source_url,
                    }
                    if targeted_extension:
                        card["targeted_extension"] = True
                    return card

                evidence_cards: list[dict[str, object]] = []
                seen_ids: set[str] = set()
                local_pairs = (
                    ctx.snap_repo.get_verified_local_media_evidence(video_id)
                    if video.provider in {"LOCAL", "BILIBILI"}
                    else None
                )
                local_verified = (
                    {}
                    if local_pairs is None
                    else {e.evidence_id: (e, verified) for e, verified in local_pairs}
                )
                evidence_ids = (
                    ctx.snap_repo.list_evidence_for_presentation(video_id)
                    if local_pairs is None
                    else tuple(local_verified)
                )
                for evidence_id in evidence_ids:
                    if local_pairs is None:
                        evidence = ctx.snap_repo.get_evidence(evidence_id)
                        verified = ctx.snap_repo.resolve_verified_evidence_text(
                            evidence_id
                        )
                    else:
                        evidence, verified = local_verified[evidence_id]
                    if (
                        evidence is None
                        or evidence.video_id != video_id
                        or verified is None
                        or verified.video_id != video_id
                        or verified.evidence_id != evidence_id
                    ):
                        continue
                    seen_ids.add(evidence.evidence_id)
                    evidence_cards.append(_to_card(evidence, verified))

                if target_evidence_id is None:
                    return {"evidence": evidence_cards}
                if target_evidence_id in seen_ids:
                    return {
                        "evidence": evidence_cards,
                        "target_evidence_status": "FOUND",
                        "target_evidence_id": target_evidence_id,
                    }
                target_ev = ctx.snap_repo.get_evidence(target_evidence_id)
                target_verified = ctx.snap_repo.resolve_verified_evidence_text(
                    target_evidence_id
                )
                if (
                    target_ev is not None
                    and target_verified is not None
                    and target_ev.video_id == video_id
                    and target_verified.video_id == video_id
                    and target_verified.evidence_id == target_evidence_id
                ):
                    evidence_cards.append(
                        _to_card(target_ev, target_verified, targeted_extension=True)
                    )
                    return {
                        "evidence": evidence_cards,
                        "target_evidence_status": "FOUND",
                        "target_evidence_id": target_evidence_id,
                    }
                return {
                    "evidence": evidence_cards,
                    "target_evidence_status": "MISSING_OR_STALE",
                    "target_evidence_id": target_evidence_id,
                    "target_evidence_reason": "该引用对应的原文片段已不存在或源文件已变更，无法精确定位该条出处。",
                }
            finally:
                conn.rollback()
        finally:
            conn.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _raise_open_file_limit(target_soft: int = 65536) -> None:
    if _resource is None:
        return
    try:
        soft, hard = _resource.getrlimit(_resource.RLIMIT_NOFILE)
        desired = (
            target_soft
            if hard == _resource.RLIM_INFINITY or hard < 0
            else min(target_soft, hard)
        )
        if desired > soft:
            _resource.setrlimit(_resource.RLIMIT_NOFILE, (desired, hard))
    except (OSError, ValueError, AttributeError):
        return


def diagnose_vault_root_error(config: AppConfig, err: OSError) -> bool:
    """Print an actionable vault_root diagnostic when storage.vault_root is missing."""

    vault_path = Path(config.settings.storage.vault_root)
    if vault_path.is_dir():
        return False
    print(
        f"ERROR: Configured storage.vault_root does not exist: {vault_path} ({err}).\n"
        "  Edit config/settings.yaml to point storage.vault_root to an existing Obsidian vault directory,\n"
        "  or launch the zero-config local workspace with: uv run youtube-intel start",
        file=sys.stderr,
    )
    return True


def run_fast_read_server_loop(
    *,
    compose_runtime: Callable[[], LocalSourceRunRuntime],
    port: int,
    static_dir: Path | None = None,
    native_import_origins: Sequence[str] = (),
    native_picker_executable: Path | None = None,
    hub_factory: Callable[[LocalSourceRunRuntime], WorkspaceIntelligenceHub] | None = None,
    on_listening: Callable[[LocalSourceRunRuntime, FastReadApiApplication], None] | None = None,
) -> ExitCode:
    """Serve ``FastReadApiApplication`` with cache warmup, local auto-sync, and restart handling."""

    _raise_open_file_limit()
    stop_requested = False
    first_start = True
    while True:
        composition = compose_runtime()
        if native_import_origins:
            if native_picker_executable is None:
                raise ValueError("Native import requires its prepared selector")
            composition.application.enable_native_import(
                tuple(native_import_origins),
                picker_executable=native_picker_executable,
            )
        hub = hub_factory(composition) if hub_factory is not None else None
        fast_app = FastReadApiApplication(
            composition.application,
            workspace_hub=hub,
            youtube_auth_fallback=composition.youtube_auth_fallback,
        )
        server = serve_loopback(
            cast(LocalApiApplication, fast_app),
            port=port,
            static_dir=static_dir,
        )

        def request_stop(signum: int, frame: FrameType | None) -> None:
            nonlocal stop_requested
            del signum, frame
            stop_requested = True
            threading.Thread(target=server.shutdown, daemon=True).start()

        previous_handlers = (
            {
                sig: signal.signal(sig, request_stop)
                for sig in (signal.SIGTERM, signal.SIGINT)
            }
            if threading.current_thread() is threading.main_thread()
            else {}
        )
        composition.worker.start()
        auto_sync_stop = threading.Event()

        def _warm_hot_routes() -> None:
            for warm_route in (
                "/api/v1/dashboard",
                "/api/v1/sources",
                "/api/v1/videos",
                "/api/v1/topics",
                "/api/v1/intelligence",
                "/api/v1/saved-intelligence",
                "/api/v1/workspace-ai/research/sessions",
            ):
                if auto_sync_stop.is_set():
                    return
                try:
                    fast_app.handle("GET", warm_route)
                except Exception:
                    continue

        threading.Thread(
            target=_warm_hot_routes, name="fast-read-cache-warmup", daemon=True
        ).start()

        def _auto_sync_loop() -> None:
            while not auto_sync_stop.wait(45.0):
                try:
                    if not fast_app._workspace_hub.has_sidecar_db():
                        continue
                    st = fast_app._workspace_hub.get_sync_status()
                    if int(cast(int, st.get("pending_count", 0))) <= 0:
                        continue
                    res = fast_app._workspace_hub.sync_pending_videos(
                        limit=3, background=True
                    )
                    if int(cast(int, res.get("synced_count", 0))) > 0:
                        fast_app._bump_mutation_epoch()
                        _warm_hot_routes()
                except Exception:
                    continue

        auto_sync_thread = threading.Thread(
            target=_auto_sync_loop, name="workspace-ai-auto-sync", daemon=True
        )
        auto_sync_thread.start()
        if first_start and on_listening is not None:
            first_start = False
            on_listening(composition, fast_app)
        try:
            server.serve_forever()
        finally:
            auto_sync_stop.set()
            server.server_close()
            composition.application.shutdown_native_import()
            composition.worker.stop()
            for sig, handler in previous_handlers.items():
                signal.signal(sig, handler)
        if stop_requested or not composition.backup_restore.restart_requested:
            break
    return ExitCode.OK


def run_cli_with_fast_reads(argv: Sequence[str] | None = None) -> ExitCode:
    """CLI entrypoint wrapper activating ``FastReadApiApplication`` for ``serve-api``."""

    from youtube_intel import cli
    from youtube_intel.config import ConfigError
    from youtube_intel.runtime_composition import build_local_source_run_runtime

    _raise_open_file_limit()
    effective_argv = tuple(sys.argv[1:] if argv is None else argv)
    parser = cli._build_parser()
    try:
        args = parser.parse_args(effective_argv)
        if args.command != "serve-api":
            return cli.main(effective_argv)
        cli._validate_arguments(args)
        if args.port < 1024 or args.port > 65535:
            return ExitCode.USAGE_OR_CONFIGURATION
        project_root = cli._project_root(args.project_root)
        config = cli._load_config(project_root, args.settings, args.channels)

        def _announce(_comp: LocalSourceRunRuntime, _app: FastReadApiApplication) -> None:
            has_web = (
                args.web_dir is not None
                and (args.web_dir.resolve() / "index.html").is_file()
            )
            url = (
                f"http://127.0.0.1:{args.port}/"
                if has_web
                else f"http://127.0.0.1:{args.port}/api/v1/system"
            )
            print(
                f"[youtube-intel serve-api] Ready at {url} (Press Ctrl+C to stop)",
                flush=True,
            )

        try:
            return run_fast_read_server_loop(
                compose_runtime=lambda: build_local_source_run_runtime(
                    config=config,
                    project_root=project_root,
                    database=args.database,
                ),
                port=args.port,
                static_dir=args.web_dir,
                native_import_origins=tuple(args.native_import_origin),
                native_picker_executable=args.native_picker_executable,
                on_listening=_announce,
            )
        except OSError as err:
            if diagnose_vault_root_error(config, err):
                return ExitCode.LOCAL_RESOURCE
            raise
    except (ConfigError, OSError, ValueError):
        return cli.main(effective_argv)

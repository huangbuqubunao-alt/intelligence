import {
  importPersonalNotesObject,
  MAX_PERSONAL_NOTES_IMPORT_COUNT,
  MAX_STUDY_SNAPSHOT_BYTES,
  type PersonalNote,
  readAllPersonalNotes,
  utf8ByteLength,
} from "./personalNotes";
import { mergeSavedContentViews, readSavedContentViews, type SavedContentView } from "./savedViews";

export type SnapshotNoteSegment = {
  video_id: string;
  tags: string[];
  updatedAt: string;
  segment_index: number;
  total_segments: number;
  text_segment: string;
  full_length?: number;
  full_fingerprint?: string;
};

export type SnapshotSavedViewSegment = {
  view: Omit<SavedContentView, "searchQuery">;
  segment_index: number;
  total_segments: number;
  search_query_segment: string;
  full_length?: number;
  full_fingerprint?: string;
};

export type StudyWorkspaceSnapshotPart = {
  partIndex: number;
  totalParts: number;
  exportBatchId: string;
  noteCount: number;
  savedViewCount: number;
  byteLength: number;
  json: string;
};

export type StudyWorkspaceImportResult = {
  importedNotes: number;
  totalNotes: number;
  noteConflicts: number;
  skippedOlderNotes: number;
  notesPersisted: boolean;
  importedViews: number;
  totalViews: number;
  viewsPersisted: boolean;
  failedViewsCount: number;
};

export type StudyWorkspaceBatchImportResult = StudyWorkspaceImportResult & {
  missingPartIndices: number[];
  expectedTotalParts: number | null;
  incompleteSegmentedNotes: number;
  incompleteSegmentedViews: number;
};

export class SnapshotImportFileError extends Error {
  readonly fileName: string;
  readonly code: string;
  readonly batchCount?: number;
  readonly missingPartIndices?: number[];
  readonly expectedTotalParts?: number | null;

  constructor(
    code: string,
    fileName = "",
    batchCount?: number,
    details?: { missingPartIndices?: number[]; expectedTotalParts?: number | null },
  ) {
    super(code);
    this.code = code;
    this.fileName = fileName;
    this.batchCount = batchCount;
    this.missingPartIndices = details?.missingPartIndices;
    this.expectedTotalParts = details?.expectedTotalParts;
  }
}

export function computeTextFingerprint(text: string): string {
  let h1 = 0x811c9dc5;
  let h2 = 0x9e3779b1;
  for (let i = 0; i < text.length; i += 1) {
    const code = text.charCodeAt(i);
    h1 ^= code & 0xff;
    h1 = Math.imul(h1, 0x01000193) >>> 0;
    h1 ^= (code >>> 8) & 0xff;
    h1 = Math.imul(h1, 0x01000193) >>> 0;

    h2 = Math.imul(h2 ^ code, 0x85ebca6b) >>> 0;
    h2 = ((h2 << 13) | (h2 >>> 19)) >>> 0;
  }
  return `${h1.toString(16).padStart(8, "0")}:${h2.toString(16).padStart(8, "0")}:${text.length}`;
}

let fallbackBatchSeq = 0;

function generateExportBatchId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  fallbackBatchSeq = (fallbackBatchSeq + 1) >>> 0;
  const seqTag = fallbackBatchSeq.toString(36).padStart(2, "0");
  const nowTag = Date.now().toString(36);
  if (typeof crypto !== "undefined" && typeof crypto.getRandomValues === "function") {
    const bytes = new Uint8Array(8);
    crypto.getRandomValues(bytes);
    const randHex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${randHex}-${nowTag}-${seqTag}`;
  }
  const randA = Math.floor(Math.random() * 0x100000000)
    .toString(36)
    .padStart(6, "0");
  const randB = Math.floor(Math.random() * 0x100000000)
    .toString(36)
    .padStart(6, "0");
  return `${randA}${randB}-${nowTag}-${seqTag}`;
}

export function formatExportBatchTag(exportBatchId: string): string {
  const normalized = exportBatchId.trim();
  if (!normalized) return "batch000";
  const [h1, h2] = computeTextFingerprint(normalized).split(":");
  return `${h1.slice(0, 4)}${h2.slice(0, 4)}`;
}

export function buildStudySnapshotPartFilename(
  part: Pick<StudyWorkspaceSnapshotPart, "partIndex" | "totalParts" | "exportBatchId">,
  options: {
    prefix?: "intelligence-personal-notes" | "intelligence-study-snapshot";
    dateStamp?: string;
  } = {},
): string {
  const prefix = options.prefix ?? "intelligence-personal-notes";
  const stamp = options.dateStamp ?? new Date().toISOString().slice(0, 10);
  const batchTag = formatExportBatchTag(part.exportBatchId);
  if (part.totalParts <= 1) {
    return `${prefix}-${stamp}-${batchTag}.json`;
  }
  return `${prefix}-${stamp}-${batchTag}-part-${part.partIndex}-of-${part.totalParts}.json`;
}

function splitStringByUtf8Budget(text: string, maxSegmentJsonBytes: number): string[] {
  if (!text) return [""];
  const minBudget = 16;
  const budget = Math.max(minBudget, maxSegmentJsonBytes);
  const out: string[] = [];
  let start = 0;

  while (start < text.length) {
    let low = start + 1;
    if (
      low < text.length &&
      text.charCodeAt(low - 1) >= 0xd800 &&
      text.charCodeAt(low - 1) <= 0xdbff &&
      text.charCodeAt(low) >= 0xdc00 &&
      text.charCodeAt(low) <= 0xdfff
    ) {
      low += 1;
    }
    let high = Math.min(text.length, start + budget);
    let best = low;

    while (low <= high) {
      let mid = Math.floor((low + high) / 2);
      if (
        mid < text.length &&
        mid > start &&
        text.charCodeAt(mid - 1) >= 0xd800 &&
        text.charCodeAt(mid - 1) <= 0xdbff &&
        text.charCodeAt(mid) >= 0xdc00 &&
        text.charCodeAt(mid) <= 0xdfff
      ) {
        if (mid - 1 >= low) {
          mid -= 1;
        } else {
          mid += 1;
        }
      }
      const sliceBytes = utf8ByteLength(JSON.stringify(text.slice(start, mid)));
      if (sliceBytes <= budget) {
        best = mid;
        low = mid + 1;
      } else {
        high = mid - 1;
      }
    }

    if (
      best < text.length &&
      text.charCodeAt(best - 1) >= 0xd800 &&
      text.charCodeAt(best - 1) <= 0xdbff &&
      text.charCodeAt(best) >= 0xdc00 &&
      text.charCodeAt(best) <= 0xdfff
    ) {
      if (best - 1 > start) {
        best -= 1;
      } else {
        best += 1;
      }
    }

    out.push(text.slice(start, best));
    start = best;
  }

  return out;
}

type PartDraft = {
  entries: Array<readonly [string, PersonalNote]>;
  views: SavedContentView[];
  noteSegments: SnapshotNoteSegment[];
  viewSegments: SnapshotSavedViewSegment[];
};

function buildSnapshotPayloadString(
  draft: PartDraft,
  exportedAt: string,
  options: {
    pretty?: boolean;
    partIndex?: number;
    totalParts?: number;
    exportBatchId?: string;
  } = {},
): string {
  const notesObj: Record<string, PersonalNote> = {};
  for (const [videoId, note] of draft.entries) {
    notesObj[videoId] = note;
  }
  const payload: Record<string, unknown> = {
    version: 2,
    exported_at: exportedAt,
  };
  if (options.exportBatchId) {
    payload.export_batch_id = options.exportBatchId;
  }
  if (typeof options.partIndex === "number" && typeof options.totalParts === "number") {
    payload.part_index = options.partIndex;
    payload.total_parts = options.totalParts;
  }
  payload.note_count = draft.entries.length;
  payload.saved_view_count = draft.views.length;
  payload.notes = notesObj;
  payload.saved_views = draft.views;
  if (draft.noteSegments.length > 0) {
    payload.note_segments = draft.noteSegments;
  }
  if (draft.viewSegments.length > 0) {
    payload.saved_view_segments = draft.viewSegments;
  }
  return `${options.pretty ? JSON.stringify(payload, null, 2) : JSON.stringify(payload)}\n`;
}

export function exportStudyWorkspaceSnapshotParts(options: {
  maxBytes?: number;
  maxNotesPerPart?: number;
} = {}): StudyWorkspaceSnapshotPart[] {
  const maxBytes = options.maxBytes ?? MAX_STUDY_SNAPSHOT_BYTES;
  const maxNotesPerPart = options.maxNotesPerPart ?? MAX_PERSONAL_NOTES_IMPORT_COUNT;
  const notes = readAllPersonalNotes();
  const savedViews = readSavedContentViews();
  const noteEntries = Object.entries(notes);
  const exportedAt = new Date().toISOString();
  const exportBatchId = generateExportBatchId();

  // Fast path: everything fits inside a single pretty v2 file
  if (noteEntries.length <= maxNotesPerPart) {
    const wholeDraft: PartDraft = {
      entries: noteEntries,
      views: savedViews,
      noteSegments: [],
      viewSegments: [],
    };
    const pretty = buildSnapshotPayloadString(wholeDraft, exportedAt, {
      pretty: true,
      exportBatchId,
    });
    const prettyBytes = utf8ByteLength(pretty);
    if (prettyBytes <= maxBytes) {
      return [
        {
          partIndex: 1,
          totalParts: 1,
          exportBatchId,
          noteCount: noteEntries.length,
          savedViewCount: savedViews.length,
          byteLength: prettyBytes,
          json: pretty,
        },
      ];
    }
  }

  const reservePartIndex = 99999;
  const emptyDraft: PartDraft = { entries: [], views: [], noteSegments: [], viewSegments: [] };
  const emptyFrameBytes = utf8ByteLength(
    buildSnapshotPayloadString(emptyDraft, exportedAt, {
      partIndex: reservePartIndex,
      totalParts: reservePartIndex,
      exportBatchId,
    }),
  );

  const drafts: PartDraft[] = [];
  let currentEntries: Array<readonly [string, PersonalNote]> = [];
  let runningBytes = emptyFrameBytes + 64;

  const flushWholeNotesDraft = () => {
    if (currentEntries.length > 0) {
      drafts.push({
        entries: currentEntries,
        views: [],
        noteSegments: [],
        viewSegments: [],
      });
      currentEntries = [];
      runningBytes = emptyFrameBytes + 64;
    }
  };

  const appendVerifiedNotesDraft = (entries: Array<readonly [string, PersonalNote]>) => {
    let acc: Array<readonly [string, PersonalNote]> = [];
    for (const entry of entries) {
      const candidate = [...acc, entry];
      const probe = buildSnapshotPayloadString(
        { entries: candidate, views: [], noteSegments: [], viewSegments: [] },
        exportedAt,
        { partIndex: reservePartIndex, totalParts: reservePartIndex, exportBatchId },
      );
      if (acc.length > 0 && (candidate.length > maxNotesPerPart || utf8ByteLength(probe) > maxBytes)) {
        drafts.push({ entries: acc, views: [], noteSegments: [], viewSegments: [] });
        acc = [entry];
      } else {
        acc = candidate;
      }
    }
    if (acc.length > 0) {
      const tailProbe = buildSnapshotPayloadString(
        { entries: acc, views: [], noteSegments: [], viewSegments: [] },
        exportedAt,
        { partIndex: reservePartIndex, totalParts: reservePartIndex, exportBatchId },
      );
      if (acc.length === 1 && utf8ByteLength(tailProbe) > maxBytes) {
        const [videoId, bigNote] = acc[0];
        const fullFingerprint = computeTextFingerprint(bigNote.text);
        const fullLength = bigNote.text.length;
        const sampleSkeleton = buildSnapshotPayloadString(
          {
            entries: [],
            views: [],
            noteSegments: [
              {
                video_id: videoId,
                tags: bigNote.tags,
                updatedAt: bigNote.updatedAt,
                segment_index: 9999,
                total_segments: 9999,
                text_segment: "",
                full_length: fullLength,
                full_fingerprint: fullFingerprint,
              },
            ],
            viewSegments: [],
          },
          exportedAt,
          { partIndex: reservePartIndex, totalParts: reservePartIndex, exportBatchId },
        );
        const textBudget = maxBytes - utf8ByteLength(sampleSkeleton) - 32;
        const segments = splitStringByUtf8Budget(bigNote.text, textBudget);
        segments.forEach((segText, idx) => {
          drafts.push({
            entries: [],
            views: [],
            noteSegments: [
              {
                video_id: videoId,
                tags: idx === 0 ? bigNote.tags : [],
                updatedAt: bigNote.updatedAt,
                segment_index: idx + 1,
                total_segments: segments.length,
                text_segment: segText,
                full_length: fullLength,
                full_fingerprint: fullFingerprint,
              },
            ],
            viewSegments: [],
          });
        });
      } else {
        drafts.push({ entries: acc, views: [], noteSegments: [], viewSegments: [] });
      }
    }
  };

  for (const [videoId, note] of noteEntries) {
    const pairBytes = utf8ByteLength(`${JSON.stringify(videoId)}:${JSON.stringify(note)}`) + 1;
    if (emptyFrameBytes + pairBytes + 64 > maxBytes) {
      flushWholeNotesDraft();
      appendVerifiedNotesDraft([[videoId, note]]);
      continue;
    }
    if (
      currentEntries.length >= maxNotesPerPart ||
      (currentEntries.length > 0 && runningBytes + pairBytes > maxBytes)
    ) {
      appendVerifiedNotesDraft(currentEntries);
      currentEntries = [];
      runningBytes = emptyFrameBytes + 64;
    }
    currentEntries.push([videoId, note]);
    runningBytes += pairBytes;
  }
  if (currentEntries.length > 0) {
    appendVerifiedNotesDraft(currentEntries);
  }
  if (drafts.length === 0) {
    drafts.push({ entries: [], views: [], noteSegments: [], viewSegments: [] });
  }

  for (const view of savedViews) {
    let placed = false;
    for (const draft of drafts) {
      if (draft.noteSegments.length > 0 || draft.viewSegments.length > 0) continue;
      const probe = buildSnapshotPayloadString(
        { ...draft, views: [...draft.views, view] },
        exportedAt,
        { partIndex: reservePartIndex, totalParts: reservePartIndex, exportBatchId },
      );
      if (utf8ByteLength(probe) <= maxBytes) {
        draft.views.push(view);
        placed = true;
        break;
      }
    }
    if (placed) continue;

    const soloDraft: PartDraft = {
      entries: [],
      views: [view],
      noteSegments: [],
      viewSegments: [],
    };
    const soloProbe = buildSnapshotPayloadString(soloDraft, exportedAt, {
      partIndex: reservePartIndex,
      totalParts: reservePartIndex,
      exportBatchId,
    });
    if (utf8ByteLength(soloProbe) <= maxBytes) {
      drafts.push(soloDraft);
      continue;
    }

    const { searchQuery, ...viewMeta } = view;
    const fullFingerprint = computeTextFingerprint(searchQuery);
    const fullLength = searchQuery.length;
    const sampleSkeleton = buildSnapshotPayloadString(
      {
        entries: [],
        views: [],
        noteSegments: [],
        viewSegments: [
          {
            view: viewMeta,
            segment_index: 9999,
            total_segments: 9999,
            search_query_segment: "",
            full_length: fullLength,
            full_fingerprint: fullFingerprint,
          },
        ],
      },
      exportedAt,
      { partIndex: reservePartIndex, totalParts: reservePartIndex, exportBatchId },
    );
    const queryBudget = maxBytes - utf8ByteLength(sampleSkeleton) - 32;
    const querySegments = splitStringByUtf8Budget(searchQuery, queryBudget);
    querySegments.forEach((segText, idx) => {
      drafts.push({
        entries: [],
        views: [],
        noteSegments: [],
        viewSegments: [
          {
            view: viewMeta,
            segment_index: idx + 1,
            total_segments: querySegments.length,
            search_query_segment: segText,
            full_length: fullLength,
            full_fingerprint: fullFingerprint,
          },
        ],
      });
    });
  }

  const totalParts = drafts.length;
  const parts = drafts.map((draft, idx) => {
    const partIndex = idx + 1;
    const json = buildSnapshotPayloadString(draft, exportedAt, {
      partIndex: totalParts > 1 ? partIndex : undefined,
      totalParts: totalParts > 1 ? totalParts : undefined,
      exportBatchId,
    });
    return {
      partIndex,
      totalParts,
      exportBatchId,
      noteCount: draft.entries.length,
      savedViewCount: draft.views.length,
      byteLength: utf8ByteLength(json),
      json,
    };
  });

  // Fail-closed pre-download invariants: size <= maxBytes, count <= maxNotesPerPart, 100% note & view coverage
  const coveredNoteIds = new Set<string>();
  const noteSegTracker = new Map<string, { total: number; seen: Set<number> }>();
  const coveredViewIds = new Set<string>();
  const viewSegTracker = new Map<string, { total: number; seen: Set<number> }>();

  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    const draft = drafts[i];
    if (part.byteLength > maxBytes || part.noteCount > maxNotesPerPart) {
      throw new Error("STUDY_SNAPSHOT_EXPORT_INVARIANT_FAILED");
    }
    for (const [vid] of draft.entries) {
      coveredNoteIds.add(vid);
    }
    for (const seg of draft.noteSegments) {
      const t = noteSegTracker.get(seg.video_id) ?? {
        total: seg.total_segments,
        seen: new Set<number>(),
      };
      t.seen.add(seg.segment_index);
      noteSegTracker.set(seg.video_id, t);
    }
    for (const v of draft.views) {
      coveredViewIds.add(v.id);
    }
    for (const seg of draft.viewSegments) {
      const t = viewSegTracker.get(seg.view.id) ?? {
        total: seg.total_segments,
        seen: new Set<number>(),
      };
      t.seen.add(seg.segment_index);
      viewSegTracker.set(seg.view.id, t);
    }
  }

  for (const [vid, tracker] of noteSegTracker.entries()) {
    if (tracker.seen.size === tracker.total && tracker.total > 0) {
      coveredNoteIds.add(vid);
    }
  }
  for (const [viewId, tracker] of viewSegTracker.entries()) {
    if (tracker.seen.size === tracker.total && tracker.total > 0) {
      coveredViewIds.add(viewId);
    }
  }

  if (
    coveredNoteIds.size !== noteEntries.length ||
    coveredViewIds.size !== savedViews.length
  ) {
    throw new Error("STUDY_SNAPSHOT_EXPORT_INVARIANT_FAILED");
  }

  return parts;
}

export function exportStudyWorkspaceSnapshotJson(): string {
  const parts = exportStudyWorkspaceSnapshotParts();
  if (parts.length === 1) {
    return parts[0].json;
  }
  const notes = readAllPersonalNotes();
  const savedViews = readSavedContentViews();
  return buildSnapshotPayloadString(
    { entries: Object.entries(notes), views: savedViews, noteSegments: [], viewSegments: [] },
    new Date().toISOString(),
    { pretty: true, exportBatchId: generateExportBatchId() },
  );
}

function isValidFullLength(v: unknown): v is number {
  return typeof v === "number" && Number.isInteger(v) && Number.isFinite(v) && v >= 0;
}

function isValidFullFingerprint(v: unknown): v is string {
  return typeof v === "string" && /^[0-9a-f]{8}:[0-9a-f]{8}:(0|[1-9][0-9]*)$/.test(v);
}

function hasOwnIntegrityField(seg: object): boolean {
  return (
    Object.prototype.hasOwnProperty.call(seg, "full_length") ||
    Object.prototype.hasOwnProperty.call(seg, "full_fingerprint")
  );
}

function stableViewMetaKey(view: Record<string, unknown>): string {
  const keys = Object.keys(view).sort();
  const normalized: Record<string, unknown> = {};
  for (const k of keys) {
    normalized[k] = view[k];
  }
  return JSON.stringify(normalized);
}

function isValidNoteSegment(raw: unknown): raw is SnapshotNoteSegment {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const o = raw as Record<string, unknown>;
  if (
    typeof o.video_id !== "string" ||
    o.video_id.length === 0 ||
    typeof o.segment_index !== "number" ||
    !Number.isInteger(o.segment_index) ||
    o.segment_index < 1 ||
    typeof o.total_segments !== "number" ||
    !Number.isInteger(o.total_segments) ||
    o.total_segments < o.segment_index ||
    typeof o.text_segment !== "string"
  ) {
    return false;
  }
  if (
    o.tags !== undefined &&
    (!Array.isArray(o.tags) || o.tags.some((tag) => typeof tag !== "string"))
  ) {
    return false;
  }
  if (o.updatedAt !== undefined && typeof o.updatedAt !== "string") {
    return false;
  }
  return true;
}

function isValidViewSegment(raw: unknown): raw is SnapshotSavedViewSegment {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const o = raw as Record<string, unknown>;
  if (!o.view || typeof o.view !== "object" || Array.isArray(o.view)) return false;
  const viewObj = o.view as Record<string, unknown>;
  return (
    typeof viewObj.id === "string" &&
    viewObj.id.trim().length > 0 &&
    typeof viewObj.name === "string" &&
    viewObj.name.trim().length > 0 &&
    typeof o.segment_index === "number" &&
    Number.isInteger(o.segment_index) &&
    o.segment_index >= 1 &&
    typeof o.total_segments === "number" &&
    Number.isInteger(o.total_segments) &&
    o.total_segments >= o.segment_index &&
    typeof o.search_query_segment === "string"
  );
}

function resolveBatchIdentity(
  obj: Record<string, unknown>,
  fileIndex: number,
): string {
  if (typeof obj.export_batch_id === "string" && obj.export_batch_id.trim().length > 0) {
    return `batch:${obj.export_batch_id.trim()}`;
  }
  if (typeof obj.exported_at === "string" && obj.exported_at.trim().length > 0) {
    return `exported_at:${obj.exported_at.trim()}`;
  }
  return `anon:${fileIndex}`;
}

export function importStudyWorkspaceSnapshotPayloads(
  rawFiles: ReadonlyArray<{ name?: string; rawJson: string }>,
): StudyWorkspaceBatchImportResult {
  if (rawFiles.length === 0) {
    throw new SnapshotImportFileError("EMPTY_STUDY_SNAPSHOT_LIST");
  }

  // Phase 1: Parse and validate EVERY file, volume set, segment structure, and integrity checksum atomically before writing localStorage
  const parsedFiles: Array<{
    fileName: string;
    batchKey: string;
    hasExportBatchId: boolean;
    obj: Record<string, unknown>;
    notesObj: Record<string, unknown>;
    viewsArr: unknown[];
    noteSegments: SnapshotNoteSegment[];
    viewSegments: SnapshotSavedViewSegment[];
  }> = [];

  const multiPartBatchKeys = new Set<string>();
  const batchVolumeTrackers = new Map<
    string,
    { expectedTotal: number; seen: Set<number>; firstFileName: string }
  >();

  for (let fileIdx = 0; fileIdx < rawFiles.length; fileIdx += 1) {
    const item = rawFiles[fileIdx];
    const fileName = item.name ?? "";
    const rawJson = item.rawJson;
    if (!rawJson || utf8ByteLength(rawJson) > MAX_STUDY_SNAPSHOT_BYTES) {
      throw new SnapshotImportFileError("INVALID_STUDY_SNAPSHOT_FILE", fileName);
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(rawJson);
    } catch {
      throw new SnapshotImportFileError("INVALID_STUDY_SNAPSHOT_JSON", fileName);
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new SnapshotImportFileError("INVALID_STUDY_SNAPSHOT_SHAPE", fileName);
    }
    const obj = parsed as Record<string, unknown>;
    if (obj.version !== undefined && obj.version !== 1 && obj.version !== 2) {
      throw new SnapshotImportFileError("UNSUPPORTED_STUDY_SNAPSHOT_VERSION", fileName);
    }
    if (
      obj.export_batch_id !== undefined &&
      (typeof obj.export_batch_id !== "string" || obj.export_batch_id.trim().length === 0)
    ) {
      throw new SnapshotImportFileError("INVALID_SNAPSHOT_PART_METADATA", fileName);
    }
    if (obj.saved_views !== undefined && !Array.isArray(obj.saved_views)) {
      throw new SnapshotImportFileError("INVALID_STUDY_SNAPSHOT_SHAPE", fileName);
    }

    const notesCandidate = obj.notes;
    if (!notesCandidate || typeof notesCandidate !== "object" || Array.isArray(notesCandidate)) {
      throw new SnapshotImportFileError("MISSING_NOTES_MAP", fileName);
    }
    if (Object.keys(notesCandidate).length > MAX_PERSONAL_NOTES_IMPORT_COUNT) {
      throw new SnapshotImportFileError("TOO_MANY_PERSONAL_NOTES", fileName);
    }

    const noteSegments: SnapshotNoteSegment[] = [];
    if (obj.note_segments !== undefined) {
      if (!Array.isArray(obj.note_segments)) {
        throw new SnapshotImportFileError("INVALID_SEGMENT_STRUCTURE", fileName);
      }
      for (const rawSeg of obj.note_segments) {
        if (!isValidNoteSegment(rawSeg)) {
          throw new SnapshotImportFileError("INVALID_SEGMENT_STRUCTURE", fileName);
        }
        noteSegments.push(rawSeg);
      }
    }

    const viewSegments: SnapshotSavedViewSegment[] = [];
    if (obj.saved_view_segments !== undefined) {
      if (!Array.isArray(obj.saved_view_segments)) {
        throw new SnapshotImportFileError("INVALID_SEGMENT_STRUCTURE", fileName);
      }
      for (const rawSeg of obj.saved_view_segments) {
        if (!isValidViewSegment(rawSeg)) {
          throw new SnapshotImportFileError("INVALID_SEGMENT_STRUCTURE", fileName);
        }
        viewSegments.push(rawSeg);
      }
    }

    const hasAnyPartField = obj.part_index !== undefined || obj.total_parts !== undefined;
    if (hasAnyPartField) {
      const validPartMeta =
        typeof obj.total_parts === "number" &&
        Number.isInteger(obj.total_parts) &&
        obj.total_parts >= 1 &&
        typeof obj.part_index === "number" &&
        Number.isInteger(obj.part_index) &&
        obj.part_index >= 1 &&
        obj.part_index <= obj.total_parts;
      if (!validPartMeta) {
        throw new SnapshotImportFileError("INVALID_SNAPSHOT_PART_METADATA", fileName);
      }
    }

    const hasMultiPartMeta = typeof obj.total_parts === "number" && obj.total_parts > 1;
    const isSegmentedFile = noteSegments.length > 0 || viewSegments.length > 0;
    const batchKey = resolveBatchIdentity(obj, fileIdx);
    const hasExportBatchId = typeof obj.export_batch_id === "string";

    if (hasMultiPartMeta || isSegmentedFile) {
      multiPartBatchKeys.add(batchKey);
      if (multiPartBatchKeys.size > 1) {
        throw new SnapshotImportFileError(
          "MIXED_SNAPSHOT_EXPORT_BATCHES",
          fileName,
          multiPartBatchKeys.size,
        );
      }
      if (hasMultiPartMeta) {
        const totalParts = obj.total_parts as number;
        const partIdx = obj.part_index as number;
        const tracker = batchVolumeTrackers.get(batchKey) ?? {
          expectedTotal: totalParts,
          seen: new Set<number>(),
          firstFileName: fileName,
        };
        if (tracker.expectedTotal !== totalParts) {
          throw new SnapshotImportFileError("MIXED_SNAPSHOT_EXPORT_BATCHES", fileName, 2);
        }
        if (tracker.seen.has(partIdx)) {
          throw new SnapshotImportFileError("DUPLICATE_SNAPSHOT_PART", fileName);
        }
        tracker.seen.add(partIdx);
        batchVolumeTrackers.set(batchKey, tracker);
      }
    }

    parsedFiles.push({
      fileName,
      batchKey,
      hasExportBatchId,
      obj,
      notesObj: notesCandidate as Record<string, unknown>,
      viewsArr: Array.isArray(obj.saved_views) ? obj.saved_views : [],
      noteSegments,
      viewSegments,
    });
  }

  let expectedTotalParts: number | null = null;
  const missingPartIndices: number[] = [];
  if (batchVolumeTrackers.size === 1) {
    const tracker = Array.from(batchVolumeTrackers.values())[0];
    expectedTotalParts = tracker.expectedTotal;
    for (let idx = 1; idx <= expectedTotalParts; idx += 1) {
      if (!tracker.seen.has(idx)) {
        missingPartIndices.push(idx);
      }
    }
    if (missingPartIndices.length > 0) {
      throw new SnapshotImportFileError("MISSING_SNAPSHOT_PARTS", tracker.firstFileName, undefined, {
        missingPartIndices,
        expectedTotalParts,
      });
    }
  }

  // Compute integrity requirement strictly at the batchKey level across all volumes, note segments, and view segments:
  // a batch may fall back to legacy no-checksum mode ONLY if zero files carry export_batch_id AND zero segments carry integrity fields.
  const batchRequiresIntegrity = new Set<string>();
  for (const pf of parsedFiles) {
    if (
      pf.hasExportBatchId ||
      pf.noteSegments.some((seg) => hasOwnIntegrityField(seg)) ||
      pf.viewSegments.some((seg) => hasOwnIntegrityField(seg))
    ) {
      batchRequiresIntegrity.add(pf.batchKey);
    }
  }

  // Group segmented notes & views strictly by (batchKey, id) so segments across distinct exports can never stitch
  const noteSegGroups = new Map<
    string,
    {
      batchKey: string;
      videoId: string;
      entries: Array<{ seg: SnapshotNoteSegment; fileName: string; hasExportBatchId: boolean }>;
    }
  >();
  const viewSegGroups = new Map<
    string,
    {
      batchKey: string;
      viewId: string;
      entries: Array<{ seg: SnapshotSavedViewSegment; fileName: string; hasExportBatchId: boolean }>;
    }
  >();
  for (const pf of parsedFiles) {
    for (const seg of pf.noteSegments) {
      const groupKey = `${pf.batchKey}::${seg.video_id}`;
      const existing = noteSegGroups.get(groupKey) ?? {
        batchKey: pf.batchKey,
        videoId: seg.video_id,
        entries: [],
      };
      existing.entries.push({ seg, fileName: pf.fileName, hasExportBatchId: pf.hasExportBatchId });
      noteSegGroups.set(groupKey, existing);
    }
    for (const seg of pf.viewSegments) {
      const groupKey = `${pf.batchKey}::${seg.view.id}`;
      const existing = viewSegGroups.get(groupKey) ?? {
        batchKey: pf.batchKey,
        viewId: seg.view.id,
        entries: [],
      };
      existing.entries.push({ seg, fileName: pf.fileName, hasExportBatchId: pf.hasExportBatchId });
      viewSegGroups.set(groupKey, existing);
    }
  }

  const reassembledNotes: Record<string, PersonalNote> = {};
  for (const { batchKey, videoId, entries } of noteSegGroups.values()) {
    const total = entries[0].seg.total_segments;
    const byIdx = new Map<
      number,
      { seg: SnapshotNoteSegment; fileName: string; hasExportBatchId: boolean }
    >();
    for (const entry of entries) {
      if (entry.seg.total_segments !== total) {
        throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
      }
      if (byIdx.has(entry.seg.segment_index)) {
        throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
      }
      byIdx.set(entry.seg.segment_index, entry);
    }
    if (byIdx.size !== total) {
      throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName, undefined, {
        missingPartIndices,
        expectedTotalParts,
      });
    }

    const requiresIntegrity = batchRequiresIntegrity.has(batchKey);

    let expectedLen: number | undefined;
    let expectedFp: string | undefined;
    if (requiresIntegrity) {
      for (let idx = 1; idx <= total; idx += 1) {
        const entry = byIdx.get(idx);
        if (!entry) {
          throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName);
        }
        const partSeg = entry.seg;
        if (
          !isValidFullLength(partSeg.full_length) ||
          !isValidFullFingerprint(partSeg.full_fingerprint) ||
          !partSeg.full_fingerprint.endsWith(`:${partSeg.full_length}`)
        ) {
          throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entry.fileName);
        }
        if (idx === 1) {
          expectedLen = partSeg.full_length;
          expectedFp = partSeg.full_fingerprint;
        } else if (
          partSeg.full_length !== expectedLen ||
          partSeg.full_fingerprint !== expectedFp
        ) {
          throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entry.fileName);
        }
      }
    }

    let fullText = "";
    const firstSeg = byIdx.get(1)!.seg;
    const tags: string[] = Array.isArray(firstSeg.tags) ? [...firstSeg.tags] : [];
    const expectedTagsKey = JSON.stringify(tags);
    let expectedUpdatedAt: string | null = null;
    for (let idx = 1; idx <= total; idx += 1) {
      const entry = byIdx.get(idx);
      if (!entry) {
        throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName);
      }
      const partSeg = entry.seg;
      if (idx > 1 && Array.isArray(partSeg.tags) && partSeg.tags.length > 0) {
        if (JSON.stringify(partSeg.tags) !== expectedTagsKey) {
          throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
        }
      }
      if (partSeg.updatedAt) {
        if (expectedUpdatedAt === null) {
          expectedUpdatedAt = partSeg.updatedAt;
        } else if (expectedUpdatedAt !== partSeg.updatedAt) {
          throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
        }
      }
      fullText += partSeg.text_segment;
    }

    if (requiresIntegrity) {
      if (
        fullText.length !== expectedLen ||
        computeTextFingerprint(fullText) !== expectedFp
      ) {
        throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entries[0].fileName);
      }
    }
    reassembledNotes[videoId] = {
      text: fullText,
      tags,
      updatedAt: expectedUpdatedAt ?? new Date(0).toISOString(),
    };
  }

  const reassembledViews: SavedContentView[] = [];
  for (const { batchKey, entries } of viewSegGroups.values()) {
    const total = entries[0].seg.total_segments;
    const byIdx = new Map<
      number,
      { seg: SnapshotSavedViewSegment; fileName: string; hasExportBatchId: boolean }
    >();
    for (const entry of entries) {
      if (entry.seg.total_segments !== total) {
        throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
      }
      if (byIdx.has(entry.seg.segment_index)) {
        throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
      }
      byIdx.set(entry.seg.segment_index, entry);
    }
    if (byIdx.size !== total) {
      throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName, undefined, {
        missingPartIndices,
        expectedTotalParts,
      });
    }

    const requiresIntegrity = batchRequiresIntegrity.has(batchKey);

    let expectedLen: number | undefined;
    let expectedFp: string | undefined;
    if (requiresIntegrity) {
      for (let idx = 1; idx <= total; idx += 1) {
        const entry = byIdx.get(idx);
        if (!entry) {
          throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName);
        }
        const partSeg = entry.seg;
        if (
          !isValidFullLength(partSeg.full_length) ||
          !isValidFullFingerprint(partSeg.full_fingerprint) ||
          !partSeg.full_fingerprint.endsWith(`:${partSeg.full_length}`)
        ) {
          throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entry.fileName);
        }
        if (idx === 1) {
          expectedLen = partSeg.full_length;
          expectedFp = partSeg.full_fingerprint;
        } else if (
          partSeg.full_length !== expectedLen ||
          partSeg.full_fingerprint !== expectedFp
        ) {
          throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entry.fileName);
        }
      }
    }

    let fullQuery = "";
    const meta = byIdx.get(1)!.seg.view;
    const expectedViewMetaKey = stableViewMetaKey(meta as unknown as Record<string, unknown>);
    for (let idx = 1; idx <= total; idx += 1) {
      const entry = byIdx.get(idx);
      if (!entry) {
        throw new SnapshotImportFileError("INCOMPLETE_SEGMENTED_ENTRY", entries[0].fileName);
      }
      const partSeg = entry.seg;
      if (
        idx > 1 &&
        stableViewMetaKey(partSeg.view as unknown as Record<string, unknown>) !== expectedViewMetaKey
      ) {
        throw new SnapshotImportFileError("CONFLICTING_SEGMENT_METADATA", entry.fileName);
      }
      fullQuery += partSeg.search_query_segment;
    }

    if (requiresIntegrity) {
      if (
        fullQuery.length !== expectedLen ||
        computeTextFingerprint(fullQuery) !== expectedFp
      ) {
        throw new SnapshotImportFileError("CORRUPTED_SEGMENT_CHECKSUM", entries[0].fileName);
      }
    }
    reassembledViews.push({
      ...meta,
      searchQuery: fullQuery,
    });
  }

  const incompleteSegmentedNotes = 0;
  const incompleteSegmentedViews = 0;

  // Phase 2: Persist validated notes and views
  let importedNotes = 0;
  let noteConflicts = 0;
  let skippedOlderNotes = 0;
  let totalNotes = Object.keys(readAllPersonalNotes()).length;
  let notesPersisted = true;

  for (const pf of parsedFiles) {
    if (Object.keys(pf.notesObj).length === 0) continue;
    const res = importPersonalNotesObject(pf.obj);
    importedNotes += res.importedCount;
    noteConflicts += res.conflictCount;
    skippedOlderNotes += res.skippedOlderCount;
    totalNotes = res.totalCount;
    if (!res.persisted) notesPersisted = false;
  }

  if (Object.keys(reassembledNotes).length > 0) {
    const res = importPersonalNotesObject({ version: 2, notes: reassembledNotes });
    importedNotes += res.importedCount;
    noteConflicts += res.conflictCount;
    skippedOlderNotes += res.skippedOlderCount;
    totalNotes = res.totalCount;
    if (!res.persisted) notesPersisted = false;
  }

  const combinedViews: unknown[] = [];
  for (const pf of parsedFiles) {
    combinedViews.push(...pf.viewsArr);
  }
  combinedViews.push(...reassembledViews);

  const viewResult =
    combinedViews.length > 0
      ? mergeSavedContentViews(combinedViews)
      : {
          importedCount: 0,
          totalCount: readSavedContentViews().length,
          persisted: true,
          failedCount: 0,
        };

  return {
    importedNotes,
    totalNotes,
    noteConflicts,
    skippedOlderNotes,
    notesPersisted,
    importedViews: viewResult.importedCount,
    totalViews: viewResult.totalCount,
    viewsPersisted: viewResult.persisted,
    failedViewsCount: viewResult.failedCount,
    missingPartIndices,
    expectedTotalParts,
    incompleteSegmentedNotes,
    incompleteSegmentedViews,
  };
}

export function importStudyWorkspaceSnapshotJson(rawJson: string): StudyWorkspaceImportResult {
  const batch = importStudyWorkspaceSnapshotPayloads([{ rawJson }]);
  return {
    importedNotes: batch.importedNotes,
    totalNotes: batch.totalNotes,
    noteConflicts: batch.noteConflicts,
    skippedOlderNotes: batch.skippedOlderNotes,
    notesPersisted: batch.notesPersisted,
    importedViews: batch.importedViews,
    totalViews: batch.totalViews,
    viewsPersisted: batch.viewsPersisted,
    failedViewsCount: batch.failedViewsCount,
  };
}

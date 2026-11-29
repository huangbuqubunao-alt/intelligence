# Wave 8 检查点（Checkpoint — Codex PR #59 第七轮单点收口完成）

- **分支**：`antigravity/autonomous-product-evolution-wave8-20261127`（[PR #59](https://github.com/huangbuqubunao-alt/intelligence/pull/59)，Draft）
- **仓库 `main` 基线**：`f7b97134a9fafd3e8e447851a4237bdc66f7e60e`（未触碰）
- **第 44 项整提交回退提交**：`f4da98e4`（已从当前分支清晰移除 `f3cd5563`）
- **VERIFIED_CODE_SHA_R2**：`81c16adb1be072cb3353d4b7194a4b6fae947e80`（交付头 `edf86fc6a2759a8c36ec0dd4dbfdc9593de9d7d8`）
- **VERIFIED_CODE_SHA_R3**：`2b0c4d6b40856a89fed7d4c21c2f1b837db1f574`（交付头 `8618ae53d6f46fdbbfc5bd69bd6683f346331c30`）
- **VERIFIED_CODE_SHA_R4**：`a31b0bdcbce9b8af52fe2f31ea0944b5520c2184`（交付头 `1afe92dd50481c93982b9003a54f0bc2af9a440f`）
- **VERIFIED_CODE_SHA_R5**：`280b73bdac3bef5d76dba67474dfef0826d0c01d`（交付头 `4ad21c73d8e0c09b1d3af3611fa5b0680c68cec0`）
- **VERIFIED_CODE_SHA_R6**：`1ec2e4855453094f4ddd01ff56a5e8cf3cfdfbef`（交付头 `f1d8f17afa9ed65b7c0f976b320d92922df0ab95`）
- **VERIFIED_CODE_SHA_R7**：`94657ac2bdf16b6f5a5cbcf4b604037adacc8d57`
- **第七轮单点收口范围（仅修复 `R6-P1-01`，不重改已关闭模块）**：
  - **独立复现**：在 `f1d8f17a` 基线上构造「同批含分段笔记 + 分段视图 → 剥离全部 `export_batch_id` → 剥离全部笔记分段 `full_length` / `full_fingerprint` 并篡改一段正文 → 保留视图分段完整性字段」，确认修复前未抛出异常且成功写入 `TAMPERED!...`（`importedNotes: 1, importedViews: 1`）。
  - **批次级统一校验修复**：在 `studyWorkspaceSnapshot.ts` 将 `requiresIntegrity` 提升至 `batchKey` 级别；只要同批次任意文件保留 `export_batch_id` 或任意笔记/视图分段保留 `full_length` / `full_fingerprint`，则该批次所有笔记和视图分段组一律强制完整校验；仅当整个批次完全无 `export_batch_id` 且无任何完整性字段时才允许纯历史兼容。
  - **定向反例与回归**：覆盖「笔记全剥离 + 视图保留」「视图全剥离 + 笔记保留」「双笔记组仅一组剥离」「纯历史正反序无损恢复」「空库与非空库逐字节一致」「独立单文件批量合并」。Vitest **102/102（1381/1381）通过**（`93.11s`）、`vite build` `953ms`、Chrome R7 实机验证全部通过（0 控制台报错 / 0 页面异常 / 0 HTTP ≥ 400）。
- **仓库内可访问实机证据包**：
  - [PR59-round6-evidence.zip](../2026-11-28-pr59-remediation/evidence/PR59-round6-evidence.zip)
  - [PR59-round7-evidence.zip](../2026-11-28-pr59-remediation/evidence/PR59-round7-evidence.zip)
- **交付报告**：[01_CODEX_REVIEW_REMEDIATION_REPORT.md](../2026-11-28-pr59-remediation/01_CODEX_REVIEW_REMEDIATION_REPORT.md)

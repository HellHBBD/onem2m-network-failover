# Ownership and workflow — freeze candidate v0.3

| Owner | Branch | Definition of done |
|---|---|---|
| A | `feature/platform` | Reproducible OM2M setup, verified build and supported features, relevant oneM2M versions/clauses and bindings, complete `pv`/`pvs`, validated role mapping and W13 evidence including resource limits and documented gaps. |
| B | `feature/control` | Closed-loop Device/Controller with shared processing for both acquisition modes, isolated experimental Polling without duplicate processing, comparative timing/HTTP instrumentation and application audit evidence. |
| C | `feature/dashboard` | Real API-backed UI, comparative runner and paired protocol, reproducible statistics and plots (including variability and anomalies), prerecorded fallback and final delivery checklist coordination. |

[開發文件及契約](README.md)、[設定範例](../../config/settings.example.json)及[根目錄 README](../../README.md)由三人共同維護。

## 邊界
A 提供 CSE URL、資源路徑、可用身分配置、共用 Python API helper，以及初始化/訂閱程序。B 提供 Device/Controller callback，A 在 callback ready 後建立訂閱。B 擁有控制決策、Device 模擬、Dashboard/test API、內部 lifecycle API、同源 UI hosting 及 JSONL instrumentation。A 擁有整體啟停工具；C 擁有量測分析，不需要自行補做 instrumentation。C 擁有 UI 與跨模組測試，向 A/B 提供可重現失敗紀錄；A/B 修正各自的缺陷。

A 不需寫 Controller；B 不需重作 ACP；C 不需直接使用 CSE 管理員憑證或實作 failover。所有組員均須進行自身模組測試與文件維護。

## Component directories

| Owner | Path (relative to repository root) | Planned contents |
|---|---|---|
| A | `om2m/`, `config/acp/` | CSE setup, shared client, resource initialization, subscriptions and cleanup. ACP templates use placeholders only. |
| A | `scripts/`, `tests/security/` | Preflight, start and stop per [Contract §8](CONTRACT.md#8-lifecycle-and-readiness-a-orchestrates-b-implements); do not stop unrelated services or delete existing Lab data. Positive and negative authorization and W13 checks. |
| B | `device_agent/` | Simulator, telemetry, callbacks, command/ACK/state handling, lifecycle barrier and Device JSONL instrumentation. |
| B | `controller/`, `tests/unit/` | Node-RED flows, decisions, callbacks, Dashboard/test API, lifecycle coordination, same-origin hosting and Controller JSONL instrumentation. Unit tests for the simulator, command handler and Controller. |
| C | `dashboard/` | Read-only web UI served by B's Node-RED. Use a local CLI for test injection by default; no embedded token. |
| C | `tests/integration/`, `results/` | End-to-end runner and benchmark. Only measured, sanitized test evidence and analysis belong in `results/`. |

A writes platform setup, supported feature and security documentation; B writes simulator, control and instrumentation documentation; C writes evaluation and demo instructions. Each contributor owns their component tests, documentation and written-report contributions. The team shares final integration, README review, and the live demo. A provides sanitized CSE request/security evidence and B provides app evidence; C aggregates the comparison and coordinates delivery without replacing component ownership.

## Branch workflow
- Review and approve the existing baseline together; confirm contributor access and arrange TA repository access for final delivery.
- 各自從 main 建立 feature branch；小步 commit；主功能完成後提出 PR，至少一位非作者 review。凍結後，任何共用契約的實質變更須三位組員全部核准；一般實作變更依模組分工與原 PR 規則。合併前更新 main、解決衝突並執行相關測試。
- main 保持可重現。可用 branch protection / ruleset 時，設定 PR review 與必要檢查；不可用時以團隊規則執行。避免直接 push main、force push 或共用帳號。
- PR 包含：目的、受影響檔案與介面、測試命令及結果、剩餘限制、是否需要其他 PR。勿把 fixture/mock 當作實測。
- 依課程需求保留個人貢獻及 Git 紀錄；每人以自己的帳號提交，是否 squash 由團隊確認並注意保留可辨識的貢獻。

## Milestones
Use the [acceptance gates](ACCEPTANCE.md#merge-gates): platform validation alongside mock development, then live integration, functional and security evidence, comparative evaluation, and final delivery.

## Freeze and integration
三人審核 v0.3 候選契約後才凍結。A/B 負責 [平台驗證門檻](platform-preflight.md)；CSE 執行期條件不阻礙以同一介面使用 mock 開發。See the [final delivery checklist](ACCEPTANCE.md#final-delivery-and-demo) for submission evidence and open course questions.

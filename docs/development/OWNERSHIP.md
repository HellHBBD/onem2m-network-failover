# Ownership and workflow — freeze candidate v0.3

| Owner | Branch | Definition of done |
|---|---|---|
| A | `feature/platform` | CSE 可重現啟動；資源與通知可用；正向/反向 ACP 測試及 W13 限制有證據 |
| B | `feature/control` | 不經 UI 直接改狀態，完整 Telemetry → Decision → Command → ACK/State；正確處理失敗、逾時、去重及測試介面 |
| C | `feature/dashboard` | 依 API 顯示真實狀態；自動化驗收、20 次實驗及 Demo 可重現 |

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

待撰寫文件：A 負責部署及安全文件，B 負責開發文件中的控制邏輯說明，C 負責 Demo 指引。

## Branch workflow
- 建立 Repo 後先由三人確認 baseline，維護者依明確授權建立初始 commit/push，邀請其他兩位為 collaborator，另邀 TA（依課程規定）。
- 各自從 main 建立 feature branch；小步 commit；主功能完成後提出 PR，至少一位非作者 review。凍結後，任何共用契約的實質變更須三位組員全部核准；一般實作變更依模組分工與原 PR 規則。合併前更新 main、解決衝突並執行相關測試。
- main 保持可重現。可用 branch protection / ruleset 時，設定 PR review 與必要檢查；不可用時以團隊規則執行。避免直接 push main、force push 或共用帳號。
- PR 包含：目的、受影響檔案與介面、測試命令及結果、剩餘限制、是否需要其他 PR。勿把 fixture/mock 當作實測。
- 依 W9 需求保留個人貢獻及 Git 紀錄；每人以自己的帳號提交，是否 squash 由團隊確認並注意保留可辨識的貢獻。

## Milestones (relative days; not course deadlines)
D1: contract review + repo + environment preflight。D2: A/B smoke test；C mock UI。D3–4: resources/ACP、control、API、UI；D4 end-to-end integration。D5–6: security/error/functional/latency tests。D7: reproducible demo and reports。

## Freeze and integration
三人審核 v0.3 候選契約後才凍結。A/B 負責 [平台驗證門檻](platform-preflight.md)；CSE 執行期條件不阻礙以同一介面使用 mock 開發。實際繳交日期及 TA 邀請規定由團隊確認。

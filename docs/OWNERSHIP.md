# Ownership and workflow — draft v0.2

| Owner | Branch | Primary files | Definition of done |
|---|---|---|---|
| A | feature/platform | om2m/, config/acp/, scripts/, tests/security/, docs/setup.md, docs/security.md | CSE 可重現啟動；資源與通知可用；正向/反向 ACP 測試及 W13 限制有證據 |
| B | feature/control | device_agent/, controller/, tests/unit/, docs/control.md | 不經 UI 直接改狀態，完整 Telemetry → Decision → Command → ACK/State；正確處理失敗、逾時、去重及測試介面 |
| C | feature/dashboard | dashboard/, tests/integration/, results/, docs/demo-guide.md | 依 API 顯示真實狀態；自動化驗收、20 次實驗及 Demo 可重現 |
| All | PR from feature branch | docs/CONTRACT.md, docs/ACCEPTANCE.md, docs/OWNERSHIP.md, contracts/, config/settings.example.json, README.md | 任何破壞性或共用契約變更需三人知悉並核准 |

## 邊界
A 提供 CSE URL、資源路徑、可用身分配置、共用 Python API helper，以及初始化/訂閱程序。B 提供 Device/Controller callback，A 在 callback ready 後建立訂閱。B 擁有控制決策、Device 模擬、Dashboard/test API、內部 lifecycle API、同源 UI hosting 及 JSONL instrumentation。A 擁有整體啟停工具；C 擁有量測分析，不需要自行補做 instrumentation。C 擁有 UI 與跨模組測試，向 A/B 提供可重現失敗紀錄；A/B 修正各自的缺陷。

A 不需寫 Controller；B 不需重作 ACP；C 不需直接使用 CSE 管理員憑證或實作 failover。所有組員均須進行自身模組測試與文件維護。

## Branch workflow
- 建立 Repo 後先由三人確認 baseline，維護者依明確授權建立初始 commit/push，邀請其他兩位為 collaborator，另邀 TA（依課程規定）。
- 各自從 main 建立 feature branch；小步 commit；主功能完成後提出 PR，至少一位非作者 review；共用 contract 變更需所有受影響 owner 同意。合併前更新 main、解決衝突並執行相關測試。
- main 保持可重現。可用 branch protection / ruleset 時，設定 PR review 與必要檢查；不可用時以團隊規則執行。避免直接 push main、force push 或共用帳號。
- PR 包含：目的、受影響檔案與介面、測試命令及結果、剩餘限制、是否需要其他 PR。勿把 fixture/mock 當作實測。
- 依 W9 需求保留個人貢獻及 Git 紀錄；每人以自己的帳號提交，是否 squash 由團隊確認並注意保留可辨識的貢獻。

## Milestones (relative days; not course deadlines)
D1: contract review + repo + environment preflight。D2: A/B smoke test；C mock UI。D3–4: resources/ACP、control、API、UI；D4 end-to-end integration。D5–6: security/error/functional/latency tests。D7: reproducible demo and reports。

## Open decisions before baseline
1. 實際 CSE URL、版本、AE originator/authentication、ACP/notification 支援程度（A 驗證）。
2. CSE/Controller/Device 部署主機及 callback 可達性；預設同主機（A/B）。
3. 實際繳交日期及 TA 邀請規定、三位成員名稱與分工（All）。
4. 審查本契約、OpenAPI、Python helper、reset barrier 與量測規格（All）；未核准前不宣稱 v1.0。

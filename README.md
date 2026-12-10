# oneM2M Network Monitoring and Automated Failover

基於 oneM2M 的網路異常監控與自動備援切換系統。

## 開發基準
- 已確認的 Proposal：單一 OM2M IN-CSE、Python Device Agent、Node-RED Controller、Web Dashboard；兩條模擬路徑，真實 oneM2M 通訊，不修改真實網路路由。
- 此 Repository 是 Contract-first 初始化模板；沒有已實作的服務，也沒有完成 OM2M Runtime 驗證。
- 開始前三位組員共同審查 `docs/CONTRACT.md`、`docs/OWNERSHIP.md`、`docs/ACCEPTANCE.md`，確認實際 CSE URL、角色身分、Port、回呼及測試介面。將設計視為 v0.2 提案，團隊核准後才標為 v1.0。

## 文件與程式目錄
| 目錄 | 用途 | Owner |
|---|---|---|
| `om2m/`, `config/acp/` | 平台、API helper、資源及安全 | A |
| `device_agent/`, `controller/` | 設備模擬、控制邏輯、Dashboard API | B |
| `dashboard/`, `tests/integration/`, `results/` | UI、整合測試及量測 | C |
| `docs/`, `contracts/`, `config/settings.example.json` | 共用規格，變更需團隊審查 | All |

## Contract 驗證
`contracts/schemas/` 為 JSON Schema Draft 2020-12；`contracts/fixtures/` 為示例，不是實驗結果。
在有 Python 與 jsonschema 的環境執行：

```bash
python tests/contract/validate_fixtures.py
```

必要時可在獨立 Python virtual environment 安裝 `requirements-dev.txt`，不需要修改系統 Python。此檢查驗證格式、正反例、部分語意關聯與 OpenAPI 本地引用，不代表 OM2M、控制功能或安全測試通過。

`contracts/openapi.yaml` 定義對外 API；`contracts/python-api.md` 定義 Python helper。部署與 reset 依 CONTRACT §8；量測依 §7。

## 協作
三人從同一份已核准 contract 的 main 開始；各自 feature branch，PR 合併。禁止將真實憑證、私人 Lab 資料、CSE 資料庫或完整編譯成果提交 Git。不要在他人模組直接修改未協調的功能。

## 第一個里程碑
使用既有 Lab CSE，在專案專用資源完成一次 CIN CREATE、RETRIEVE、Subscription Verification 與 Notification；A、B 共同確認後開始實際串接。C 可先讀取 fixtures 開發 Mock UI。

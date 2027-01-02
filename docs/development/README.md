# 開發文件

目前為 v0.4 契約（Demo v3）。三人可依此介面以 mock 平行開發；凍結與變更流程見 [OWNERSHIP.md](OWNERSHIP.md)。實機串接受平台門檻約束。

## 規格索引

| 主題 | 規格來源 |
|---|---|
| 資源樹、安全、控制及 ACK 核對、啟停與 reset、量測 | [CONTRACT.md](CONTRACT.md)（資源與安全 §2、§6、§8；控制 §4、§9；啟停 §8；量測 §7） |
| Dashboard 與受控測試 HTTP 介面 | [OpenAPI 3.1](contracts/openapi.yaml)；內部生命週期介面見 CONTRACT §8 |
| 共用 Python helper | [Python API 契約](contracts/python-api.md) |
| Payload 結構 | [JSON Schema Draft 2020-12](contracts/schemas/)；[fixtures](contracts/fixtures/) 為同名合成範例，不是實驗結果 |
| 角色、目錄及協作流程 | [OWNERSHIP.md](OWNERSHIP.md) |
| 驗收條件、證據及合併門檻 | [ACCEPTANCE.md](ACCEPTANCE.md) |
| Demo v3 的差異、已驗證行為與限制 | [demo-v3.md](demo-v3.md) |
| W18 comparative experiment and final submission | [Paired trials and reporting](ACCEPTANCE.md#mandatory-comparative-experiment); [delivery and demo checklist](ACCEPTANCE.md#final-delivery-and-demo) |
| Formal experiment results (v0.4, revision `793c777`) | [`results/formal-793c777/`](../../results/formal-793c777/README.md) |
| 本機設定範例 | [settings.example.json](../../config/settings.example.json)；實際環境由 A 驗證 |
| 部署邊界、秘密與角色 | [安全與本機設定](security-config.md) |
| OM2M 版本、已觀測行為與整合門檻 | [OM2M preflight](platform-preflight.md) |
| Dashboard development, integration CLI and comparative tools | [Contributor C guide](contributor-c.md) |

`status.active_path` 來自設備狀態；`latest_telemetry.active_path` 可能是在切換前取樣，不可用來判定命令成功。量測 JSONL 的資料格式見 [measurement schema](contracts/schemas/measurement.schema.json)。共用契約變更應同步更新規格、schemas、fixtures 與使用端測試。

## Course context

The local Lab 4 OM2M guide corroborates the Viewer `acop=34` RETRIEVE/DISCOVERY mask and discusses the W13 AE-registration risk. The original W9/W13/W18 and Moodle instructions were not available in the local materials checked; the remaining course requirements are recorded as user-provided context. The project presentation is complete. The submission checklist retains the unresolved written-report question. Historical proposal tasks are outside the active plan.

## 離線驗證

在 repository 根目錄，以具備 [requirements-dev.txt](../../requirements-dev.txt) 所列依賴的 Python 環境執行：

```bash
python tests/contract/validate_fixtures.py
```

必要時使用獨立的 Python virtual environment，無須修改系統 Python。OpenAPI 檔採用相容 JSON 的 YAML 語法；現有檢查離線驗證本地引用、結構、正反例及部分跨欄位、跨紀錄語意。授權、事件順序、資料新鮮度及實際 CSE／控制行為仍需執行測試。測試程式留在 [`tests/`](../../tests/)，機器可讀的契約集中於此目錄下的 [`contracts/`](contracts/)。

## 第一個整合里程碑

使用[官方 OM2M 1.4.1](../../om2m/README.md#取得-om2m)，在專案專用資源完成一次 CIN CREATE、RETRIEVE、Subscription Verification 與 Notification；A、B 共同確認後開始實際串接。C 可先以 fixtures 製作 mock UI。協作以共同核准的 `main` 為基準，不在他人模組直接修改未協調的功能；不提交真實憑證、私人 Lab 資料、CSE 資料庫或完整編譯成果。

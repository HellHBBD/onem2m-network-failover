# 平台實測紀錄

專案使用 Eclipse 官方發行的 OM2M 1.4.1；[`evidence/`](evidence/) 只保留該版本的原始輸出。其餘各節是先前以自行編譯或課程 Lab build 進行的測試，保留作為歷史紀錄；Lab build 帶有 Lab 5 講義對 `Notifier.java` 的兩處修改（`1.1.0.20261117-0634` 係由實測行為判斷），因此通知來源身分與訂閱刪除行為和官方發行檔不同。

## 結果（官方發行的 1.4.1）

- 日期：2026-12-25；commit `cae2081`；Linux、OpenJDK 1.8.0_514、Python 3.14.10、Node.js 26.15.1、Node-RED 5.0.12，全部服務在同一主機的隔離 network namespace。
- OM2M：Eclipse 官方 zip，IN-CSE build `1.1.0.20210212-1040`；下載來源與 checksum 見 [README](README.md#取得-om2m)。以 `prepare-cse` 準備，未手動修改設定。
- 預檢、安全檢核與通知失敗測試的兩個回呼以固定回應的測試端點代替；完整流程使用 B 的正式 Device 與 Controller。

| 項目 | 結果 |
|---|---|
| `prepare-cse` | 複本的失敗上限為 1000000；來源資料夾仍為 3，內容未變更 |
| 預檢 | 12 項通過、4 項平台不支援（`mbs`、`mia`、`enc`、`exc`）、1 項資訊，沒有失敗。原始輸出：[preflight.json](evidence/preflight.json) |
| 安全檢核 | 134 項通過、8 項缺口、4 項平台不支援、6 項資訊，沒有失敗。原始輸出：[security.json](evidence/security.json) |
| `exposure` | 通過：從 namespace 內的非 loopback 位址無法連入 8080、1880、8001，UDP 5683 沒有監聽。未從另一台主機測試 |
| 通知來源身分 | 驗證請求與事件皆為 `/in-cse`，不含任何專案身分。以它建立命令、讀取 `telemetry` 與 `audit`、修改專案 ACP 與 `acp_admin`、刪除訂閱，皆為 HTTP 403 |
| 通知失敗處置 | 連續 24 次失敗（12 次 HTTP 500、12 次拒絕連線）後訂閱仍存在，恢復後收到下一則事件。另將複本改回出廠值 3 對照：第 5 次失敗時刪除訂閱 |
| 完整流程（Notification） | F01 為 PASS。F03 由注入 PERSISTENT 至 SUCCESS，路徑切換為 B；CSE 中各有一筆對應的命令、SUCCESS ACK 與 B 狀態，稽核紀錄相符。C 的工具將 F03 標為 PARTIAL，因為它無法自行取得 CSE 端的證據 |

未在此 build 驗證：其他故障情境、長時間執行、20 組配對實驗，以及 Windows、macOS、WSL 與 Java 8 以外的版本。Polling 模式在加入上限設定前的 commit `d846259` 以手動設定的相同上限執行一次，由故障至 SUCCESS，未在 `cae2081` 重跑。

A-11 的修正於 2026-12-25 在此 build 另行測試（Linux、OpenJDK 8、Python 3.13、Polling 模式）：以 shell script 包裝 B 的正式 Controller 啟動，`stop` 與 SIGTERM 後 Controller、Device、CSE 皆已結束，沒有殘留程序。修正前同樣的啟動方式會留下 Controller。

## 環境（自行編譯的 1.4.1）

- 日期：2026-12-22；Linux、OpenJDK 8、Python 3.13，全部服務在同一主機的 loopback。
- OM2M：官方 `1.4.1` tag 的核心、HTTP binding、JAXB 與 H2 persistence 模組，由原始碼編譯。
- 與官方發行版的差異：OSGi HTTP 服務使用 Apache Felix HTTP 3.4.8，而非 Equinox Jetty；未包含 CoAP、MQTT、網頁介面與 SDT 模組。
- B 的 Device 與 Controller 尚未完成，生命週期與回呼以測試端點代替。

因此下列第一組結果證明 OM2M 1.4.1 核心的行為；Lab 版本的結果另列於後。

## 結果（自行編譯的 1.4.1）

| 項目 | 結果 | 說明 |
|---|---|---|
| P01 啟動、CREATE、RETRIEVE | 通過 | CSEBase `/~/in-cse/in-name`；HTTP 201/RSC 2001、HTTP 200/RSC 2000 |
| P02 訂閱驗證與新增 CIN 通知 | 平台端通過 | 三個訂閱各收到一次驗證請求；新增 CIN 後收到事件。待 B 的實際回呼 |
| P00 啟動順序 | 平台端通過 | 訂閱驗證後才呼叫 start。待 B 的實際服務 |
| 保留歷史 | 通過 | `mni=1000` 時完整列舉 1000 筆，耗時 0.22 秒，淘汰最舊的資料 |
| 空容器、缺少容器、拒絕存取 | 通過 | 可分別辨識 |
| S01、S02 | 通過 | 授權寫入成功；Device 與 Viewer 建立命令皆為 HTTP 403 |
| S03 | 通過，有一項缺口 | 所有角色的 UPDATE、DELETE 均被拒絕；讀取者可建立訂閱（缺口） |
| S04 | 部分通過 | 六個 ACP 的 `pv`、`pvs` 正確，執行角色無法讀寫 ACP，預設管理員帳號無效；沒有身分綁定，傳輸為明文 HTTP |
| S05 `mni` | 通過 | 讀回與淘汰皆正確 |
| S05 `mbs`、`mia`、`enc`、`exc` | 平台不支援 | `mbs`、`mia` 可讀回但不生效；`enc`、`exc` 沒有效果 |
| `exposure` | 未判定 | 測試主機沒有非 loopback 位址 |
| S06、S07 應用端 | 未執行 | 待 B 的服務 |

安全檢核共 134 項通過、5 項缺口、4 項平台不支援，沒有失敗。影響與緩解見 [README](README.md#已知限制)。

## 結果（Lab 的 OM2M）

- 日期：2026-12-24；WSL2 Ubuntu 20.04、OpenJDK 1.8.0_452、Python 3.8.10。
- 使用課程 Lab 的 `in-cse` build，以 `prepare-cse` 複製後執行；原資料夾未變更。
- 核心 bundle 為 `org.eclipse.om2m.core_1.1.0.20261117-0634`。這是 bundle 版本，與上一組的 `1.4.1` 不是同一個 build，因此兩組結果分開記錄。
- B 的兩個回呼以固定回應 HTTP 200 的測試端點代替。

| 項目 | 結果 |
|---|---|
| 單元測試 | 25 項通過（含 repository 安全測試 2 項） |
| 預檢 | 沒有失敗；`mbs`、`mia`、`enc`、`exc` 同樣不支援 |
| 初始化 | 六個 ACP、兩個 AE、六個 CNT 建立成功，`acp_admin` 收緊成功 |
| 保留歷史 | `mni=1000` 完整列舉 1000 筆，耗時 0.25 秒，淘汰最舊的資料 |
| 安全檢核 | 134 項通過、5 項缺口、4 項平台不支援，沒有失敗；與上表相同 |
| 通知失敗處置 | 與上表不同：12 次通知失敗後訂閱仍存在（自行編譯版本為 5 次後刪除） |
| `exposure` | 通過：從 WSL 的 172.31.196.149 無法連入 8080、1880、8001。1880 與 8001 當時是測試端點，接上 B 的服務後需重跑 |
| 與 B、C 的實際服務整合 | 未在此環境執行 |

## 修正 PR #3 review 後的重測（自行編譯的 1.4.1）

日期：2026-12-25。Lab build 的事件通知會帶出 `adminRequestingEntity`，自行編譯的 1.4.1 則送出 `/in-cse`。為了重現 A-01，測試用的 build 將 `Notifier` 改成與 Lab 相同的行為；其他部分未修改。

| 項目 | 結果 |
|---|---|
| A-01 | 修正前的 `prepare-cse`：預檢發現通知帶有管理員身分。修正後：通知不含任何專案身分，預檢全數通過 |
| 安全檢核 | 134 項通過、5 項缺口、4 項平台不支援，沒有失敗 |
| A-03 | 對執行中的 `start` 送出 SIGHUP：先暫停 Controller 與 Device，再停止兩者與 CSE，沒有殘留程序。SIGINT、SIGTERM 與健康檢查失敗由單元測試涵蓋 |
| A-04 | 四個 writer 同時寫入 `audit` 後，`cni` 為 37，實際有 50 筆；`list_cins` 可讀回全部 50 筆 |
| A-05 | `commands` 中有兩筆 malformed CIN 時，Device 仍可讀到有效命令 |
| 與 B、C 整合 | F01、F14 為 PASS，F03 為 PARTIAL（尚缺權威證據）。B 的 Controller 使用暫時的 CSE adapter，不是 PR #2 的正式版本 |

## 修正 PR #3 review 後的重測（Lab 的 OM2M）

日期：2026-12-25；環境與上一次 Lab 測試相同，身分與 CSE 複本皆重新產生。B 的回呼仍以固定回應 HTTP 200 的測試端點代替。

核心 bundle：`org.eclipse.om2m.core_1.1.0.20261117-0634.jar`，SHA-256 `93f878a0a5e28461329caccdefac0999f9b913f5f76ac0693a7e4606341927db`。

| 項目 | 結果 |
|---|---|
| 單元測試 | 39 項通過（含 repository 安全測試 2 項） |
| 預檢 | 沒有失敗；通知不含任何專案身分。原始輸出：[preflight.json](https://github.com/HellHBBD/onem2m-network-failover/blob/d846259/om2m/evidence/preflight.json) |
| 安全檢核 | 134 項通過、5 項缺口、4 項平台不支援，沒有失敗。原始輸出：[security.json](https://github.com/HellHBBD/onem2m-network-failover/blob/d846259/om2m/evidence/security.json) |
| 檔案權限 | `runtime/om2m` 為 0700，`config.ini` 與 `log.out` 為 0600 |
| CoAP | bundle 已從複本移除，UDP 5683 沒有監聽 |
| `exposure` | 通過：從 WSL 的 172.31.196.149 無法連入 8080、1880、8001；接上 B 的服務後需重跑 |
| `log.out` | 含有通知的送出紀錄（26 筆），可作為 CSE 通知次數的來源 |
| 與 B、C 的實際服務整合 | 未在此環境執行 |

兩份原始輸出由測試腳本複製，複製前已確認不含任何角色身分或 token。

## 第二輪 review 後的重測（自行編譯的 1.4.1）

日期：2026-12-25。使用上述重現 A-01 的 build，並加入 OM2M 原始碼附的 log4j 模組與 `log4j.configuration`，以重現 `log.out`。上一節的 Lab 原始輸出來自 commit `a140ff8`，早於本輪修改；本輪尚未在 Lab build 重跑。

| 項目 | 結果 |
|---|---|
| A-10 | `prepare-cse` 執行中送出 SIGTERM、SIGHUP：CSE 皆已關閉，未完成的複本皆已刪除。SIGKILL 後留下的複本會被 `start` 拒絕（單元測試） |
| A-02 | 執行預檢與安全檢核後，`log.out` 中四個角色身分皆出現 0 次，通知的送出紀錄仍在（19 筆） |
| A-05 | 含 200,000 個 `[` 的 CIN 會被跳過，其餘資料正常讀回（單元測試） |
| A-09 | `verify_w13.py` 新增 3 項檢查，證實 Viewer 可從 `telemetry`、`state`、`alarms` 的 `pi` 得知 Device 與 Controller 的身分，列為缺口 |
| 啟動後健康檢查 | 任一服務的 `run_ready` 不為 true 或 `run_id` 不符時，會暫停兩者（單元測試） |
| 安全檢核 | 134 項通過、8 項缺口、4 項平台不支援，沒有失敗。比先前多的 3 項缺口即 A-09 |

## 規格對照

OM2M 的核心版本不等於 oneM2M 規格版本，CSE 也沒有回報 `srv`，因此以下條文是對照用，不代表平台完整符合規格。

| 項目 | 條文 |
|---|---|
| AE-ID、`<accessControlPolicy>`、`<AE>`、`<container>`、`<contentInstance>`、`<subscription>`、`<latest>` | [TS-0001 v1.13.1](https://cdn.standards.iteh.ai/samples/47609/649af692d438480aaadaaae974745d50/ETSI-TS-118-101-V1-1-0-2016-03-.pdf) §7.1.2、§9.6.2、§9.6.5、§9.6.6、§9.6.7、§9.6.8、§9.6.27 |
| `acop` 數值、RSC、Notify 處理 | [TS-0004 v3.11.2](https://onem2m.org/images/files/deliverables/Release3/TS-0004_Service_Layer_Core_Protocol_V3_11_2.pdf) §6.3.4.2.29、§6.6、§7.3.3.9 |
| HTTP 狀態碼對應、`X-M2M-Origin`、`X-M2M-RI`、`X-M2M-RSC` | [TS-0009](https://specifications.onem2m.org/ts/ts-0009/latest/6.4/) §6.3.2、§6.4.7、§6.4.8、§6.4.17 |

## 重現

```bash
python scripts/nf.py env
python scripts/nf.py prepare-cse --from ~/om2m-1.4.1/eclipse-om2m-v1-4-1/eclipse-om2m-v1-4-1/in-cse
python scripts/nf.py start --cse-home runtime/om2m    # 加上 --device-cmd 與 --controller-cmd，見 README
python scripts/nf.py preflight
python tests/security/verify_w13.py
```

# Demo v3：雙向切換

本頁區分四件事：原始實作與正式實驗、Demo v3 的擴充、已實測的行為，以及不變的平台限制。規則以 [CONTRACT.md](CONTRACT.md) 為準。

## 1. 原始實作與正式實驗

v0.3 每個 run 只允許一次 A→B，切換後 B 異常只告警。40 次比較實驗（20 Polling、20 Notification）在 revision `add1845ebf77c2a99419f0d576d8d3c8fe4b62d4` 上執行，結果只適用於該版本。Demo v3 沒有重跑或重新解釋這些資料。v0.4 的正式實驗另在 revision `793c777` 執行（應用程式與 Demo v5 相同），結果見 [`results/formal-793c777/`](../../results/formal-793c777/README.md)。

## 2. Demo v3 的擴充

| 項目 | v0.3 / 映像 1、2 | v0.4 / 映像 3 |
|---|---|---|
| 切換方向 | 只有 A→B | A→B 與 B→A，規則相同；不自動切回 |
| 每個 run 的命令數 | 至多一個 | 多個，但同時最多一個未解 |
| 切換後目前路徑異常 | 告警 | 切換；另一路徑不可用則 BLOCKED |
| 故障操作 | 成組情境 | 另有 `FAULT_*`、`RECOVER_*`（A、B、ALL） |
| `last_command_id` | B 才有值 | 最近一次成功套用的命令，任一方向 |
| 展示 CLI | `ready`、`fault`、`reset` | 另有 `status`、`recover`、`resources`、`evidence`；`fault` 須指定路徑 |

不變：oneM2M Resource Tree、ACP、保留上限、1 秒取樣、連續 3 筆、100 ms、10%、3 秒新鮮度、5 秒確認期限、測試授權，以及原有十種情境。

改寫而非刪除的測試，都是原先把單向行為寫成規則的案例：拒絕 B→A 的 schema 反例、「B 異常只告警」、「每 run 一個命令」，以及 mock 的切換後情境。

## 3. 已實測的行為

環境：Linux x86_64、rootless Podman、官方 OM2M 1.4.1、映像 `localhost/om2m-failover-demo:3`。

| 行為 | 方式 | 結果 |
|---|---|---|
| ALL 故障→BLOCKED→修復 B→A→B；修復 A 仍為 B；B 故障→B→A；修復 B 仍為 A；兩個不同 Command ID、同一 Run ID | 發行 ZIP 另行解壓，在空的 Podman 儲存區載入映像後執行 `linux/verify.sh`；Notification 與 Polling 另各跑一次相同流程 | 通過 |
| 兩方向的 Command、State、ACK CIN 相符 | `demo evidence` 讀取 CSE | 通過 |
| 單一路徑故障與修復、重複要求無紀錄、參數錯誤 | 實機 | 通過 |
| 重複的 Command CIN 只重送原 ACK；切回 A 後才送達的第一個命令重複與矛盾 ACK 不改變結果，矛盾者記安全稽核 | 直接寫入實際 CSE 的測試 CIN | 通過 |
| ACK_DROP 後保持 UNKNOWN，B 再故障也不建立命令 | 實機 | 通過 |
| EXECUTION_FAIL 後不重複嘗試；B 故障再修復後才建立新命令並成功 | 實機 | 通過 |
| STALE_BACKUP 為 BLOCKED，修復 B 後切換 | 實機 | 通過 |
| reset、停止後重啟同一容器 | `linux/verify.sh` | 通過 |
| Dashboard 圖表、路徑與控制結果和 CLI 一致 | Chromium 檢視實機頁面 | 通過 |
| PowerShell 腳本的完整流程 | Linux 上的 PowerShell 7.7.1 | 通過；不等於 Windows 驗證 |

單元與整合測試涵蓋上述規則及實機不易重現的時序，例如確認期限邊界與證據衝突。

**Windows：** 專案擁有者確認映像 3 在一台 Windows 10 筆電（WSL 2、Podman）上運作正常。這是使用者的功能確認，沒有另外留存的自動驗收紀錄，也未記錄所用的 PowerShell 版本。

**安全與中斷測試：** 2026-12-31 以映像 3 的同一份原始碼（`629a869`）在主機上直接部署執行，包含 W13 安全檢核、授權矩陣、CSE 與服務中斷，見 [VERIFICATION.md](../../om2m/VERIFICATION.md#結果demo-v3-原始碼)。沒有在容器內重跑。

**未驗證：** v3 於 Docker，以及其他 CPU 架構。

### Demo v4

v4 的控制行為、契約與介面和 v3 相同，差異只有兩項：Device 以 400 拒絕格式錯誤或不完整的 HTTP 請求；AE 以公開的 AE-ID 註冊，不再等於執行身分。映像 `localhost/om2m-failover-demo:4` 於 2026-12-31 在 Linux 重跑上表的項目：發行 ZIP 的 `linux/verify.sh` 為 15/15（空的 Podman 儲存區），Notification 與 Polling 的完整流程、重複與矛盾 ACK、ACK_DROP、EXECUTION_FAIL、STALE_BACKUP、Dashboard，以及 Linux 上 PowerShell 7.7.1 的腳本流程皆通過。安全結果見 [VERIFICATION.md](../../om2m/VERIFICATION.md#結果demo-v4-原始碼)。v4 沒有在 Windows 上執行。

### Demo v5

v5 修正 v4 審查發現的問題，控制行為與契約不變：

- `demo fault`、`demo recover` 不再把較早命令的 FAILED 當成這次操作的結果。只有在 Controller 依契約 §4.3 不會再嘗試時，FAILED 才是最終結果。目前路徑健康時不需要切換，因此回傳 0，並註明 FAILED 屬於較早的命令；v4 在此情況回傳 3。
- 請求行沒有送完的連線逾時時，Device 不再記錄例外。
- 映像的版本標籤更新為 5。

映像 `localhost/om2m-failover-demo:5` 於 2026-12-31 在 Linux 驗證：發行 ZIP 的 `linux/verify.sh` 為 15/15（空的 Podman 儲存區）；兩種模式的完整流程、上述 FAILED 流程、ACK_DROP、EXECUTION_FAIL、STALE_BACKUP、重複與矛盾 ACK、Dashboard，以及 Linux 上 PowerShell 7.7.1 的腳本流程皆通過。Windows 與 Docker 的結果見下一節。

### 部署套件 5.1

5.1 只更新部署腳本與說明；映像與映像檔案沿用 v5，未重新建置。以下皆為 2026-12-31 的紀錄。

**Windows（組員執行，Windows 10 22H2、WSL 2、Podman 6.2.1、PowerShell 5.1 與 7.7.1）：**

- 原本的 `start.ps1` 有兩個缺陷：其他程式占用 Windows 的 1880 port 時仍可能顯示 `Demo ready.`；部分錯誤以結束碼 0 結束。新版啟動前先檢查 port，並要求主機端 API 的 Run ID 與容器一致，錯誤一律以 1 結束。
- 修正後的完整流程通過：資源數量、BLOCKED 且無命令、雙向切換、修復後不自動切回、Command／State／ACK 對應、`reset` 後的新 Run ID、沿用映像重新啟動。
- 未驗證：實際按下 Ctrl+C（`stop.ps1` 已驗證）、離線的主機、Docker Desktop。
- 直接在 Windows 執行 Python 測試：213 項通過、42 項失敗、6 項略過。失敗中有 37 項依賴 Linux 介面（33 項 `os.O_DIRECTORY`、3 項 `/proc`、1 項抽象 Unix socket），5 項是測試傳給子行程的環境變數不適用於 Windows；沒有發現應用程式缺陷。`test_controller_writers` 已在 Windows 通過，Node.js 測試為 127/127。**應用服務與正式實驗仍只支援 Linux**，Windows 透過容器執行。

**Linux：** `OM2M_DEMO_ENGINE` 可選擇 `podman`（預設）或 `docker`。

| 項目 | 結果 |
|---|---|
| Podman 6.2.1，空的儲存區 | `verify.sh` 15/15；port 衝突、Ctrl+C、重新啟動通過 |
| Docker Engine 29.10.2，containerd 與傳統映像儲存方式 | 各 15/15；port 衝突、Ctrl+C、重新啟動、只在 loopback 開放、Dashboard 通過 |
| 以 Docker 從原始碼建置（`e20aa04`） | 引擎內的 BuildKit 可建置，應用檔案與發行映像一致，展示流程通過；沒有 `buildx` 時，`docker build` 會失敗；安裝 `buildx` 後的標準 `docker build` 尚未驗證 |

Docker Engine 是以一般使用者在私有的 user、network 與 process 命名空間中執行，不是系統服務 `docker.service`；系統服務與使用 RootlessKit 的 rootless Docker 未測試。

## 4. 不變的平台限制

- 路徑品質為軟體模擬，不改變真實路由。
- OM2M 1.4.1 的通知與查詢限制見[平台 preflight](platform-preflight.md)。
- 展示映像使用 `TEST_MODE=true`，每次啟動建立全新的 CSE，不可用於實驗資料。
- 去重狀態只在單一程序生命週期內有效；重啟即為新 run。

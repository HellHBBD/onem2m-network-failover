# oneM2M-Based Network Monitoring and Automated Failover System

以 oneM2M 監控兩條模擬網路路徑，並在目前路徑持續異常時自動切換到另一條。遙測、命令、設備 ACK 與狀態都經過真實的 Eclipse OM2M 1.4.1 CSE；Controller 只有在同一命令的 ACK 與設備狀態相符時，才認定切換成功。

「物聯網核心網路技術」課程期末專題。路徑品質由軟體模擬，不會改變真實網路或光網路的路由。

**快速導覽：** [Linux 啟動](#linux-容器快速啟動)｜[Windows 啟動](#windows-容器快速啟動)｜[展示流程](#展示流程)｜[實驗結果](#實驗方法與結果)｜[測試](#測試與驗證)｜[限制](#已知限制與後續工作)

## 動機與背景

網路設備的監控與控制常綁定特定廠商的介面。本專題以 oneM2M 的通用資源、訂閱與存取控制串接監控端和被控端，並處理一個常被忽略的問題：**CSE 收下命令，不代表設備已經執行。** 因此控制流程以設備回報的證據收尾，證據不足時標為 UNKNOWN，不假定成功。

| 來源 | 與本專題的關係 |
|---|---|
| 參考論文 [1] | 論文以 Mobius 作為光網路元件的 oneM2M 控制平台，評估遙測匯入與重新設定通知。本專題沿用「以 oneM2M 監控並控制網路設備」的概念，改用 OM2M 與兩條模擬路徑，另加入故障切換與執行結果核對；沒有重現論文的實驗或光網路環境。 |
| Lab 3 | OM2M 資源樹、HTTP 操作與 Node-RED |
| Lab 4、5 | 訂閱通知、跨服務處理與 ACP。Lab 5 對 `Notifier.java` 的修改不適用於此處：本專題使用未修改的官方發行檔。 |
| Lab 8 | 以容器封裝與部署 OM2M |

## 功能

- 每秒回報兩條路徑的延遲、封包遺失率與連線狀態；目前路徑連續 3 筆異常才判定故障。
- A→B 與 B→A 雙向切換，規則相同；原路徑恢復後**不會自動切回**。
- 另一路徑也不可用時標為 BLOCKED，不送命令；它恢復後自動切換。
- 每個命令有獨立的 Command ID，以 Run ID 與 Command ID 核對 ACK 和狀態。同一 run 可切換多次，但同時最多一個未解命令。
- 重複命令不會重複執行；舊 run 或較早命令的證據不影響目前結果。
- 可用 Notification 或 Polling 取得遙測，兩者共用同一套判斷邏輯。
- 唯讀 Dashboard 顯示目前路徑、健康狀態、遙測圖表與事件歷史。
- Linux 與 Windows 的容器展示腳本，可注入故障、修復路徑、查詢資源樹及核對證據。

## 系統架構

```mermaid
flowchart LR
    D["Device Agent (Python)<br/>模擬路徑 A、B"]
    C["Eclipse OM2M 1.4.1<br/>IN-CSE"]
    N["Controller (Node-RED)"]
    W["Dashboard (瀏覽器)"]
    D -- "telemetry / state / ACK" --> C
    C -- "command 通知" --> D
    C -- "telemetry / ACK 通知" --> N
    N -- "command / 查詢 state" --> C
    N -- "唯讀 API" --> W
```

| 元件 | 責任 |
|---|---|
| [OM2M IN-CSE](om2m/README.md) | 儲存資源、傳送通知、執行存取控制。AE 以 Mca 的 HTTP／JSON binding 溝通。 |
| [Device Agent](device_agent/README.md) | 產生遙測、驗證並執行切換命令，回報狀態與 ACK |
| [Controller](controller/README.md) | 偵測異常、決定切換、送出命令、核對結果，並提供 Dashboard 與 API |
| [Dashboard](dashboard/) | 呈現 Controller 的觀測與控制結果，不能下命令 |

設計說明見[系統架構](docs/architecture.md)。

### oneM2M 資源樹

共 2 個 AE、6 個 CNT、3 個 SUB、6 個 ACP。Polling 模式不建立 `sub_controller`，因此為 2 個 SUB。

```text
in-name (CSEBase)
├── Network_Device (AE)
│   ├── telemetry (CNT)          └─ sub_controller (SUB)
│   ├── commands (CNT)           └─ sub_device (SUB)
│   ├── acknowledgements (CNT)   └─ sub_ack (SUB)
│   └── state (CNT)
├── Network_Controller (AE)
│   ├── alarms (CNT)
│   └── audit (CNT)
└── Network_ACP_<container> × 6 (ACP)
```

每筆資料是一個 `contentInstance`，內容為符合 [JSON Schema](docs/development/contracts/schemas/) 的 JSON。

### 切換與閉環確認

1. 目前路徑連續 3 筆異常（延遲 ≥ 100 ms、遺失 ≥ 10% 或 DOWN），且量測未超過 3 秒。
2. 另一路徑健康且資料新鮮時，Controller 建立命令，狀態為 PENDING；否則為 BLOCKED。
3. Device 核對命令後切換，先發布新狀態，再發布 ACK。
4. Controller 核對同一命令的 ACK 與狀態：

| 結果 | 意義 |
|---|---|
| SUCCESS | ACK 成功，且設備狀態顯示已在目標路徑 |
| FAILED | 設備回報未切換；條件不變時不重試 |
| UNKNOWN | 5 秒內證據不足，或證據互相矛盾。取得完整證據或 reset 前不再切換 |

完整規則見[介面契約 v0.4](docs/development/CONTRACT.md)。

## Linux 容器快速啟動

**需求：** x86_64、rootless Podman（或 Docker Engine）、Bash、curl、jq、`flock`、`timeout`、`sha256sum`，以及未使用的 1880 port。

映像不在 Git 中，也沒有 GitHub Release。以下兩種方式擇一。

### 使用發行檔

向專案團隊取得 `om2m-failover-demo-v5.1.zip`，核對後解壓。5.1 是部署套件的版本，內含的應用映像仍是第 5 版，未重新建置。v3（`om2m-failover-demo-v3.zip`，SHA-256 `c31fcfdd5ecae67ba1df693d3568089cf4ddb3d5ca0bba5ba90090c4290a7f2f`）保留作為備援，操作步驟相同，只需換成 v3 的檔名、資料夾與容器名稱，並使用該版的 SHA-256：

```bash
echo "e3436c25dc713c17a290f092a5e14564b0e964491e3c409912fe1ff0e2b5f9b7  om2m-failover-demo-v5.1.zip" | sha256sum -c
unzip om2m-failover-demo-v5.1.zip && cd om2m-failover-demo-v5.1
sha256sum --strict -c SHA256SUMS
./linux/start.sh
```

出現 `Demo ready.` 後開啟 <http://127.0.0.1:1880/>，保留這個終端機，另開一個執行[展示流程](#展示流程)。按 Ctrl+C 會正常停止服務。`./linux/verify.sh` 可在展示停止時自動執行整套驗收。

### 從原始碼建置

在 repository 根目錄執行；建置時需要網路：

```bash
podman build --platform linux/amd64 -t localhost/om2m-failover-demo:5 -f Containerfile .
podman run -d --name om2m-demo-v5 --pull=never --stop-timeout 60 \
  -p 127.0.0.1:1880:8000 localhost/om2m-failover-demo:5
podman exec om2m-demo-v5 demo ready
```

之後以 `podman exec om2m-demo-v5 demo fault ALL` 等指令操作，以 `podman stop om2m-demo-v5` 停止。發行檔的 `start.sh`、`stop.sh` 與 `start.ps1` 只接受發行映像的 ID，不適用於自行建置的映像。

**使用 Docker Engine：** 腳本預設使用 Podman。若要改用本機的 Docker Engine，請在每個終端機先執行 `export OM2M_DEMO_ENGINE=docker`，發行檔的其餘步驟相同。已驗證的是以隔離執行的 Docker Engine 部署發行映像，條件與測試範圍見 [container/README.md](container/README.md#docker)。以 Docker 從原始碼建置需要 `buildx` 外掛；標準的 `docker build` 流程尚未驗證，見[建置說明](container/README.md#build)。

## Windows 容器快速啟動

**需求：**

- 已啟用 WSL 2 與硬體虛擬化。第一次安裝或啟用 WSL 需要系統管理員權限。
- 已安裝 [Podman](https://github.com/podman-container-tools/podman/releases)，並執行過一次 `podman machine init`。Podman Machine 是在 WSL 2 中執行容器的 Linux 環境；`start.ps1` 會在它未執行時啟動它。
- 未使用的 1880 port。

開啟 PowerShell，核對檔案、解除下載標記並解壓：

```powershell
(Get-FileHash .\om2m-failover-demo-v5.1.zip -Algorithm SHA256).Hash -eq "e3436c25dc713c17a290f092a5e14564b0e964491e3c409912fe1ff0e2b5f9b7"
Unblock-File .\om2m-failover-demo-v5.1.zip
Expand-Archive .\om2m-failover-demo-v5.1.zip -DestinationPath .
cd .\om2m-failover-demo-v5.1\windows
```

第一行必須顯示 `True` 才繼續。接著只對**目前這個視窗**允許執行腳本，不變更系統設定：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
.\start.ps1
```

出現 `Demo ready.` 後會自動開啟 <http://127.0.0.1:1880/>。另開一個 PowerShell，進入同一個 `windows` 資料夾並執行相同的 `Set-ExecutionPolicy`，再進行展示流程。`.\monitor.ps1` 可在第三個視窗顯示即時遙測。

結束時在第一個視窗按 Ctrl+C，或在另一個視窗執行 `.\stop.ps1`；容器與映像會保留，下次可直接 `.\start.ps1`。若公司或學校的群組原則禁止執行腳本，請改用 [container/README.md](container/README.md#run) 中的 `podman` 指令。

## 展示流程

| 步驟 | Linux | Windows | 預期結果 |
|---|---|---|---|
| 新的 run | `./linux/reset.sh` | `.\reset.ps1` | A 使用中、兩路徑健康、IDLE |
| 查看資源樹 | `./linux/resources.sh` | `.\resources.ps1` | 2 AE、6 CNT、3 SUB、6 ACP |
| 兩路徑故障 | `./linux/fault.sh ALL` | `.\fault.ps1 ALL` | 留在 A、BLOCKED、沒有命令 |
| 修復 B | `./linux/recover.sh B` | `.\recover.ps1 B` | 自動 A→B、SUCCESS |
| 核對第一個命令 | `./linux/evidence.sh` | `.\evidence.ps1` | Command、State、ACK 相符，CONSISTENT |
| 修復 A | `./linux/recover.sh A` | `.\recover.ps1 A` | 留在 B，不切回 |
| B 故障 | `./linux/fault.sh B` | `.\fault.ps1 B` | 自動 B→A、SUCCESS |
| 核對第二個命令 | `./linux/evidence.sh` | `.\evidence.ps1` | 新的 Command ID、同一 Run ID、共 2 個命令 |
| 修復 B | `./linux/recover.sh B` | `.\recover.ps1 B` | 留在 A |

`status` 隨時顯示目前狀態。結束代碼與疑難排解見[發行說明](container/release/README.md)。

## 本機開發

容器以外的環境需要 Python 3.9 以上、Java 8、Node-RED，以及官方 OM2M 1.4.1；Node.js 與 Node-RED 的已測版本為 26.15.1 與 5.0.12。依 [om2m/README.md](om2m/README.md#取得-om2m) 下載並解壓 OM2M 後，在 repository 根目錄執行：

```bash
export OM2M_JAVA=/path/to/java8/bin/java   # 預設 java 不是 Java 8 時才需要
python scripts/nf.py env
python scripts/nf.py prepare-cse --from ~/om2m-1.4.1/eclipse-om2m-v1-4-1/eclipse-om2m-v1-4-1/in-cse
python scripts/nf.py start --cse-home runtime/om2m --device-cmd "python -m device_agent" \
  --controller-cmd "node-red --settings controller/settings.js"
```

> **與舊版不相容：** Demo v3（`629a869`）與更早版本初始化過的 `runtime/om2m` 不能用於目前版本，`init` 與 `start` 會因 AE-ID 不同而停止，不會修改資料。請先停止服務，將 `runtime/om2m` 與 `config/secrets/platform.env` 移到別處保存，再重新執行 `env` 與 `prepare-cse`。容器每次啟動都建立新的 CSE，不受影響。

出現 `ready: run_id=…` 後開啟 <http://127.0.0.1:1880/>；以 `python scripts/nf.py stop` 停止。預設 `TEST_MODE=false`，不能注入故障；設定方式見[安全與本機設定](docs/development/security-config.md)。只開發 Dashboard 時可使用 [mock API](docs/development/contributor-c.md#dashboard-and-development-mock)。

## 安全

| 機制 | 內容 |
|---|---|
| 最小權限 ACP | 六個 CNT 各有一個 ACP；Device、Controller、Viewer 與管理員使用不同身分 |
| 隨機身分與 token | 部署時產生，不納入 Git；容器每次啟動重新產生 |
| 網路邊界 | 服務只綁定 loopback；容器只對外提供 Dashboard 檔案與三個唯讀 API |
| 回呼不可信 | 通知只當作提示，Controller 與 Device 一律回查 CSE |
| 測試介面 | 需 `TEST_MODE=true` 與獨立 token，容器的公開 port 無法連到 |

**已驗證的限制：**

- OM2M 不驗證 `X-M2M-Origin` 是否屬於發送者；知道身分字串且能連到 CSE 的程序可以冒用該角色。
- 連線為明文 HTTP，沒有 TLS。因此本系統只適合在單一主機的隔離環境執行，不可對外開放。
- `mbs`、`mia`、`enc`、`exc` 在 OM2M 1.4.1 沒有實際效果，只能以 `mni` 限制保留筆數。

W13 安全檢核於 2026-12-31 在官方 OM2M 1.4.1 執行，沒有失敗項目。缺口與不支援項目不算通過：

| 結果 | Demo v3（`629a869`） | Demo v4 |
|---|---:|---:|
| 通過 | 134 | 163 |
| 缺口 | 8 | 5 |
| 平台不支援 | 4 | 4 |

- **已解決的 3 項缺口：** 讀取者原本可從 `telemetry`、`state`、`alarms` 得知 Device 或 Controller 的身分，現在由缺口變為通過。
- **新增的 26 項檢查：** 確認兩個公開的 AE-ID 沒有任何權限。這是擴大檢查範圍，不是解決了 26 個問題。
- **剩餘的 5 項缺口：** 讀取者可建立訂閱（Controller 於 `commands` 與 `telemetry`、Viewer 於 `telemetry`，共 3 項）、OM2M 不驗證發送者（1 項）、明文 HTTP（1 項）。
- **不支援的 4 項：** `mbs`、`mia`、`enc`、`exc`。

安全檢核沒有在 Demo v5 或正式實驗的 revision `793c777` 重跑：v5 只修改 Device 的一則 log 與展示指令的等待判斷，不影響受檢的資源與權限。影響與緩解見[已知限制](om2m/README.md#已知限制)與[實測紀錄](om2m/VERIFICATION.md)。

## 實驗方法與結果

目前版本（契約 v0.4）的 55 次正式試驗全部納入並完成，沒有失敗、逾時、中斷或重跑，三項驗收指標皆達成。詳細統計、資料與重現方法見 [`results/formal-793c777/`](results/formal-793c777/README.md)。

| 資料集 | 內容 | 次數 | 結果 |
|---|---|---:|---|
| E1 | Notification 與 Polling 的配對比較，A→B | 20 組、40 次 | 各 20/20 準時確認 |
| E2 | 雙向切換 A→B→A（Notification） | 10 | 10/10 |
| E3 | 兩路徑皆故障，修復 B 後切換（Notification） | 5 | 5/5 |

**實驗條件：** revision `793c777fcb5be579635c712f747a1f15fb816ca4`、官方 Eclipse OM2M 1.4.1，在一台 Linux 主機（Intel Core i7-13700K、32 GB RAM）上直接執行，不使用展示容器。每次試驗使用新的 run，觀測 60 秒。

### E1：Notification 與 Polling

兩種模式只差在 Controller 取得遙測的方式：**Polling** 每秒查詢一次 CSE；**Notification** 由 CSE 主動提示，Controller 再回查。命令與 ACK 在兩種模式都使用通知。兩種模式交替先執行。

| 指標 | Polling | Notification |
|---|---:|---:|
| 準時確認成功 | 20/20 | 20/20 |
| 取得遙測，平均 | 824.65 ms | 43.70 ms |
| 偵測到故障，平均 | 2828.05 ms | 2037.40 ms |
| 命令到確認，平均 | 25.60 ms | 22.35 ms |
| 命令到確認，P95 | 29 ms | 26 ms |
| 故障到確認，平均 | 2854.70 ms | 2060.80 ms |
| 故障到確認，P95 | 2895 ms | 2069 ms |
| 每 60 秒的 HTTP 請求 | 255 | 315 |

![E1 每次試驗的延遲](results/formal-793c777/charts/e1-latency.png)

- **延遲：** 在這組條件下，Notification 的平均故障到確認時間短 793.90 ms（約 27.8%）。差距主要來自較早取得遙測；命令到確認的時間相近，因為兩種模式的命令與 ACK 都使用通知。
- **請求數：** Notification 每次試驗多 60 個請求（約 23.5%）。每筆遙測需要一次通知與一次回查，Polling 只需要一次查詢。這是請求次數，不是傳輸量或頻寬；沒有量測請求大小。

> **延遲差距只適用於這個設定。** 遙測與 Polling 的 1 秒計時器都在 run 開始時啟動，因此每次查詢都固定落在遙測送出後 673–919 ms。相位不同時，差距也會不同，不能將 793.90 ms 當成 Notification 的一般優勢。

### E2：雙向切換

依序為 A 故障、修復 A、B 故障、修復 B，間隔 15 秒。

- 10 次全部成功；A→B 與 B→A 各 10/10 準時確認。
- 故障到確認的平均時間：A→B 為 2067.3 ms，B→A 為 2064.1 ms。
- 每次恰有兩個不同的命令；只修復路徑從未觸發切回。

### E3：BLOCKED 與恢復

兩路徑同時故障，20 秒後修復 B。

- 5 次全部通過；兩路徑皆不可用時，沒有送出任何命令。
- BLOCKED 警報出現在注入故障後 2688–2770 ms。
- 修復 B 後，5 次 A→B 切換全部成功；修復到確認平均 767.2 ms。

### 驗收結果

| 指標 | 目標 | 實測 | 判定 |
|---|---|---|---|
| E01 | Notification 至少 19/20 準時確認 | 20/20 | `TARGET_MET` |
| E02 | Notification **命令到確認**的 P95 ≤ 3000 ms | 26 ms | `TARGET_MET` |
| E04 | 配對與實驗清單檢查 | 沒有偏差 | `MANIFEST_CHECKS_MET` |

E2 與 E3 是補充的描述性實驗，契約沒有另訂門檻。驗收規格見[驗收計畫](docs/development/ACCEPTANCE.md#mandatory-comparative-experiment)。

### 重現與證據範圍

在安裝 [requirements-dev.txt](requirements-dev.txt) 的 Python 環境中執行，即可由已去識別化的資料重算統計，並與發布的報告比對：

```bash
python results/formal-793c777/verification/reproduce.py
```

- 65 個命令都有相符的 SUCCESS ACK。其中 40 個在事後仍可查到相符的 State；另外 25 筆較早的 State 已因保留上限被淘汰，無法事後核對。
- 含 OM2M 紀錄檔與資料庫的原始檔案屬機密，未納入 repository。依賴這些檔案的核對列於[證據說明](results/formal-793c777/README.md#what-needs-the-private-raw-records)。
- 重新量測屬於新的實驗，步驟見[實驗指南](docs/development/contributor-c.md#full-40-trial-experiment)。

### 實驗限制

- 只有單一主機、loopback 連線、兩條模擬路徑與輕負載，不能推論到其他環境或規模。
- 沒有進行統計顯著性檢定。
- 試驗期間未開啟 Dashboard 是操作者在設定檔中的聲明，沒有獨立驗證。

### 歷史結果（契約 v0.3）

較早的 40 次試驗在 revision `add1845ebf77c2a99419f0d576d8d3c8fe4b62d4` 上執行，當時只支援 A→B。其原始紀錄與分析輸入沒有納入 repository，因此以下數值無法由本 repository 重現。

| 指標 | Polling | Notification |
|---|---:|---:|
| 準時確認成功 | 20/20 | 20/20 |
| 故障到確認，平均 | 2621.5 ms | 2130.4 ms |
| 命令到確認，平均 | 58.6 ms | 55.0 ms |
| 每 60 秒 HTTP 請求，平均 | 255 | 314.15 |

這兩組資料不是版本之間的對照實驗，差異不能解讀為效能改善或退步。

## 測試與驗證

在安裝 [requirements-dev.txt](requirements-dev.txt) 的 Python 環境中，從 repository 根目錄執行：

```bash
python tests/contract/validate_fixtures.py
python -m unittest discover -s tests/unit -t .
python -m unittest discover -s tests/integration
python -m unittest discover -s tests/security
python -m unittest discover -s om2m/tests -t .
node --test tests/unit/controller/*.test.js dashboard/*.test.mjs
```

| 對象 | 驗證方式 | 結果 |
|---|---|---|
| 目前原始碼 | 上述自動測試（Linux） | 264 項 Python（另有 3 項只在 Windows 執行）、127 項 Node.js 測試與契約檢查通過 |
| Demo v5 發行檔 | 解壓後於空的 Podman 儲存區執行 `verify.sh`（Linux） | 15/15 通過 |
| Demo v5 雙向切換 | Notification 與 Polling 模式的實機流程（Linux） | 通過 |
| Demo v3 於 Windows | 使用者在 Windows 10 筆電（WSL 2、Podman）上確認 | 運作正常；沒有另外留存的自動驗收紀錄 |
| Demo v5 映像與 5.1 啟動腳本於 Windows | Windows 10 22H2、WSL 2、Podman 6.2.1、PowerShell 5.1 與 7.7.1 的完整流程 | 通過；實際按下 Ctrl+C 尚待人工確認 |
| Demo v5 映像於 Docker Engine | Linux、Docker Engine 29.10.2（私有命名空間，非系統服務）執行 `verify.sh` | 兩種映像儲存方式皆 15/15 通過 |
| Windows 上的 Docker Desktop | — | **尚未測試** |
| Windows 腳本 | Linux 上的 PowerShell 7.7.1 | 通過 |
| 正式實驗（`793c777`） | 55 次試驗（Linux，直接執行） | 全部完成，見[實驗結果](#實驗方法與結果) |

各項實機檢查見 [Demo 驗證紀錄](docs/development/demo-v3.md)。整合測試使用 Linux 的檔案系統功能，實驗工具也只支援 Linux。

在 Windows 上，組員直接執行 Python 測試的結果為 213 項通過、42 項失敗、6 項略過：37 項依賴 Linux 介面，5 項是測試的環境變數不適用於 Windows，沒有發現應用程式缺陷。Node.js 測試為 127/127。**應用服務不支援直接在 Windows 上執行**，請使用容器。

這些測試使用假的 CSE 或假的 `podman`，不能證明容器可在 Windows 上運作。

## 已知限制與後續工作

- 只有兩條模擬路徑與單一 CSE；沒有測試多設備、跨 CSE、高負載或長時間運作。
- 沒有身分驗證與 TLS，見[安全](#安全)。
- 去重只在程序生命週期內有效；任一服務重啟後須重新啟動並建立新的 run。
- 每次啟動展示容器都會建立全新的 CSE，不保留歷史，也不可用於正式實驗。
- Windows 上的 Docker Desktop 與 x86_64 以外的架構未測試；從原始碼建置時，Node-RED 的相依套件版本未鎖定。

可能的後續工作：在 CSE 前加入具身分驗證的 TLS 代理、以隨機的 Polling 相位重做比較、量測傳輸量、支援更多路徑，以及以 Mininet 或真實設備取代模擬路徑。

## 專案結構

```text
om2m/            OM2M 用戶端、資源初始化、預檢與實測紀錄
scripts/nf.py    環境設定與服務啟停
config/          設定範例與 ACP 範本
device_agent/    Device Agent 與路徑模擬
controller/      Node-RED flow 與控制邏輯
dashboard/       唯讀 Web Dashboard
container/       展示映像的進入點、說明與發行腳本
tests/           契約、單元、整合與安全測試，以及實驗與分析工具
docs/            系統架構；docs/development/ 為契約與開發文件
results/         正式實驗的資料、報告、圖表與重現工具
```

開發規格由[開發文件索引](docs/development/README.md)進入。

## 團隊分工

依 Git 紀錄與已合併的 PR 整理：

| 成員（GitHub） | 主要貢獻 | PR |
|---|---|---|
| [@kjcurryshen-hub](https://github.com/kjcurryshen-hub) | OM2M 平台、資源與 ACP 初始化、安全檢核、服務啟停 | [#3](https://github.com/HellHBBD/onem2m-network-failover/pull/3)、[#6](https://github.com/HellHBBD/onem2m-network-failover/pull/6) |
| [@mob-666](https://github.com/mob-666) | Device Agent、Node-RED Controller、單元測試、逾時處理修正 | [#2](https://github.com/HellHBBD/onem2m-network-failover/pull/2)、[#8](https://github.com/HellHBBD/onem2m-network-failover/pull/8) |
| [@HellHBBD](https://github.com/HellHBBD) | 契約與專案架構、Dashboard、實驗與分析工具、改用官方 OM2M、展示容器與 Demo v3 雙向切換 | [#1](https://github.com/HellHBBD/onem2m-network-failover/pull/1)、[#4](https://github.com/HellHBBD/onem2m-network-failover/pull/4)、[#5](https://github.com/HellHBBD/onem2m-network-failover/pull/5)、[#7](https://github.com/HellHBBD/onem2m-network-failover/pull/7)、[#9](https://github.com/HellHBBD/onem2m-network-failover/pull/9)、[#10](https://github.com/HellHBBD/onem2m-network-failover/pull/10) |

## 參考資料

1. M. Troscia, A. Sgambelluri, F. Paolucci, P. Castoldi, P. Pagano, F. Cugini, "Scalable OneM2M IoT Open-Source Platform Evaluated in an SDN Optical Network Controller Scenario," *Sensors*, vol. 22, no. 2, 431, 2022. <https://doi.org/10.3390/s22020431>
2. oneM2M, TS-0001 Functional Architecture、TS-0004 Service Layer Core Protocol、TS-0009 HTTP Protocol Binding. <https://www.onem2m.org/technical/published-specifications>
3. Eclipse OM2M 1.4.1. <https://download.eclipse.org/om2m/releases/1.4.1/eclipse-om2m-v1-4-1.zip>
4. Node-RED. <https://nodered.org/>
5. Podman. <https://podman.io/>

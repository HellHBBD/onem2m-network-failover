# OM2M 平台（A）

本目錄提供共用 Python helper、資源初始化、訂閱與平台預檢。介面依 [Python API 契約](../docs/development/contracts/python-api.md)，資源與啟停依 [CONTRACT §2、§8](../docs/development/CONTRACT.md)。

> 驗證狀態：平台端檢核與 B 的正式服務整合均已在 Eclipse 官方發行的 OM2M 1.4.1 上執行；各次測試的 build、範圍與結果見 [VERIFICATION.md](VERIFICATION.md)。

## 需求

- Python 3.9 以上，不需額外套件。
- Eclipse OM2M 1.4.1 官方發行檔（取得方式見下節）與 Java 8。若預設 `java` 不是 Java 8，將 `OM2M_JAVA` 設為正確執行檔的路徑。
- 執行 B 的 Controller 需要 Node-RED。

## 取得 OM2M

所有成員的實驗與展示都使用同一份 Eclipse 官方發行檔，不使用課程 Lab 或自行編譯的 build：

| 項目 | 值 |
|---|---|
| 下載 | <https://download.eclipse.org/om2m/releases/1.4.1/eclipse-om2m-v1-4-1.zip> |
| zip 的 SHA-256 | `6a598b120f7a4b62ac11997fd26331f29229eb853050fdf4912bf42d53e67bdf` |
| IN-CSE build | `1.1.0.20210212-1040`（原始碼 tag `1.4.1`） |
| core bundle 的 SHA-256 | `d830dab91137fc1f7e49bb48742c1e23de24552f849af1788c3fea681148edea` |

Eclipse 沒有公布這個檔案的 checksum；上列數值由本團隊下載後計算，用來確認每個人使用同一份檔案。

請放在 repository 之外，不要提交 zip 或任何 OM2M 檔案：

```bash
mkdir -p ~/om2m-1.4.1 && cd ~/om2m-1.4.1
curl -fLO https://download.eclipse.org/om2m/releases/1.4.1/eclipse-om2m-v1-4-1.zip
echo "6a598b120f7a4b62ac11997fd26331f29229eb853050fdf4912bf42d53e67bdf  eclipse-om2m-v1-4-1.zip" | sha256sum -c
unzip eclipse-om2m-v1-4-1.zip
```

checksum 不符時不要使用該檔案。Windows PowerShell 可用 `Get-FileHash eclipse-om2m-v1-4-1.zip` 取得 SHA-256 後自行比對。解壓後的 IN-CSE 位於 `~/om2m-1.4.1/eclipse-om2m-v1-4-1/eclipse-om2m-v1-4-1/in-cse`（同名資料夾有兩層）。

官方 `config.ini` 列出了 zip 未附的 `pax-confman-propsloader-0.2.3.jar`，因此每次啟動會在 `configuration/*.log` 記下一則 `not found`。本專案不需要它，可忽略。

## 第一次設定

在 repository 根目錄執行（Windows 可將 `python` 換成 `py`）：

```bash
python scripts/nf.py env
python scripts/nf.py prepare-cse --from ~/om2m-1.4.1/eclipse-om2m-v1-4-1/eclipse-om2m-v1-4-1/in-cse
```

先前以其他 build 準備過的複本不會自動更新，`start` 也不會察覺：請先停止服務，移走 `config/secrets/platform.env` 與 `runtime/om2m`，再執行上面兩個命令。

`env` 產生四個獨立身分與兩個 token，寫入未版控的 `config/secrets/platform.env`，並在沒有時建立 `config/settings.local.json`。`prepare-cse` 把 OM2M 複製到 `runtime/om2m`、換掉預設管理員與訪客帳號、設定只綁定 loopback、移除用不到的 CoAP bundle、將會記下身分的兩個 logger 調為 `WARN`，將 `ct` 改為毫秒精度，並將連續通知失敗的刪除上限由 3 提高為 1000000；來源資料夾不會變更，其中的資料庫與紀錄檔也不會複製過去。

接著它會啟動這份複本一次，約需 30 秒：先以管理員身分建立資料庫並收緊 `acp_admin`，關閉後再把 `adminRequestingEntity` 換成沒有任何權限的隨機值。官方發行檔送往 HTTP 位址的通知以 `/in-cse` 為 `X-M2M-Origin`，不會帶出這個設定值；但經修改的 build（例如先前使用的 Lab 版本）會把它送給每個訂閱者，因此仍保留這一步。執行時 `--port`（預設 8080）必須空著。

中途以 Ctrl+C、SIGTERM 或關閉終端機中斷時，會關閉 CSE 並刪除未完成的複本。`kill -9` 或斷電無法處理：複本會留有「未完成」標記，`start` 會拒絕它，請關閉仍在執行的 CSE、刪除該資料夾後重新執行。`start --cse-home` 也會拒絕任何將管理員身分設為通知來源的資料夾。

管理員身分只在資料庫第一次建立時生效。需要更換身分，或手上的複本是舊版 `prepare-cse` 建立的（`start` 會拒絕），請先移走 `config/secrets/platform.env` 與 `runtime/om2m`，再重新執行上面兩個命令。

## 預檢、初始化與啟動

一個命令啟動 CSE 與 B 的服務。OM2M 啟動約需 30 秒：

```bash
python scripts/nf.py start --cse-home runtime/om2m --device-cmd "python -m device_agent" --controller-cmd "node-red --settings controller/settings.js"
```

出現 `ready: run_id=…` 即表示已啟動。
順序為 CSE → 資源樹 → callback ready → 訂閱 → Controller start → 兩邊 run ready。任何一步失敗都不會啟動控制。送出 start 之後，無論是健康檢查失敗、服務異常結束、Ctrl+C、SIGTERM 或關閉終端機，都會先暫停 Controller 與 Device 才停止程序；只有 `kill -9` 例外。停止時會一併關閉 `--*-cmd` 所啟動的子程序，因此也可以指定包裝用的 shell script；在 Windows 上只會關閉直接啟動的程序，請直接指定服務本身。B 的服務若已自行啟動，可省略兩個 `--*-cmd`；CSE 已在執行則省略 `--cse-home`。

| 命令 | 用途 |
|---|---|
| `nf.py preflight` | 用臨時資源量測 CSE 實際支援的功能，結束後移除。訂閱的 `enc`、`exc` 只在此處確認有效後才會使用。 |
| `nf.py harden --dedicated` | 將 OM2M 內建的 `acp_admin` 收緊為只允許管理員。`start --cse-home` 對 `prepare-cse` 產生的 CSE 會自動執行；不要用在與其他專案共用的 CSE。 |
| `nf.py init` | 建立或核對資源；有任何差異即停止，不覆寫。 |
| `nf.py check` | 唯讀核對資源、ACP 及訂閱，包含不該存在的訂閱。Polling 模式加 `--mode polling`。 |
| `nf.py exposure` | 檢查各服務的 TCP port 是否能從非 loopback 位址連入，以及 OM2M 預設的 CoAP port（UDP 5683）是否有程式在監聽。 |
| `nf.py stop` | 先暫停 Controller，再暫停 Device，最後停止由 `start` 啟動的程序。保留 CSE 歷史。 |
| `nf.py cleanup --yes` | 刪除本專案的 AE、CNT、ACP 及其歷史資料。 |

只需要 CSE 時（例如執行預檢），可直接在 `runtime/om2m` 以 `java -Duser.timezone=UTC -Declipse.ignoreApp=true -Dosgi.clean=true -jar plugins/org.eclipse.equinox.launcher_<版本>.jar -noExit` 啟動。CSE 必須以 UTC 執行，因為 OM2M 的 `ct` 不含時區；預檢會檢查這點。

## 給 B 使用

```python
from om2m.client import OM2MClient, OM2MError

device = OM2MClient(base_url=settings["cse_base_url"], originator=os.environ["OM2M_DEVICE_ORIGINATOR"])
record = device.create_cin("telemetry", payload)
```

- `on_request` 會在每次實際送出 HTTP 請求前被呼叫一次，參數為 `attempt_id`（等於 `X-M2M-RI`）、`started_at_ms`、`method`、`operation`、`target`，不含身分、標頭或內容。一次 `get_latest` 可能送出多個請求。它在呼叫端的執行緒上執行，因此可在外層補上 Run ID 與類別；丟出例外不影響請求。
- `list_cins` 會跳過 `con` 不是 JSON 物件（包含巢狀過深而無法解析）的 CIN，並在 log 記下其資源 ID；`get_latest` 遇到這種 CIN 則回報 `DECODE`，不會改用較舊的資料。
- 每個 writer 對同一容器一次只建立一筆 CIN。重疊的 CREATE 會讓 OM2M 的 `cni` 永久偏低，因此 `cni` 只能用來判斷列舉是否「少了」，不可當成實際筆數。
- `start` 只把各角色自己的身分交給該程序；Device 不會取得 Controller 或管理員身分。
- 每次 `start` 都會重建訂閱並重新執行回呼驗證。`prepare-cse` 只提高連續通知失敗的刪除上限，並未取消；中斷期間的通知也不會補送。任一服務重啟後仍必須重新執行 `stop` 與 `start`。
- 回呼須回應 HTTP 200。若回應帶有 `X-M2M-RSC`，值必須是 `2000`，否則 OM2M 視為通知失敗。
- 驗證請求為 `{"m2m:sgn": {"m2m:vrq": true, "m2m:sud": false}}`，不含訂閱參照。
- 事件為 `m2m:sgn` → `m2m:nev` → `m2m:rep` → `m2m:cin`；`m2m:sur` 是訂閱的資源 ID（例如 `/in-cse/sub-123`），不是名稱路徑。

Node-RED 直接呼叫 CSE 時須注意：

- 將非 ASCII 字元寫成 JSON `\uXXXX`。OM2M 以 JVM 預設編碼讀取請求，在中文 Windows 上會損毀 UTF-8 內容。
- header 與 body 應在同一次寫入送出。OM2M 只在處理 header 當下 body 已到達時才讀取，分開送出可能得到 HTTP 400。

## 資源與權限

兩個 AE 以固定的公開名稱 `C<AE 名稱>`（例如 `CNetwork_Device`）註冊，OM2M 以它作為 AE-ID。這個名稱不在任何專案 ACP 中，沒有權限；Device 與 Controller 執行時使用另外的隨機身分（`OM2M_*_ORIGINATOR`），權限只來自六個 ACP。以較早版本初始化的 CSE 複本會因 AE-ID 不同而被 `init` 拒絕，須重新執行 `prepare-cse` 建立新的複本。六個 CNT 各自引用一個 `Network_ACP_<container>`，範本在 [`config/acp/`](../config/acp/)；`limits.json` 為 `mbs`、`mia`、`enc`、`exc` 的設定值。

| CNT | Device | Controller | Viewer |
|---|---|---|---|
| telemetry | 1 | 50 | 34 |
| commands | 50 | 35 | – |
| acknowledgements | 1 | 50 | – |
| state | 1 | 34 | 34 |
| alarms | – | 35 | 34 |
| audit | – | 35 | – |

權限值為 CREATE 1、RETRIEVE 2、UPDATE 4、DELETE 8、NOTIFY 16、DISCOVERY 32 的總和。管理員在 `pv` 與 `pvs` 均為 63，執行角色不在 `pvs`。AE 不另設 ACP，沿用 CSEBase 的 `acp_admin`。OM2M 也會把 `acp_admin` 附加到每個指定 `acpi` 的資源，因此 CNT 讀回時會看到兩個政策。

## 已知限制

以下為在 1.4.1 觀察到的行為，並與[原始碼](https://gitlab.eclipse.org/eclipse/om2m/om2m/-/tags/1.4.1)相符：

| 限制 | 影響 | 緩解 |
|---|---|---|
| `X-M2M-Origin` 只是宣告，沒有綁定身分 | 能連到 CSE 並知道身分字串的程序可冒用該角色 | 身分使用隨機字串，CSE 只綁定 loopback，含身分的檔案只有擁有者能讀 |
| CNT 的 `pi` 就是所屬 AE 的 AE-ID，任何讀取者（含 Viewer）都看得到 | 若 AE-ID 同時是執行身分，讀取者即可冒用該角色 | AE-ID 與執行身分分開，讀取者看不到執行身分。這只避免洩漏，**不是身分驗證**：從其他途徑得知身分的程序仍可冒用，因此 CSE 仍只能在 loopback 使用 |
| OM2M 預設會把每個請求的身分寫進自己的 `log.out` | 能讀到該檔的人可冒用任何角色 | `prepare-cse` 將 `Router` 與 `RestHttpServlet` 的 logger 調為 `WARN`；沒有 `log4j.configuration` 的 build 會顯示警告。`runtime/om2m` 另為 0700，OM2M 與各服務以 umask 077 啟動。`log.out` 與 `runtime/platform/*.log` 仍視為機密，確認不含身分前不得分享或提交 |
| 檔案權限在 Windows 與 WSL 的 `/mnt/c` 上無效 | 同一台電腦的其他帳號可能讀到身分 | 在 Linux 或 WSL 自己的檔案系統（例如 `~`）執行 |
| 通知以公開字串 `/in-cse` 為來源身分（官方發行檔）；先前的 Lab build 則帶出 `adminRequestingEntity` | 訂閱者會得知這個身分 | 經 `prepare-cse` 收緊後，實測 `/in-cse` 建立命令、讀取 `telemetry` 與 `audit`、修改專案 ACP 與 `acp_admin`、刪除訂閱皆為 HTTP 403。`adminRequestingEntity` 仍換成無權限的隨機值；預檢的 `notification origin` 會確認通知不含任何專案身分 |
| 重疊的 CREATE 會讓 `cni` 永久偏低 | 以 `cni` 判斷筆數會出錯；列舉若在此時被截斷，可能無法察覺 | 每個 writer 逐筆建立；`list_cins` 只在筆數少於 `cni` 時拒絕 |
| 內建 `acp_admin` 預設給 `/in-cse` 完整權限，且附加於所有資源 | 使用這個公開字串即可寫入命令或刪除資料 | `harden` 收緊；未收緊時 `init` 與 `start` 會警告 |
| `C` 開頭的身分可直接註冊 AE，不檢查 ACP | 任何能連線者都能新增 AE | 啟動時核對 AE-ID 與所有權，不符即停止 |
| 建立訂閱只檢查 RETRIEVE（寫死在 core bundle 的 `SubscriptionController`） | 任何讀取者（含 Viewer）都能加訂閱；訂閱不會給予讀取者原本沒有的資料，但會增加通知流量 | 無法以 ACP 分開，因為移除 RETRIEVE 會使 Controller、Device 與 Viewer 無法讀取。`start` 與 `check` 會拒絕不在清單內的訂閱 |
| `mbs`、`mia` 只儲存，不會淘汰資料 | 無法以位元組或時間限制保留量 | 以 `mni` 限制筆數。實測每筆 CIN 不超過 400 bytes，乘上 `mni` 後每個 CNT 最多約 322 KB，低於設定的 `mbs`；舊資料由 Run ID 與 3 秒新鮮度排除，不依賴 `mia` |
| `enc` 被忽略，`exc` 沒有效果 | 無法過濾事件或限制通知次數 | B 依契約回查 CIN，忽略其他事件；以 `mni` 與每秒一筆的頻率控制總量 |
| `ct` 預設只到秒 | 同一秒內 `/la` 與 `mni` 淘汰可能選錯資料 | `prepare-cse` 改為毫秒；未修改的 CSE 會在預檢失敗 |
| 連續通知失敗會刪除訂閱（出廠值 3，於第 5 次失敗時刪除） | 服務短暫停止後不再收到事件 | `prepare-cse` 將上限提高為 1000000。這是提高而非取消；中斷期間的通知也不會補送，重啟後仍以 `stop`、`start` 重建訂閱 |
| CoAP binding 監聽所有網路介面 | 未驗證身分的介面可能對外開放 | `prepare-cse` 從複本移除 CoAP bundle；`exposure` 檢查 UDP 5683 |

### CSE 送出的通知次數

`on_request` 只涵蓋經由本 helper 送出的請求。CSE 送出的通知要從 OM2M 的 `log.out` 取得，其中逐筆記下時間與目標。只取出時間與目標再交給 C，不要直接提交整個檔案。

### 明文連線

| 連線 | 內容 | 風險與緩解 |
|---|---|---|
| Device、Controller、管理工具 → CSE | 身分字串、遙測、命令、ACK、狀態 | 同主機的特權程序可攔截或竄改；僅限 loopback |
| CSE → Device、Controller 回呼 | 事件內容 | 可被偽造；接收端只當提示並回查 CSE |
| 啟停工具、Device ↔ Controller | `X-Internal-Token`、run 資料 | token 可被攔截；僅限 loopback |
| 瀏覽器、測試工具 → Controller | 狀態、`X-Test-Token` | 同上 |

官方發行檔內的 Jetty 可用 `org.eclipse.equinox.http.jetty.https.*` 設定開啟 TLS 1.3，2026-12-31 實測可以連線。專案沒有啟用，因為：

- 所有連線都在同一主機的 loopback，能攔截的特權程序也能讀取設定檔與金鑰。
- CSE 送出的回呼仍是 HTTP，且 TLS 不會把 `X-M2M-Origin` 綁定到憑證，因此不能解決冒用。
- 每個請求多一次握手（中位數由 0.6 ms 增為 3.4 ms），會改變實驗條件，並須產生、分發與更新憑證。

要求用戶端憑證（mTLS）時，沒有憑證的連線會被拒絕，但測試所用的憑證也未被接受，因此 mTLS 未驗證。若要讓其他主機連線，需要在 CSE 前加入能驗證身分並檢查 `X-M2M-Origin` 的代理。

## 測試

```bash
python -m unittest discover -s om2m/tests -t .
```

安全檢核見 [`tests/security/README.md`](../tests/security/README.md)。

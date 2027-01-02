# Interface Contract — v0.4 (Demo v3)

本文件與 [開發文件索引](README.md) 列出的介面共同構成待凍結版本。所有欄位名稱及 enum 區分大小寫；機器規格定義資料結構，本文定義跨紀錄及執行語意。

v0.4 將單次 A→B 擴充為同一 run 內可多次執行的雙向、非自動切回控制，並新增逐路徑故障操作。v0.4 的正式實驗在 revision `793c777` 執行，見 [`results/formal-793c777/`](../../results/formal-793c777/README.md)。較早的 40 次比較實驗使用 v0.3（revision `add1845ebf77c2a99419f0d576d8d3c8fe4b62d4`）；其結果只描述該版本，不因本次修改而重新解釋。版本差異與驗證狀態見 [Demo v3](demo-v3.md)。

## 1. Scope and environment
單一 IN-CSE、Device AE（Python）、Controller AE（Node-RED）、Dashboard（原生 Web）。兩條路徑 A/B；初始 A；目前路徑持續異常且另一路徑健康、資料新鮮時切換到另一路徑，A→B 與 B→A 規則相同。原路徑恢復不觸發切回（非 failback）；只有目前路徑再次持續異常才會再切換。此為控制應用模擬，非真實封包路由。暫不做 Mininet、多路徑、AI、跨 CSE 或大型壓測。

基準部署在同一受控主機或隔離環境，使用專案專用資源。連接埠、URL、身分與限制依 [安全與設定](security-config.md)；CSE 線路能力須經 [平台 preflight](platform-preflight.md) 驗證。

## 2. Resource contract
相對於 A 確認的 CSEBase resource URL：

```
Network_Device (AE)
  telemetry (CNT) / sub_controller (SUB)
  commands (CNT) / sub_device (SUB)
  acknowledgements (CNT) / sub_ack (SUB)
  state (CNT)
Network_Controller (AE)
  alarms (CNT)
  audit (CNT)
ACP resources (six policies, one per CNT)
```

每筆資料用 POST ty=4 建立 CIN；`con` 存放 UTF-8 JSON 序列化字串。A 提供實際 base URL、AE-ID 與角色配置，並依 [Python API 契約](contracts/python-api.md) 驗證 HTTP、oneM2M RSC 與 request ID。每個 writer 對同一容器一次只建立一筆 CIN，前一個 CREATE 回傳或失敗後才送出下一個；重疊的 CREATE 會使 OM2M 的 CIN 計數（`cni`）永久錯誤。Resource name 不等於 AE-ID。初始化只在專案命名空間內比對已存在的資源、類型、歸屬與設定；一致則重用，不一致則停止並報告，不覆寫陌生資源。回呼驗證與事件表示依已驗證線路版本；接收後依 [安全與設定](security-config.md#callback-trust) 核對 CSE 資源。

| CNT | Writer | Reader (business) | Subscription target |
|---|---|---|---|
| telemetry | Device | Controller, Viewer | Controller `/notify/telemetry` |
| commands | Controller | Device, Controller | Device `/notify/commands` |
| acknowledgements | Device | Controller | Controller `/notify/ack` |
| state | Device | Controller, Viewer | none; retrieve as needed |
| alarms | Controller | Controller, Viewer | none |
| audit | Controller | Controller | none |

以上為業務權限；初始化、Discovery、Subscription/NOTIFY 所需額外授權及 CSE 測試 Viewer 見 [安全與設定](security-config.md)。通知 endpoint 必須先 ready，再建立 subscription。

保留數量依設定範例；每個容器的 `mni` 不得超過 Python API 查詢上限。A 驗證 `mni`、`mbs/mia`、`enc/exc` 與 subscription expiration 支援，確保所需 CIN 及通知在驗收期間不會提前消失。清理只限明確核准的專案資源。

## 3. Payload contract
[JSON Schemas](contracts/schemas/) 是欄位與 enum 的機器可讀規格；[fixtures](contracts/fixtures/) 為參考。所有時間使用 UTC RFC 3339，例 `2026-01-01T00:00:00.000Z`。數值 latency_ms >=0、packet_loss_pct 0–100。每個獨立 demo/test run 具有唯一 run_id；同一 run 的 sequence 從 1 遞增、event_id/command_id 全域唯一，重送同命令沿用 ID 和 payload。每次重設必須換 run_id，不能誤接舊事件。Command 與 ACK 使用同一 command_id/run_id。重複 ID 但不同 payload 視為衝突，拒絕並稽核。

- **Telemetry**: run_id, event_id, sequence, timestamp, active_path, paths.A/B (latency_ms, packet_loss_pct, status UP/DOWN, measured_at)。timestamp 為資料產生時間；各路徑 measured_at 可不同以模擬過期。上傳前另記錄 send timestamp t0，避免將模擬延遲與處理時間混淆。
- **Command**: run_id, command_id, action=SWITCH_PATH, from_path, target_path（兩者必不同，A→B 或 B→A）, trigger_event_id, issued_at。Device 驗證 run、格式、`from_path` 等於目前路徑、目標路徑健康及 command 是否已執行。
- **State**: run_id, active_path, last_command_id, timestamp。last_command_id 為本 run 最近一次成功套用的命令 ID（任一方向）；尚未套用任何命令時為 null，此時必為 A。啟動／reset 發布 A、null。執行成功先改本機狀態，再發布 state，最後發布 ACK；合法命令執行失敗且未切換時，在 FAILED ACK 前重新發布未改變的路徑與 last_command_id。若發布失敗可有界重試同一結果，不重複切換。timestamp 為實際觀測時間，不需每秒重寫。
- **ACK**: run_id, command_id, status=SUCCESS/FAILED, active_path（SUCCESS 為該命令的 target_path、FAILED 為 from_path）, message, timestamp。單一程序生命週期內去重；重啟依 §8 重新協調，不承諾跨重啟 exactly-once。
- **Alarm**: run_id, alarm_id, severity, reason, timestamp。
- **Audit**: run_id, event_id, actor, action, result, timestamp, command_id（可 null）。不要記錄憑證；越權測試結果由實際測試或平台日誌佐證。

## 4. Control semantics (B)
1. 每秒上傳 A/B。以判斷當下 UTC 時間算 `age = now − measured_at`；兩路均適用 `0 ≤ age ≤ 3s`。`measured_at ≤ telemetry.timestamp ≤ now`；格式錯誤、缺值、未來或超齡為不可用。Device 在執行前用同一規則檢查其當下目標路徑量測。跨程序使用可比較時鐘。
2. 以下以「目前路徑」指該筆 telemetry 的 active_path，「備援」指另一路徑。只有新、連續、有效且新鮮的 **目前路徑觀測** 累計異常；其 latency ≥100 ms、loss ≥10% 或 DOWN 均為異常。正常觀測重設為 0；樣本的目前路徑與前一筆不同時（完成切換）重新由 0 計數，不沿用另一路徑的次數。忽略已識別的重複、較舊 sequence 或其他 run，不更新觀測或計數；拒絕同 ID 或同 run/sequence 的衝突內容並記錄。當前 run 的新樣本結構錯誤、目前路徑不可用，或無法判定當前資料的 sequence 時，中斷連續計數；可辨識的新 sequence 仍作為已見水位。遇缺口先歸零，當前有效異常觀測可計為 1。目前路徑最後有效觀測超過 3 秒或尚無資料時清除連續計數，不以靜默補樣。備援的陳舊量測不影響目前路徑的計數，但禁止切換。
3. 只有 run ready、最新 Device state 與樣本的目前路徑一致、該路徑連續至少 3 筆異常、同筆備援為 UP、latency <100 ms、loss <10% 並新鮮，且沒有未解命令，才可建立命令。僅因備援不可用而不能切換時標 BLOCKED 並發出狀態變化警報，不建立命令；條件持續且新樣本的備援恢復健康則進入 PENDING。目前路徑的連續條件消失則解除 BLOCKED。
   - 同一 run 可有多個命令，但同時最多一個未解；每個命令有新的 Command ID，證據依 §9 各自核對。
   - 對外 control_status 依序取：未解命令的 PENDING／UNKNOWN；BLOCKED；最近一個命令的 SUCCESS／FAILED；從未有命令則為 IDLE。因此 BLOCKED 不會隱藏未解結果，解除後恢復顯示最近的控制結果。
   - UNKNOWN（含證據衝突）期間不建立任何新命令，直到取得晚到的完整證據或開始新 run。
   - FAILED 後不以相同條件重複嘗試；須先觀測到目前路徑恢復健康，或備援曾不可用，才可為之後的異常建立新命令。
4. Device 只處理已透過 CSE 核對的命令，驗證 run、格式、`from_path` 為目前路徑與目標路徑健康，在修改本機狀態前再次檢查 generation。跨 run、無效或衝突命令拒絕並記錄；已合法接收但未能執行的命令依 §9 發布結果。
5. 切換後以新的目前路徑套用相同規則；原路徑恢復健康不建立命令。路徑健康由最新量測判斷，不以歷史控制結果代表目前健康。控制結果只依 §9 更新。

### Experimental telemetry acquisition

**Notification** is the normal and default mode: a telemetry notification triggers authoritative CIN retrieval under the [callback trust contract](security-config.md#callback-trust). **Polling** is the W18 baseline: with `TEST_MODE=true`, configure `TELEMETRY_ACQUISITION_MODE=polling` at Controller startup. Retrieve retained telemetry from the same configured CSE as Controller once per second after readiness. Use a single in-flight query; record skipped ticks rather than starting overlapping queries. Use the verified bounded `list_cins` behavior, never repeated `/la` reads as a substitute. Polling depends on [PLAT-01 retained-history validation](platform-preflight.md#整合與驗收門檻).

Both acquisition adapters feed one serialized validation, deduplication, anomaly detection, and control pipeline. Polling filters out other runs and processes previously unprocessed candidates in ascending payload sequence (use stable resource ID order for ties and apply the existing conflict rule). Preserve invalid current-run observations for §4 handling rather than filtering them away as if they never existed. Check freshness at actual evaluation time for each sample in a batch. Repeated CINs, gaps, expired or malformed records, truncated/failed queries, and missing observations must follow §4, including freshness expiry during silence; never infer continuity or invent samples. A failed or incomplete query is not a complete batch.

For Polling only, omit the telemetry SUB from the experimental deployment and ignore any residual telemetry notifications without retrieving or admitting their records. Keep command and ACK subscriptions, readiness checks, generation barriers, reset, and reconciliation unchanged. The §8 subscription check applies to all three subscriptions in Notification mode and to the two active subscriptions plus verified telemetry SUB absence in Polling mode. Test all three notification paths before the comparison. Set the mode before operator start; do not toggle it within a run. Poll timers and in-flight results must obey the same pause and generation checks as callbacks. Use the same OM2M build, setup, and limits in both conditions; only telemetry acquisition and its associated subscription differ.

## 5. Dashboard API (B provides; C consumes)
以 [OpenAPI](contracts/openapi.yaml) 為對外 HTTP 契約。B 負責 Node-RED 同源 hosting（`/` 提供 C 的 `dashboard/index.html`），C 負責 UI。UI 顯示最新觀測狀態與控制結果，依 §4 標示量測缺失或過期，不自行推斷命令成功。事件投影使用 Controller 已接納的警報與稽核資料：alarm 使用 `alarm_id` 投影 `ALARM`，`message` 為 reason、`command_id` 為 null；audit 使用 `event_id`，`message` 為 `action + ": " + result`，保留 `command_id`。命令發送為 `COMMAND`，§9 任何結果轉移為 `ACK`，其他 audit 為 `SYSTEM`；若記錄狀態或安全稽核可使用 `STATE` 或 `SECURITY`。Controller 產生不重複 ID，重送不得另建事件；API 不直接投影重複的原始 ACK。

## 6. Test control API (B provides; C consumes)
僅在明確開啟 TEST_MODE 時可用，限同主機受控介面，測試操作須驗證 `X-Test-Token`（由本機環境提供，不提交 Git、不硬編碼在前端；不可把 loopback 當跨主機授權）。一般 Dashboard 唯讀；demo 優先由 C 的本機 CLI 測試工具觸發，避免在瀏覽器存放 token。不要求測試面板；若實作，須另經授權設計。以下為 Node-RED 對 C 的統一介面，Device 內部 reset/inject 呼叫由 B 實作，不要求 C 直連 Device。

reset 並不刪除 CSE 歷史；成功條件見 §8。scenario 只改變當前 run 的故障／傳輸條件，不能直接改變 active_path；套用成功不代表切換成功。

v0.4 在同一端點、同一授權下新增逐路徑操作，只改變指定路徑的品質，另一路徑、run、歷史與已設定的測試 hook 均不變：

| Scenario | 效果 |
|---|---|
| FAULT_A / FAULT_B / FAULT_ALL | 指定路徑自下一筆起持續異常（200 ms、20%）。 |
| RECOVER_A / RECOVER_B / RECOVER_ALL | 指定路徑自下一筆起恢復正常並重新更新量測時間。 |

這六項的成功回應另含必填布林 `changed`。`changed=false` 表示指定路徑原本已是該狀態：不產生 audit 事件或 CIN。原有情境的效果與回應格式不變，且仍同時設定兩條路徑。

情境（由 B 實作、C 驗收）：

| Scenario | 精確觸發條件與效果 |
|---|---|
| NORMAL | A/B 品質正常，不改 active_path。 |
| TRANSIENT | 下一筆 A 異常，其後恢復；B 正常。 |
| PERSISTENT | A 自下一筆起持續異常，B 正常。 |
| BOTH_BAD | A/B 自下一筆起持續異常。 |
| STALE_BACKUP | 停止更新 B.measured_at；待 age>3s 才使 A 持續異常。 |
| LINK_DOWN | A 自下一筆起 DOWN，B 正常；仍需三筆。 |
| RECOVERY | 恢復 A/B 品質，不改 active_path；在成功切換後執行。 |
| ACK_DROP | 等同 PERSISTENT；下一個合法切換成功後發布 state，但不建立該 command 的 ACK CIN（含重送）；測試結果保持 UNKNOWN。 |
| ACK_NOTIFY_DROP | 等同 PERSISTENT；正常發布 state/ACK CIN，但 Controller 測試 hook 忽略該命令的 ACK 通知；逾時後以 CSE 查詢核對成功。不是宣稱 CSE 本身丟包。 |
| EXECUTION_FAIL | 等同 PERSISTENT；下一個合法命令執行前模擬失敗，保留 A，發布 FAILED ACK 與實際 state。 |

情境成功回應 `applied_at` 是 Device 已套用設定的時間；STALE_BACKUP 的 A 異常延後生效，t_fault 另記實際異常開始。故障旗標只作用於當前 run，reset 清除。重複事件／命令與晚到舊命令由 B 提供可重現測試 hook 或 fixture，不需對外新增一般 API。每個 testcase 除 RECOVERY/duplicate 測試外從新 run 開始。失敗命令不以相同條件自動重試（§4.3）。以上原有情境以初始路徑 A 描述。

## 7. Timing and measurements (B instruments; C evaluates)
各時間以同一主機的可比較時鐘記錄（UTC epoch ms 或 RFC3339 UTC）；同一程序內 timeout 用 monotonic clock。跨程序時鐘不一致或時鐘跳變造成負值時標記無效。記錄 run_id、event_id、command_id、時間及結果。
- t_fault: test scenario 實際生效；t0: 該筆 Telemetry 第一次開始 POST；t1: Controller 第一次收到後續成功核對的該通知時（保留接收時刻）；t2: Controller 開始 POST command；t3: Device 執行成功或確定未切換；t4: Controller 確認 ACK + state。
- Notification=t1-t0；Configuration=t3-t2；Control=t4-t2；E2E=t4-t0；Total=t4-t_fault。t0/t1 依 run_id 與 event_id 關聯；命令 E2E 使用 trigger_event_id；t2/t3/t4 關聯 command_id。不可用模擬的 latency_ms 代替上述實測。
- B 在 repository 根目錄下的 `runtime/measurements/device.jsonl` 與 `runtime/measurements/controller.jsonl` 分別輸出 UTF-8 JSON Lines（每行一筆 `measurement.schema.json`）；各程序單獨寫檔，追加並及時 flush，reset 不截斷。C 讀兩檔合併，以 run_id、event_id、command_id 關聯；正式結果另輸出到 results/，不提交 runtime/。

| stage | 時間點 | 來源 |
|---|---|---|
| FAULT_INJECTED | t_fault | device |
| TELEMETRY_SENT | t0（每筆；首次送出） | device |
| TELEMETRY_RECEIVED | t1（首個有效通知） | controller |
| TELEMETRY_ACQUIRED | t_acq: first serialized admission of a new, authoritative, valid, fresh observation of the active path (A before the first switch) into the shared §4 logic, in either mode | controller |
| FAULT_DETECTED | Timestamp of a transition to three consecutive valid abnormal observations of the active path, before eligibility of the alternate is considered | controller |
| COMMAND_SENT | t2（首次送出） | controller |
| COMMAND_EXECUTED | t3（成功或失敗） | device |
| CONTROL_CONFIRMED | t4（ACK + State 證據完整） | controller |
| CONTROL_TIMEOUT | 5s 確認逾時 | controller |
| CONTROL_FAILED | 確認失敗 | controller |

`timestamp_ms` 為 UTC Unix epoch 整數毫秒；`event_id` 是觸發 Telemetry 的 ID；FAULT_INJECTED 則為第一筆受故障影響的 Telemetry 的 ID，null 表示缺少此證據，使用端不得猜測。`command_id` 在命令相關階段必填，前置階段為 null。控制命令相關的 event_id 必須等於 trigger_event_id。COMMAND_EXECUTED 只記 OK 或 FAILED；CONTROL_TIMEOUT 只表示未準時取得完整證據。重複通知不覆蓋首次 t0/t1/t2，重複命令不產生第二筆 COMMAND_EXECUTED。CONTROL_TIMEOUT 後的 CONTROL_CONFIRMED 為晚到；判定準時依 §9 的 monotonic deadline，時鐘跳變不得將晚到結果轉為準時。試驗歸類及統計依 [驗收計畫](ACCEPTANCE.md)。

For the comparison, acquisition latency is `t_acq − t0` for the same run/event: first Device telemetry POST attempt to first admission, including retrieval and queuing in both modes. `t1 − t0` is an optional Notification-only diagnostic and is not a comparison endpoint. Detection latency is `t_detect − t_fault`, where `t_fault` is actual Device fault onset, not scenario request time, and `t_detect` is the first matching post-onset `FAULT_DETECTED` in that run. B records each transition independently of fault-injection metadata and even if no command follows. B also identifies the first fault-affected telemetry Event ID in Device evidence keyed by Run ID, even if its POST fails. Confirmation latency is `t4 − t2` from first command POST attempt to the Controller's first complete consistent SUCCESS ACK and State decision; fault-to-confirmation is `t4 − t_fault`. Retain late and revoked confirmations as evidence and distinguish them in reporting. Assess timeliness by §9, not wall-clock subtraction. Both new measurement stages use `outcome=OK`, the observed Event ID, and `command_id=null`; neither invents a timestamp when evidence is missing.

Keep condition and experiment metadata keyed by Run ID outside CINs. For HTTP accounting, use sanitized attempt evidence from actual transport logs/counters (A covers CSE, B covers app, C covers runner and aggregation). Record attempt start time, request class/direction, and a request/attempt identifier or equivalent auditable counter; use Run ID where attributable. Log responses separately as outcomes, not new requests. The counting window and treatment of missing coverage are defined in [Acceptance](ACCEPTANCE.md#http-request-accounting).

## 8. Lifecycle and readiness (A orchestrates; B implements)

啟動次序：A 啟動並檢查專案 IN-CSE → 初始化 AE/CNT/ACP → 啟動 B 的 Device/Controller（paused，callback 可回應 vrq）→ A 建立並驗證三個 subscription → A 呼叫 Controller 內部 start → B 完成共同 run 初始化 → readiness true → C 開啟 Dashboard。一般模式不依賴 TEST_MODE 或 Test Token。A 擁有 scripts/ 的啟停入口及環境文件；B 提供下列接口。停止先停止新控制及 telemetry，再停止應用；不要刪除 CSE 歷史或停止其他 Lab 的服務。

內部 HTTP 只綁定受控本機介面，所有 POST 使用 `X-Internal-Token`（與 X-Test-Token 分離，從環境提供）；不讓瀏覽器取得 token。Device 的 internal/test/scenario 同樣要求 TEST_MODE=true。以下接口為部署／B 模組內部契約，非一般 Dashboard API。

| Service | Method / path | Request | 200 response |
|---|---|---|---|
| Device/Controller | GET /healthz | none | `{ "callback_ready": true, "run_ready": false, "run_id": null }`（實際值） |
| Controller | POST /internal/run/start | `{}` | reset-response schema |
| Device | POST /internal/run/prepare | `{ "run_id": "..." }` | `{ "run_id": "...", "prepared": true }` |
| Device | POST /internal/run/resume | `{ "run_id": "..." }` | reset-response schema |
| Controller | POST /internal/run/pause | `{}` | `{ "paused": true }`（先關決策 gate，再協調 Device pause） |
| Device | POST /internal/run/pause | `{}` | `{ "paused": true }` |
| Device | POST /internal/test/scenario | scenario-request schema | scenario-response schema |

`callback_ready` 只代表可接收通知驗證。`/healthz` 回報本機狀態，不遞迴查詢 peer；未安裝 Run ID 為 null，已安裝但 paused 可回該 ID 且 `run_ready=false`。內部 POST 先驗 token（缺少或無效為 `401 UNAUTHORIZED`）；測試 scenario 驗 token 後若 TEST_MODE 關閉回 `403 TEST_DISABLED`。無效 body `400 INVALID_REQUEST`；run 不符或 lifecycle 操作進行中 `409 CONFLICT`；未就緒 `503 NOT_READY`；必要依賴不可達 `503 DEPENDENCY_UNAVAILABLE`。A 僅在三組訂閱驗證後呼叫 start；已 ready 則 409。正常與測試模式的 start 都建立全新 run，不依賴 test token。Test reset 只能在本次 Controller 程序曾成功 start 且訂閱驗證仍有效時恢復未就緒 run；首次啟動及已偵測到 peer 失效時須由 A 重新核對回呼／訂閱並執行 start，不能由 test token 跳過這個 gate。

Start 與 test reset 共用 B 的 coordinator，並與 scenario 序列化：Controller 先關 gate，再取得 Device pause 確認。Controller 生成全新 Run ID；Device prepare 在與命令相同的 lock／序列佇列內，等待既有執行結束或使其失效，切換 generation、重設 A、sequence、去重與旗標，發布初始 state 後回 prepared。Controller 清除舊計數、pending 及快取，向 CSE 核對初始 state，安裝新 Run ID，再呼叫 resume。Device 只可 resume 已 prepared 的相同 Run ID，才允許 telemetry；Controller 只在收到匹配 resume 成功回應並查到 Device 同 run ready 後開 gate，才回 `ready=true`。Controller 尚未 ready 時收到的資料不控制。pause 可重複呼叫；未知 prepare/resume 結果不得當成功，不以同 run 重試流程。

兩邊啟動時預設 paused、run_id=null。雙方在 ready 後每秒檢查 peer `/healthz`（Controller 從成功 resume 開 gate，Device 在 Controller ready 前不執行命令）；Controller 送命令前及 Device 修改狀態前須取得同 run、peer ready 的健康回應。Peer 重啟、失去去重狀態、回應不符或探測逾時，立即關閉本機控制 gate；Controller 同時撤銷 test reset 資格，Device 亦停止 telemetry。探測 timeout ≤1 秒，其他內部請求單次 ≤5 秒。Resume 後 Device 可在最多 5 秒交接期間等待 Controller 同 run ready；期間不得執行命令，peer 無回應、run 不符或交接逾時則 pause。任何不確定的 lifecycle 回應回 503、保持 Controller 不 ready 並有界嘗試 pause；不得因遲到成功回應自行恢復。新一次協調必須先取得 pause 確認並建立新 run。Controller 處於未就緒時 Dashboard 依 OpenAPI 回 503。所有 callback、timer、HTTP 完成及 Device 最終狀態修改在本機序列化邊界內重查 generation；本規則隔離新 run，並不承諾能瞬時發現遠端程序崩潰。保留舊 CIN 並依 run 過濾。

## 9. ACK reconciliation

Controller 在開始第一次 POST 前，先在同一序列化步驟安裝 PENDING、命令關聯及 monotonic `t2`。完整證據進入此序列化判斷時 `elapsed ≤ 5s` 視為準時（等於 5 秒時證據優先；計時器僅在 `elapsed > 5s` 將未解命令轉為逾時）。即使 HTTP 回應未完成，也接受已核對 CSE 的合法 ACK；HTTP 成功只代表 CIN 已建立，通知成功只代表送達。CREATE 回應失敗、不明或逾時只記錄傳輸結果，不覆蓋控制證據，也不當作未執行；維持 PENDING 至證據完整或 deadline。本版不自動重送命令。

只接納當前 run 且與該 Command ID 匹配的 ACK，ACK 時間須在 `[issued_at, now]`；State 必須同 run 且不是未來資料，作為執行證據的時間須在 `[issued_at, ACK.timestamp]`。以下「目標」與「來源」指該命令的 target_path 與 from_path。成功 State 的 `last_command_id` 必須為該命令；失敗證據為 Device 在失敗 ACK 之前重發的來源路徑與先前的 last_command_id。較早命令的 ACK 或 State 永不能確認較晚的命令；已結案命令若收到內容不同的 ACK，只記安全稽核，不改變目前結果。單獨的 State 仍可更新 Dashboard 觀測，但不能證明命令結果。ACK 相同 payload 視為重複，不重設期限；同一 run/command 的不同合法 ACK payload 視為衝突，不以最後到達者覆蓋。各次查詢失敗不撤銷已完整確認的證據，但新發現的真實矛盾依下表處理。

| 證據 | 結果 |
|---|---|
| 兩筆合法 ACK 互相矛盾、FAILED 與同命令已套用目標並存，或 SUCCESS 與同 run 在 ACK 時刻或之後仍為來源的 State 並存（下一個命令發出後的 State 不用來判斷前一個命令） | UNKNOWN；即使先前已確認也撤銷，保留 pending_command_id、記錄衝突，不再推定結果，等待新 run。早於成功 ACK 且未晚於已套用目標證據的來源 State 不構成衝突；若另有目標證據，時間晚於它的來源 State 也構成衝突。 |
| 唯一匹配 SUCCESS ACK，且有一致的目標 State | SUCCESS；首次完整證據晚於 deadline 時，先記 CONTROL_TIMEOUT，再記晚到成功，不算準時。 |
| 唯一匹配 FAILED ACK（active_path 為來源），且有一致的來源 State、無相反證據 | FAILED；在 deadline 後才得知則先記 CONTROL_TIMEOUT，再記失敗。 |
| 證據缺失或暫無法查得 | 未解命令在期限內為 PENDING；期限一過先標 UNKNOWN、記一次 CONTROL_TIMEOUT 並開始核對。舊 run 資料忽略。 |

處理 ACK 後查 State；期限內 State 尚未可見可有界重查。逾時後立即開始最多 3 輪保留歷史查詢（兩容器各一次，每次查詢整體 timeout ≤5 秒，輪間 1 秒）；ACK 依 run/command 過濾，State 依上表核對，不能只看最新 ACK。晚到有效通知可觸發核對；不同來源找到相同 ACK 不另計。未找到不是未執行證據。Device 對相同命令與 payload 重用原 ACK（ACK_DROP 除外），不再執行；同一 ID 不同 payload 拒絕並稽核。若未來增加有界重傳，必須重用 ID 和 payload。

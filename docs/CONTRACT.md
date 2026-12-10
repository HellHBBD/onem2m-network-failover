# Interface Contract — draft v0.2

本文件是三人共同約定的建議介面；Proposal 已確認不需修改，但以下細節由團隊核准後生效。任何 JSON Schema 與本文件不一致應先修正再實作。所有欄位名稱及 enum 區分大小寫。

## 1. Scope and environment
單一 IN-CSE、Device AE（Python）、Controller AE（Node-RED）、Dashboard（原生 Web）。兩條路徑 A/B；初始 A；A 持續異常且 B 健康時只執行 A→B。主路徑恢復不自動切回；B 後續異常發出警報，不加入自動 failback。此為控制應用模擬，非真實封包路由。暫不做 Mininet、多路徑、AI、跨 CSE 或大型壓測。

預設同一主機，CSE 8080、Node-RED 1880、Device callback 8001，均為可調整預設值，不能假定已可用。URL 與 originator 由 A 驗證後配置，不硬編碼；只有初始化工具使用管理員權限。不要將真實 originator/憑證放入 repo。正式 demo 使用既有 Lab 環境、專案專用 AE 名稱與資源。若以容器或其他主機執行，127.0.0.1 的 callback 可能不可達，須另行配置。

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

每筆資料用 POST ty=4 建立 CIN；`con` 存放 UTF-8 JSON 序列化字串。A 提供實際 base URL、各 AE-ID/Originator、`X-M2M-RI` 生成規則、CREATE/RETRIEVE RSC 驗證及 `contracts/python-api.md` 定義的 helper，B/C 不自行假定 CSE URI。HTTP 狀態與 oneM2M RSC 均需驗證。JSON notification 中先區分驗證請求（vrq）與資源事件（nev），解析 representation 及 CIN，回應依實際 CSE 支援行為測試。回呼成功不等於命令執行成功。

| CNT | Writer | Reader (business) | Subscription target |
|---|---|---|---|
| telemetry | Device | Controller, Viewer | Controller `/notify/telemetry` |
| commands | Controller | Device, Controller | Device `/notify/commands` |
| acknowledgements | Device | Controller | Controller `/notify/ack` |
| state | Device | Controller, Viewer | none; retrieve as needed |
| alarms | Controller | Controller, Viewer | none |
| audit | Controller | Controller | none |

Viewer 僅需要唯讀 Dashboard；但 A 必須建立獨立測試用 Viewer 身分以完成 CSE 正反向授權測試；不要求瀏覽器直接存取 CSE。ACP 管理員保留 pvs；以上僅為業務權限，不含初始化、Discovery、Subscription/NOTIFY 所需額外授權。A 負責驗證角色正反向測試、獨立可信身分（不能將 Originator header 當認證）、資源限制、通知限制及 TLS 支援/明文風險。CSE 通知 endpoint 必須先 ready，再建立 subscription。實際支援差異應記錄；不可用應用層補救冒充 CSE 規格符合。

建議 mni：telemetry 600、commands 200、acknowledgements 200、state 100、alarms 200、audit 1000；mbs/mia、enc/exc 與 subscription expiration 由 A 設定並測試，不應在 demo 中途因上限耗盡而無聲停止通知。清理只限明確核准的專案資源。

## 3. Payload contract
`contracts/schemas/*.schema.json` 是欄位與 enum 的機器可讀規格；`contracts/fixtures/*.json` 為參考。所有時間使用 UTC RFC 3339，例 `2026-01-01T00:00:00.000Z`。數值 latency_ms >=0、packet_loss_pct 0–100。每個獨立 demo/test run 具有唯一 run_id；同一 run 的 sequence 從 1 遞增、event_id/command_id 全域唯一，重送同命令沿用 ID 和 payload。每次重設必須換 run_id，不能誤接舊事件。Command 與 ACK 使用同一 command_id/run_id。重複 ID 但不同 payload 視為衝突，拒絕並稽核。

- **Telemetry**: run_id, event_id, sequence, timestamp, active_path, paths.A/B (latency_ms, packet_loss_pct, status UP/DOWN, measured_at)。timestamp 為資料產生時間；各路徑 measured_at 可不同以模擬過期。上傳前另記錄 send timestamp t0，避免將模擬延遲與處理時間混淆。
- **Command**: run_id, command_id, action=SWITCH_PATH, from_path=A, target_path=B, trigger_event_id, issued_at。Device 驗證 run、格式、目前路徑、備援健康及 command 是否已執行。
- **State**: run_id, active_path, last_command_id (初始 null), timestamp。成功執行後先更新真實模擬狀態，再發布 state，最後發布 ACK。若寫 state/ACK 失敗可重試回報，不重複執行切換。State 需可追溯至目前 run/command。last_command_id 只代表最後一次成功改變設備路徑的命令；失敗命令不得覆蓋。啟動／reset 先發布 A、null 的初始 state，成功切換後發布新 state；每次回報使用實際狀態時間，不需要每秒重寫 state。
- **ACK**: run_id, command_id, status=SUCCESS/FAILED, active_path, message, timestamp。重複已處理命令回傳先前 ACK，不改動狀態。第一版只承諾單一程序生命週期內去重；重啟後須先重設或重新核對，不能聲稱跨重啟 exactly-once。
- **Alarm**: run_id, alarm_id, severity, reason, timestamp。
- **Audit**: run_id, event_id, actor, action, result, timestamp, command_id（可 null）。不要記錄憑證；越權測試結果由實際測試或平台日誌佐證。

## 4. Control semantics (B)
1. 每秒上傳 A/B 資料。A abnormal := latency>=100ms OR loss>=10% OR Link DOWN。連續 3 筆異常才觸發（包括 DOWN；這是本契約的簡化選擇）。正常樣本重設計數；忽略重複與錯序；新 sequence 的無效／過期樣本中斷連續計數；sequence 缺口重設連續計數（當前有效異常樣本可計為 1），不能把同一樣本算三次。對無效資料不採取切換，記錄原因。
2. B healthy := latency<100ms AND loss<10% AND Link UP AND age<=3s。age = Controller 當前時間 − measured_at；時間戳記無效/來自未來、缺少資料或資料過期均視為 UNKNOWN，不切換。A 的監控資料亦需有效及新鮮。跨主機需時鐘同步；本機量測優先。
3. 僅在 A 異常已確認、B healthy、當前沒有 pending/unknown 命令且本 run 尚未有終止失敗命令時建立唯一 Command。B 不可用則 BLOCKED/警報，不發命令。告警按狀態變化記錄，避免每秒重複告警。
4. Controller 自開始送出 command HTTP request 起等待確認，超過 5 秒仍未確認即標 UNKNOWN，不等於失敗。CSE CREATE 成功只表示資源建立。Device 收到命令後獨立再驗證 B、前置狀態及 run_id，原子化去重/更新本機狀態，回報 ACK/State；不符合則 FAILED。未知結果不可盲目建立新 Command。
5. Controller 僅在 matching SUCCESS ACK 與有效 state（同 run_id、last_command_id、active_path=B）一致時標 SUCCESS。收到 FAILED 則記錄 FAILED 並核對 state。逾時後先 retrieve ACK/state，依 §9 的 run_id/command_id 查找保留紀錄，若取得完整一致證據可核對確認；只有 B state 不足以證明該 command 有成功 ACK，可呈現觀測狀態但控制結果仍 UNKNOWN。重送為選配，必須同 ID、同 payload、有上限，且不得在未知狀態下發新 ID。
6. 不自動回到 A；B 後續異常僅警報，不下發 B→A 命令；此單向控制不另外實作冷卻計時器。重複/錯序 ACK、通知、非目前 run 的資料不得覆蓋目前狀態。CSE 不可用須回報連線錯誤，有限次重試。

## 5. Dashboard API (B provides; C consumes)
Base URL: Node-RED origin；B 負責同源靜態檔案 hosting（`/` 提供 C 的 dashboard/index.html）；C 負責 UI 檔案。以 `contracts/openapi.yaml` 為 HTTP 介面與狀態碼規格，JSON Schema 為 payload 結構規格。成功 `200 application/json`。失敗 `400`（格式/情境無效）、`401/403`（未授權）、`409`（run/狀態衝突）、`503`（服務未就緒/依賴不可用），JSON error `{ "error": { "code": "NOT_READY", "message": "..." } }`；不得把假成功作為正常回應。

| Method / Path | Response body | Semantics |
|---|---|---|
| GET /api/status | status schema | 最新 run_id、active_path（最後觀測的 state；無觀測為 null）、state_timestamp（可 null）、control_status、last_command_id（最後成功執行的命令）、pending_command_id（待核對 PENDING/UNKNOWN；否則 null）、latest_telemetry（可 null）、updated_at |
| GET /api/telemetry?limit=60 | telemetry-response schema | 當前 run 最近 N 筆，依 sequence 由舊到新；limit 1–600，預設 60 |
| GET /api/events?limit=100 | events-response schema | 當前 run 事件，timestamp 由舊到新；limit 1–200，預設 100；alarm/audit/控制結果映射為 event |

UI 只讀取以上資料更新畫面，不自行判定成功或改 active_path。active_path 是最後觀測到的 state，不是保證目前仍可用；state_timestamp 是該狀態記錄的時間，updated_at 是 API 快照更新時間。利用當前 run 的 latest_telemetry.timestamp 及各路徑 measured_at 標示資料過期（>3 秒）或缺失，勿把歷史 SUCCESS 當成現在網路正常。SUCCESS 表示已確認 A→B，需有 active_path=B、非 null last_command_id 與 state_timestamp；PENDING/UNKNOWN 需有 pending_command_id，終止狀態清空該欄位。逾時時可顯示最新觀測值，但 control_status 必須反映 UNKNOWN。API 若無最新資料可用 status 中 null 表示，若整體不可用則 503。測試介面與一般 Viewer 分離。

## 6. Test control API (B provides; C consumes)
僅在明確開啟 TEST_MODE 時可用，限同主機受控介面，測試操作須驗證 `X-Test-Token`（由本機環境提供，不提交 Git、不硬編碼在前端；不可把 loopback 當跨主機授權）。一般 Dashboard 唯讀；demo 優先由 C 的本機 CLI 測試工具觸發，避免在瀏覽器存放 token。不要求測試面板；若實作，須另經授權設計。以下為 Node-RED 對 C 的統一介面，Device 內部 reset/inject 呼叫由 B 實作，不要求 C 直連 Device。

| Method / Path | Request / response | Semantics |
|---|---|---|
| POST /api/test/reset | `{}` → reset-response | 將 Controller/Device 重設為初始 A、計數 0、清空 pending/去重/測試旗標（不刪 CSE 歷史），生成新 run_id；同步完成後才回 ready=true，否則 503/409。依 §8 的同步 barrier 暫停上傳並隔離舊命令；忽略舊 run 的延遲通知，失敗不可繼續測試 |
| POST /api/test/scenario | scenario-request → scenario-response | request 含目前 run_id、scenario；僅改變 Device 的故障/傳輸模擬條件，不能直接將 active_path 改 B；回應表示情境已套用，不代表切換成功 |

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

情境成功回應 `applied_at` 是 Device 已套用設定的時間；STALE_BACKUP 的 A 異常延後生效，t_fault 另記實際異常開始。故障旗標只作用於當前 run，reset 清除。重複事件／命令與晚到舊命令由 B 提供可重現測試 hook 或 fixture，不需對外新增一般 API。每個 testcase 除 RECOVERY/duplicate 測試外從新 run 開始。失敗命令不自動產生新 ID；本 run 結束後以 reset 重試。

## 7. Timing and measurements (B instruments; C evaluates)
各時間以同一主機的可比較時鐘記錄（UTC epoch ms 或 RFC3339 UTC）；同一程序內 timeout 用 monotonic clock。跨程序時鐘不一致或時鐘跳變造成負值時標記無效。記錄 run_id、event_id、command_id、時間及結果。
- t_fault: test scenario 實際生效；t0: 觸發切換的最後一筆異常 Telemetry 開始 POST；t1: Controller 收到該通知；t2: Controller 開始 POST command；t3: Device 執行完畢；t4: Controller 確認 ACK + state。
- Notification=t1-t0；Configuration=t3-t2；Control=t4-t2；E2E=t4-t0；Total=t4-t_fault。t0/t1 必須關聯 trigger_event_id；t2/t3/t4 關聯 command_id。不可用模擬的 latency_ms 代替上述實測。
- B 在 repository 根目錄下的 `runtime/measurements/device.jsonl` 與 `runtime/measurements/controller.jsonl` 分別輸出 UTF-8 JSON Lines（每行一筆 `measurement.schema.json`）；各程序單獨寫檔，追加並及時 flush，reset 不截斷。C 讀兩檔合併，以 run_id、event_id、command_id 關聯；正式結果另輸出到 results/，不提交 runtime/。

| stage | 時間點 | 來源 |
|---|---|---|
| FAULT_INJECTED | t_fault | device |
| TELEMETRY_SENT | t0（每筆；首次送出） | device |
| TELEMETRY_RECEIVED | t1（首個有效通知） | controller |
| COMMAND_SENT | t2（首次送出） | controller |
| COMMAND_EXECUTED | t3（成功或失敗） | device |
| CONTROL_CONFIRMED | t4（ACK + State 證據完整） | controller |
| CONTROL_TIMEOUT | 5s 確認逾時 | controller |
| CONTROL_FAILED | 確認失敗 | controller |

`timestamp_ms` 為 UTC Unix epoch 整數毫秒；`event_id` 是觸發 Telemetry 的 ID（FAULT_INJECTED 可 null），`command_id` 在命令相關階段必填，前置階段為 null。`outcome` 為 OK / FAILED / TIMEOUT。控制命令相關的 event_id 必須等於 trigger_event_id。重送不覆蓋初次 t0/t2；重複通知不覆蓋 t1，重複命令不產生第二筆 COMMAND_EXECUTED。每個 run 的缺漏、負值、逾時與晚到確認均須保留證據；E01 成功僅計入 5 秒內完成的確認，晚到確認單列。E02 使用這些準時成功案例的 Control latency，報告 n、nearest-rank P95 與失敗數。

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

`callback_ready` 只代表可以接收通知驗證，不代表 run 可控制；`run_ready` 僅於初始化完成後 true，run_id nullable。錯誤使用共用 error schema 與 400/401/403/409/503。A 只能在三組訂閱驗證後呼叫 start；已 ready 時 start 回傳 409，不隱式重設。正常啟動建立全新 run；若任一服務重啟或丟失去重狀態，停止控制並重新執行完整啟動，不接續舊 run。

Start 與 test reset 共用 B 的 lifecycle coordinator：先關閉 Controller 決策 gate、令 Device pause；Device prepare 在同一 lock/serialized queue 內等待既有執行完成或使其失效，切換 generation、重設 active_path=A、sequence、去重與故障旗標，發布新 run 的初始 state，回 prepared。Controller 清空舊計數/pending/cache、驗證新 state、安裝新 run_id，再呼叫 resume；成功才開 gate 並回 ready=true。初始化期間收到的 telemetry 不用於控制；首筆接受樣本開始計數。每次 reset 使用全新 run_id，並與 scenario 操作序列化。Device 在真正修改 active_path 前、在同一鎖內再次檢查 run_id/generation；舊 run 不得執行或改寫新 run。所有 timer、回呼、HTTP 完成處理也須核對 generation。已送出的舊 CSE 紀錄可以保留，讀取時按 run 過濾。所有內部請求與等待有界（建議單次 HTTP 5 秒），失敗回 503、保持 Controller gate 關閉、嘗試 pause，不回 ready=true；重新執行協調流程才能恢復。

## 9. ACK reconciliation

Controller 從第一次 command POST 開始用 monotonic 5s deadline，包含 HTTP request 本身。收到成功 ACK 時查詢 state；若 state 尚未可見，在 deadline 內有限重查。逾時先標 UNKNOWN 並記 CONTROL_TIMEOUT，不直接重送。以 A 提供的 retained-CIN 查詢方法在 `acknowledgements` 與 `state` 內查找同 run_id、command_id（state.last_command_id）的紀錄，不能僅使用 `/la`。確認 state 的時間不得早於 command.issued_at，且與匹配 SUCCESS ACK 同為 B；排除衝突資料與已失效 run。查詢最新 state 可更新觀測路徑，但單有 B state 不足以證明控制成功。

| 證據 | 結果 |
|---|---|
| 匹配 SUCCESS ACK + 匹配且一致 state B | SUCCESS；若在 deadline 後才確認，另記 late confirmation，不計入準時成功。 |
| 匹配 FAILED ACK | FAILED；查詢 state 並呈現實際狀態。 |
| 缺 ACK、缺 state、衝突、過期 run 或查詢失敗 | UNKNOWN；保留 pending_command_id，不發新命令。 |

初次逾時查詢最多 3 次（每次 HTTP timeout ≤5s，間隔 1s）；晚到有效通知仍可觸發核對。同命令重送屬選配且保持同 ID/payload、有界，不影響基本驗收。重送時已執行的結果只重新發布 ACK，不再次執行；ACK_DROP 測試旗標例外地抑制 ACK 直到 reset。未找到保留紀錄不是未執行的證據。UNKNOWN 或 FAILED 不自動產生新 ID，避免重複控制；以人工確認後 reset 進入新 run。

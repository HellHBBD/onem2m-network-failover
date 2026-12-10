# Acceptance plan — freeze candidate v0.3

所有下列狀態目前均為 NOT RUN，不能將 fixtures 當實測。核心目標來自已確認 Proposal；新增細部規則為團隊建議。

| ID | Scenario | Expected | Owner |
|---|---|---|---|
| P01 | 啟動專案專用 IN-CSE | 記錄版本/URL、可 CREATE & RETRIEVE | A |
| P00 | 一般模式啟動（TEST_MODE=false） | callback ready → 訂閱 → start → run ready；訂閱失敗不得開始控制 | A+B |
| P02 | callback ready、建立 subscription | 驗證通知與新增 CIN 通知確實抵達 | A+B |
| F01 | NORMAL | 無誤報、A 不切換 | B+C |
| F02 | TRANSIENT | 未達連續 3 筆，不發 command | B+C |
| F03 | PERSISTENT | A→B；相同 command_id 的 ACK + State 一致，且只執行一次 | B+C |
| F04 | BOTH_BAD | 第三筆有效 A 異常後 BLOCKED，無命令且告警；B 恢復健康且 A 仍連續異常時可切換；A 恢復或中斷連續條件則回 IDLE | B+C |
| F05 | STALE_BACKUP | B 資料 >3s，禁止切換 | B+C |
| F06 | duplicate/out-of-order telemetry | 不重複計數；gap 不誤判連續 | B+C |
| F07 | duplicate command | 執行一次；重送相同 ACK | B+C |
| F08 | ACK_DROP | 5s 時 UNKNOWN；retrieve state/ACK；若無完整證據，不標 SUCCESS | B+C |
| F09 | EXECUTION_FAIL | 匹配 FAILED ACK 與新發布的 A/null state 才可確認 FAILED，不假報成功 | B+C |
| F10 | RECOVERY after F03 | 保持 B，不反覆切換 | B+C |
| F11 | LINK_DOWN | 按約定連續 3 筆觸發，B 正常才切換 | B+C |
| F12 | CSE 暫時不可用 | 連線錯誤、有限重試、無假成功 | A+B+C |
| F13 | reset + late old-run notification / in-flight command | 舊命令不能修改新 run；測 pause/prepare/resume 回應遺失，503、不開 gate；只有成功協調新 run 才恢復 | B+C |
| F14 | ACK_NOTIFY_DROP | 5s 時 UNKNOWN；查詢同 run/command 的 ACK + state 後 SUCCESS，記 late confirmation | B+C |
| F15 | ACK/State 衝突 | FAILED ACK + 匹配 B state、互斥 ACK、確認後同 run 回 A 均為 UNKNOWN；矛盾晚到亦不得保留成功或下發新 ID | B+C |
| F16 | Test mode／token／run 衝突 | 測試模式關閉 403；啟用時無效 token 401、ready 時 scenario 的 run 不符 409；不改狀態 | B+C |
| F17 | 邊界與連續性 | 分別測 latency=100 ms、loss=10%、DOWN 計異常；兩路 age=3s 有效、>3s 不可用。遺失、序號缺口、過期 A、未來時間或無效資料不得補足三連；重複／錯序不得重算 | B+C |
| F18 | ACK 時序 | ACK 早於 CREATE 回應仍核對；CREATE 回傳不明不得直接標 FAILED；相同 ACK 不重複計；完整證據恰好 5s 準時，超過則先逾時再記晚到。以受控時鐘測等號邊界 | B+C |
| F19 | 任一服務重啟／未 start 的冷啟動 | peer 探測後關 gate，Dashboard 及 test reset 回 503，舊命令不進入新 run；A 驗證回呼／訂閱並 start 後才恢復 | A+B+C |
| F20 | F03 後 B 異常 | 發警報、不發反向命令；歷史 SUCCESS 與 B 當下健康分開呈現 | B+C |
| F21 | HTTP 邊界 | ready 但空歷史為 `items=[]`；過期觀測可呈現但標示 stale；未就緒或已知依賴失效為 503；事件同時同序以 ID 排定 | B+C |
| S01 | Device/Controller 各自使用允許身分寫入 | CREATE 正常，RSC 正確 | A |
| S02 | Device 或 Viewer CREATE commands | CSE 拒絕，保留證據 | A+C |
| S03 | 一般角色未授權 UPDATE/DELETE | CSE 拒絕；另驗證需用的 RETRIEVE、Discovery 及訂閱權限 | A |
| S04 | acpi/pvs、認證、TLS、secret handling | 依 [平台門檻](platform-preflight.md) 分別驗證 ACP 與實際身分綁定；未驗證的安全功能只列限制、不得標 PASS | A |
| S05 | enc/exc/mni/mbs/mia | 驗證接受、讀回、實際限制及通知不靜默消失；未支援列限制，不能標 PASS | A |
| S06 | 不可信回呼與內部控制 | 無法在 CSE 核對的通知不得影響控制；核對失敗不採信 body；缺少或無效內部 token 不改動 run | A+B+C |
| E01 | 20 個獨立 PERSISTENT 試驗 | 至少 19 個依 §9 準時成功；保存所有結果（含失敗、逾時及晚到） | C |
| E02 | Control latency | 準時成功的 Control latency nearest-rank P95 ≤3s（初步目標）；報告成功數、有效量測數、失敗與無效筆數 | C |
| E03 | Demo | UI 來自真實 API，能對照 CSE resource、command/ACK 及測試資料 | C+All |

## Evidence
C 在開始前記錄環境版本、三組訂閱狀態、量測輸出可用性及時鐘條件。每次試驗先確認 TEST_MODE、授權工具、reset 回傳新且 ready 的 Run ID，並確認 Dashboard 呈現同 run 初始 A、IDLE。此時才開始正式 fault injection：runner 在首次送出 PERSISTENT 請求前記錄時點與 Run ID，自此進入分母。此前故障為 setup failure，單列且不計入 20 次；之後的錯誤注入、依賴不可用、逾時、晚到與無效量測都保留，不以重跑取代。有目的地跑滿 20 個已納入試驗；不足則報未完成。

C 每次保存 run_id、command_id（無則 null）、分類、時間戳、失敗原因及環境版本。正式觀測窗自納入起 60 秒，保留該窗內的衝突、逾時和晚到確認；無決議亦不得排除。晚到結果不改為準時；觀測窗內若已撤銷成功，不計入 E01。之後收到的新證據可在診斷補記，不重寫試驗紀錄。E01 依 Controller monotonic 決議判定；若無法確認準時，不計成功。E02 使用準時成功且有有效 `t4−t2` 的樣本，依排序後 `ceil(0.95*n)` 取 P95；另報 median、mean、max、n、未成功分類和缺失或無效筆數。若有準時成功缺少有效延遲，明列覆蓋不足，P95 只能作部分結果；無有效樣本則不可評估。A/B 保存各自的單元和安全證據。兩項目標為課程驗收，不是 SLA。

## Merge gates
M1: P00/P01/P02 與 [平台 preflight](platform-preflight.md) 的資源／通知／歷史查詢門檻（實際串接前完成，可先用 mock 開發）。M2: F01/F03 end-to-end。M3: F01–F21、S01–S06、UI integration（未通過列阻礙與風險）。M4: E01–E03、README、報告與 Demo。實際 deadline 由團隊確認。

# Acceptance plan — draft v0.2

所有下列狀態目前均為 NOT RUN，不能將 fixtures 當實測。核心目標來自已確認 Proposal；新增細部規則為團隊建議。

| ID | Scenario | Expected | Owner |
|---|---|---|---|
| P01 | 啟動專案專用 IN-CSE | 記錄版本/URL、可 CREATE & RETRIEVE | A |
| P00 | 一般模式啟動（TEST_MODE=false） | callback ready → 訂閱 → start → run ready；訂閱失敗不得開始控制 | A+B |
| P02 | callback ready、建立 subscription | 驗證通知與新增 CIN 通知確實抵達 | A+B |
| F01 | NORMAL | 無誤報、A 不切換 | B+C |
| F02 | TRANSIENT | 未達連續 3 筆，不發 command | B+C |
| F03 | PERSISTENT | A→B；相同 command_id 的 ACK + State 一致，且只執行一次 | B+C |
| F04 | BOTH_BAD | BLOCKED；沒有切換命令，警報 | B+C |
| F05 | STALE_BACKUP | B 資料 >3s，禁止切換 | B+C |
| F06 | duplicate/out-of-order telemetry | 不重複計數；gap 不誤判連續 | B+C |
| F07 | duplicate command | 執行一次；重送相同 ACK | B+C |
| F08 | ACK_DROP | 5s 時 UNKNOWN；retrieve state/ACK；若無完整證據，不標 SUCCESS | B+C |
| F09 | EXECUTION_FAIL | FAILED 且 active path 正確，不假報成功 | B+C |
| F10 | RECOVERY after F03 | 保持 B，不反覆切換 | B+C |
| F11 | LINK_DOWN | 按約定連續 3 筆觸發，B 正常才切換 | B+C |
| F12 | CSE 暫時不可用 | 連線錯誤、有限重試、無假成功 | A+B+C |
| F13 | reset + late old-run notification / in-flight command | 舊命令不能修改新 run；失敗 reset 不回 ready | B+C |
| F14 | ACK_NOTIFY_DROP | 5s 時 UNKNOWN；查詢同 run/command 的 ACK + state 後 SUCCESS，記 late confirmation | B+C |
| F15 | 狀態衝突 / 缺少 ACK | 不誤標 SUCCESS、不下發新 ID | B+C |
| F16 | 普通 Viewer / Test Mode 關閉 | 測試 API 拒絕未授權操作，不改狀態 | B+C |
| S01 | Device/Controller 各自使用允許身分寫入 | CREATE 正常，RSC 正確 | A |
| S02 | Device 或 Viewer CREATE commands | CSE 拒絕，保留證據 | A+C |
| S03 | 一般角色未授權 DELETE | CSE 拒絕 | A |
| S04 | acpi/pvs、認證、TLS、secret handling | W13 各項有配置與實測或明確限制 | A |
| S05 | enc/exc/mni/mbs/mia | 驗證功能；未支援列限制，不能標 PASS | A |
| E01 | 20 個獨立 PERSISTENT run | 至少 19 個在 5s deadline 內 matching ACK+state 成功；失敗/逾時及晚到確認留存 | C |
| E02 | Control latency | 準時成功樣本 P95 ≤3s（初步目標），同時報告失敗數及樣本數 | C |
| E03 | Demo | UI 來自真實 API，能對照 CSE resource、command/ACK 及測試資料 | C+All |

## Evidence
C 保存每次試驗的 run_id、command_id、結果、時間戳、失敗原因及環境版本；A/B 保存自己的單元/安全測試證據。統計以 nearest-rank P95（排序後 ceil(0.95*n)）為建議方法；另報 median、mean、max、n、失敗/逾時次數。成功率以所有有效啟動的 20 次測試為分母，不剔除失敗案例。被環境阻塞或無效量測須單獨記錄，不偷偷重跑替換失敗。20 次為初步驗收，不代表電信級 SLA。

## Merge gates
M1: P00/P01/P02。M2: F01/F03 end-to-end。M3: F01–F16、S01–S05、UI integration（不能全通過則列阻礙與風險）。M4: E01–E03、README、報告與 Demo。實際 deadline 由團隊確認。

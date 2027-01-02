# Acceptance plan — v0.4

本表是驗收規格，不記錄結果。Demo v3 修改了 F04、F09、F10、F20 並新增 F23–F26；實際執行過的項目見 [Demo v3](demo-v3.md)。E01、E02、E04 的正式結果依 v0.4 執行，見 [`results/formal-793c777/`](../../results/formal-793c777/README.md)；較早的 40 次比較實驗依 v0.3 執行，另行保留為歷史結果。

不能將 fixtures 當實測。核心目標來自已確認 Proposal；新增細部規則為團隊建議。

| ID | Scenario | Expected | Owner |
|---|---|---|---|
| P01 | 啟動專案專用 IN-CSE | 記錄版本/URL、可 CREATE & RETRIEVE | A |
| P00 | 一般模式啟動（TEST_MODE=false） | callback ready → 訂閱 → start → run ready；訂閱失敗不得開始控制 | A+B |
| P02 | callback ready、建立 subscription | 驗證通知與新增 CIN 通知確實抵達 | A+B |
| F01 | NORMAL | 無誤報、A 不切換 | B+C |
| F02 | TRANSIENT | 未達連續 3 筆，不發 command | B+C |
| F03 | PERSISTENT | A→B；相同 command_id 的 ACK + State 一致，且只執行一次 | B+C |
| F04 | BOTH_BAD | 第三筆有效 A 異常後 BLOCKED，無命令且告警；B 恢復健康且 A 仍連續異常時可切換；A 恢復或中斷連續條件則解除 BLOCKED（未曾有命令時為 IDLE） | B+C |
| F05 | STALE_BACKUP | B 資料 >3s，禁止切換 | B+C |
| F06 | duplicate/out-of-order telemetry | 不重複計數；gap 不誤判連續 | B+C |
| F07 | duplicate command | 執行一次；重送相同 ACK | B+C |
| F08 | ACK_DROP | 5s 時 UNKNOWN；retrieve state/ACK；若無完整證據，不標 SUCCESS | B+C |
| F09 | EXECUTION_FAIL | 匹配 FAILED ACK 與新發布的未改變 state（首次命令為 A/null） 才可確認 FAILED，不假報成功 | B+C |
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
| F20 | F03 後 B 異常 | A 健康且新鮮：B 連續 3 筆異常後 B→A，新 Command ID、同 run；A 不可用：BLOCKED、無命令。取代 v0.3「只告警」的行為 | B+C |
| F21 | HTTP 邊界 | ready 但空歷史為 `items=[]`；過期觀測可呈現但標示 stale；未就緒或已知依賴失效為 503；事件同時同序以 ID 排定 | B+C |
| F22 | Acquisition parity and isolation | Replay equivalent ordered observations at matched evaluation times through both adapters and verify the same §4/§9 decisions. In Polling, exercise repeated and batched CINs, gaps, expired/malformed data, incomplete/unavailable history, residual telemetry callbacks, and an in-flight poll crossing reset. Verify no duplicate count or stale-generation mutation; command and ACK notifications still work. | B+C; A verifies retained history |
| F23 | 逐路徑操作 | FAULT／RECOVER × A／B／ALL 只改指定路徑；重複要求 `changed=false` 且無紀錄；不重設 run | B+C |
| F24 | 同 run 多次切換 | A→B→A 各有獨立 Command／ACK／State；兩次切換間原路徑恢復不觸發切回 | B+C |
| F25 | 較早命令的重複或晚到證據 | 不確認、不撤銷較晚命令；內容不同者記安全稽核 | B+C |
| F26 | 未解命令期間目前路徑異常 | 保持 UNKNOWN，不建立新命令 | B+C |
| S01 | Device/Controller 各自使用允許身分寫入 | CREATE 正常，RSC 正確 | A |
| S02 | Device 或 Viewer CREATE commands | CSE 拒絕，保留證據 | A+C |
| S03 | Least privilege and course permission profiles | Record the role/resource/operation matrix and positive and negative tests for subscriber `50`, viewer `34`, authorized CIN writes, denied writer DELETE, unauthorized UPDATE, and separate SUB administration and endpoint permissions. | A |
| S04 | Credentials, ACP, identity binding, TLS | Inspect all six `acpi` references and complete `pv`/`pvs`; verify admin policy access and runtime denial. Check independent AE identities, no default credentials, no embedded keys/certificates, secret exclusions, and separate tokens. Capture identity-binding and TLS checks separately from ACP results, plus a plaintext link/risk inventory. See [security](security-config.md) and [platform gates](platform-preflight.md). | A; B supplies application evidence |
| S05 | `enc` / `exc` / `mni` / `mbs` / `mia` | Verify configuration, read-back and actual event filtering, notification limits and container retention limits. For each unsupported feature retain observed evidence, impact and mitigation; mitigation is not a PASS. | A |
| S06 | 不可信回呼與內部控制 | 無法在 CSE 核對的通知不得影響控制；核對失敗不採信 body；缺少或無效內部 token 不改動 run | A+B+C |
| S07 | Audit trace | Trace an allowed write/control decision, a rejected operation (e.g. unauthorized write or invalid callback), and an unsuccessful operation across relevant app and/or CSE records. Verify actor or claimed identity and its basis, timestamp, operation, target, applicable Run/Event/Command IDs, outcome, and absence of credentials. | A leads W13 evidence; B instruments the application |
| E01 | Notification acceptance: 20 independent PERSISTENT trials | At least 19 timely confirmed failovers under §9; preserve every admitted outcome. | C |
| E02 | Notification confirmation latency | Nearest-rank P95 ≤3 s among timely successes with valid `t4−t2`; report timing coverage and failures. | C |
| E03 | Final demonstration | Working integrated live demo and a playable prerecorded fallback with the same end-to-end evidence. | All; C coordinates |
| E04 | Mandatory controlled comparison | Report 20 Polling versus 20 protocol-compatible Notification trials, raw measurements and reproducible analysis. There is no requirement for one condition to win. | C leads; A+B supply instrumentation and environment evidence |

## Evidence
C 在開始前記錄環境版本、各實驗模式所需的訂閱狀態、量測輸出可用性及時鐘條件。每次試驗先確認 TEST_MODE、授權工具、reset 回傳新且 ready 的 Run ID，並確認 Dashboard 呈現同 run 初始 A、IDLE。此時才開始正式 fault injection：runner 在首次送出 PERSISTENT 請求前記錄時點與 Run ID，自此進入分母。此前故障為 setup failure，單列且不計入 20 次；之後的錯誤注入、依賴不可用、逾時、晚到與無效量測都保留，不以重跑取代。有目的地跑滿每種模式的 20 個已納入試驗；不足則報未完成。

C 每次保存 run_id、command_id（無則 null）、分類、時間戳、失敗原因及環境版本。正式觀測窗自納入起 60 秒，保留該窗內的衝突、逾時和晚到確認；無決議亦不得排除。晚到結果不改為準時；觀測窗內若已撤銷成功，不計入 E01。之後收到的新證據可在診斷補記，不重寫試驗紀錄。E01 依 Controller monotonic 決議判定；若無法確認準時，不計成功。E02 僅使用準時成功且有有效 `t4−t2` 的樣本。若有準時成功缺少有效延遲，明列覆蓋不足，P95 只能作部分結果；無有效樣本則不可評估。A/B 保存各自的單元和安全證據。兩項目標為課程驗收，不是 SLA。

## Mandatory comparative experiment

Pair 20 independent Polling runs with 20 independent Notification runs using the same deterministic PERSISTENT script or matched seeds and injection schedule. Reuse the E01/E02 Notification dataset if it followed this protocol. Keep the OM2M build and settings, Device Agent, simulated A/B topology, one-second telemetry generation, thresholds, three-consecutive-sample rule, freshness, decision logic, command/ACK notifications and reconciliation, readiness/reset semantics, and execution environment fixed. Only the telemetry acquisition mechanism changes (one-second retained-history polling vs. notification plus authoritative retrieval). Follow the [acquisition contract](CONTRACT.md#experimental-telemetry-acquisition).

Predeclare the pair order and alternate which condition runs first across pairs (10 of each first); apply the same warm-up and readiness procedure after each mode setup. Use one fresh run per trial and no overlapping trials. Apply the Evidence section's admission, reset, 60-second observation window and failure rules to both modes; validate applicable subscription readiness in each. Record setup failures separately and never replace an admitted failure. Retain a per-run manifest with condition, pair ID, seed/script and execution order, Run ID, build/config revision, environment, time bounds, clock quality and any protocol deviations.

### HTTP request accounting

Count actual HTTP send attempts started in each trial's 60-second window across runner, Device, Controller and CSE. Break down telemetry publication, Polling retrievals (including paging and child GETs), CSE notification deliveries, authoritative CIN retrievals, command/ACK/state operations and reconciliation, fault injection, peer/readiness traffic, and other in-scope traffic such as audit/alarm writes. Count each retry actually sent as a separate attempt, each response as no additional request, and no skipped timer tick as a request. Prefer sender-side evidence per direction; where only receiver records exist, use them as a clearly labeled lower bound, not in addition to sender counts. Count reset, startup, subscription creation and verification separately from trial traffic; exclude Dashboard refresh and Dashboard/readiness probes made by the runner before admission from the core comparison. Hold Dashboard refresh off during the measured window in both conditions. Report instrumentation gaps, unattributed traffic and incomplete counts by condition; do not turn missing observations into zero or use logical helper calls as estimated HTTP counts.

### Statistical reporting

- Report both conditions separately: admitted trials and mutually exclusive end-of-window outcomes (timely success, late success, confirmed failure, unresolved after command timeout, and other unresolved/no command). Also report timeout incidence as an overlapping flag, including late successes and failures confirmed after timeout; explain revoked outcomes. Timely success rate uses all admitted trials as its denominator.
- Use [§7 timestamps](CONTRACT.md#7-timing-and-measurements-b-instruments-c-evaluates). For a trial-weighted acquisition comparison, use the first telemetry sample affected by the scripted fault (identified from Device evidence), whether or not it reached the Controller; retain per-event data for diagnosis. Use the detection, confirmation, and fault-to-confirmation endpoints as specified. Report timely-success confirmation latency separately (the E02 population); distinguish late confirmation and revoked outcomes rather than treating them as timely successes.
- For each latency metric and per-trial request count, report valid `n` and coverage, mean, median, nearest-rank P95 (sorted rank `ceil(0.95*n)`), sample standard deviation (`n−1`, unavailable for `n<2`), minimum and maximum. For paired differences use only pairs with valid values for that metric and report the complete-pair count. Explain small-sample tail uncertainty (with 20 valid values, P95 is the second-largest value); do not generalize beyond the measured setting.
- Preserve invalid, incomplete and anomalous observations with reasons in raw records. Analyze variability, paired differences, outliers and failure causes; do not silently discard outliers or substitute hypothetical values. Keep sanitized raw records and measured results in `results/`; version the runner/analysis and record the exact commands, revision, configuration and seeds needed to regenerate tables and plots.

## Final delivery and demo

- **Reproducible implementation:** all contributors publish complete project source to GitHub with identifiable individual Git history. Include functional and security verification, explicit platform limitations, the comparative results and raw measurements, and commands to reproduce the deployment, tests and analysis.
- **Formal root README:** keep the entry point concise and link to formal `docs/` pages as needed. Cover objectives and overview; architecture and oneM2M Resource Tree; applicable specifications, versions/clauses and protocol bindings; repository structure; prerequisites and installation; configuration and usage; security; tests, evaluation and actual results; troubleshooting and known limitations; contributor responsibilities and references. Verify instructions from a clean checkout without committing secrets.
- **Demo:** prepare a working live demonstration for a presentation of **no more than 10 minutes** pending course clarification. Rehearse an actual integrated run showing injected fault, CSE resources and command/ACK/State agreement, and the real API-backed Dashboard. Record and playback-check a video of that integrated flow as a fallback; fixtures, a mock-only UI and fabricated success are not demo evidence.
- **Submission:** C coordinates the checklist; all contributors confirm source/history, TA repository access, and GitHub URL submission through Moodle. Submit final slides if a new presentation is produced. Keep a written report planned, with contributions from all three, pending authoritative clarification of its submission requirement. The presentation is complete. Whether a written report is required remains unresolved; no deadline is asserted.

## Merge gates
M1: P00/P01/P02 與 [平台 preflight](platform-preflight.md) 的資源／通知／歷史查詢門檻（實際串接前完成，可先用 mock 開發）。M2: F01/F03 end-to-end。M3: F01–F26、S01–S07、UI integration（未通過列阻礙與風險）。M4: E01–E04 and the final delivery checklist.

# 安全檢核（A）

| 驗收項目 | 執行方式 |
|---|---|
| S01、S02、S03 | `python tests/security/verify_w13.py`：各角色對六個 CNT 的寫入、讀取、UPDATE、DELETE，以及建立訂閱 |
| S04 | 同上：`acpi`、`pv`、`pvs`、執行角色讀寫 ACP、身分綁定、Viewer 能否得知其他角色的身分、傳輸方式；另執行 `python scripts/nf.py exposure` 及 `python -m unittest discover -s tests/security` |
| S05 | `python scripts/nf.py preflight`，再執行 `verify_w13.py` 讀回各容器設定 |
| S06 | 內部 token 與回呼核對由 B 的服務實作，整合後與 B、C 共同測試 |
| S07 | `verify_w13.py` 的紀錄包含角色、時間、操作、目標、結果與 request ID；應用層稽核由 B 提供 |

`verify_w13.py` 會確認建立訂閱的權限，因此兩個服務的回呼需可連線。

執行前需完成 [`om2m/README.md`](../../om2m/README.md) 的初始化，且沒有進行中的 run。檢核會在各 CNT 留下少量 `run_id` 為 `security-check-…` 的資料；正式實驗前可用 `nf.py cleanup --yes` 清除後重新初始化。

結果寫入未版控的 `runtime/platform/security.json`，不含身分字串或憑證。`GAP` 與 `UNSUPPORTED` 表示平台未提供該保護，不算通過；緩解方式見 [`om2m/README.md`](../../om2m/README.md#已知限制)。只有明確的 403 或 405 才算拒絕，連線錯誤一律為 `FAIL`。

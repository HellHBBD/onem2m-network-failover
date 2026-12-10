# 系統架構

本頁說明預定設計。目前尚無可執行的系統；實作介面與驗收規格見[開發文件](development/README.md)。

```text
Python Device Agent ── telemetry / state / ACK ──► Eclipse OM2M IN-CSE
Python Device Agent ◄──── command notification ─── Eclipse OM2M IN-CSE
Node-RED Controller ◄── telemetry / ACK notification ── Eclipse OM2M IN-CSE
Node-RED Controller ───── command / state lookup ──────► Eclipse OM2M IN-CSE
Web Dashboard ◄────────────── read-only API ─────────── Node-RED Controller
```

控制決策在 Controller，實際模擬路徑在 Device Agent。CSE 負責儲存資源、通知及存取控制。CSE 接受命令資源或成功傳送通知，不代表設備已切換；Controller 以同一次命令的 ACK 與設備狀態核對結果，Dashboard 呈現其觀測結果。

應用只模擬路徑 A、B。A 恢復後不自動切回，切換後若 B 異常則告警。受控測試可初始化實驗或注入故障；故障注入後的切換仍須經過 CSE 與正常的命令流程。預定優先沿用既有課程實驗環境；實際 CSE 版本與部署設定仍待驗證。

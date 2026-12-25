# oneM2M-Based Network Monitoring and Automated Failover System

本專題規劃透過 oneM2M 監控兩條模擬網路路徑。當主路徑 A 持續異常且備援路徑 B 可用時，由 Controller 下發切換命令，並以設備 ACK 與回報狀態確認結果。路徑以軟體模擬；設計要求命令與回報透過實際的 CSE 傳送，不修改真實網路路由。

## 架構

- **Eclipse OM2M IN-CSE**：提供 oneM2M 資源、訂閱通知與存取控制；AE 以 Mca HTTP REST／JSON 溝通。
- **Python Device Agent**：產生遙測資料，執行合法命令並回報設備狀態。
- **Node-RED Controller**：接收通知、判斷異常、下發命令並核對執行結果。
- **HTML/CSS/JavaScript Dashboard**：以唯讀方式呈現 Controller API 的觀測資料與控制結果。

詳見[系統架構](docs/architecture.md)。

## 專案狀態與驗證

Device Agent、Controller、Dashboard 與 OM2M 平台工具皆已實作，並已在官方 OM2M 1.4.1 上完成故障切換的整合測試；完整的功能、安全與效能驗收仍待進行。[離線驗證](docs/development/README.md#離線驗證)檢查契約及合成範例；[平台預檢](docs/development/platform-preflight.md)記錄 OM2M 整合門檻。

所有成員使用同一份 Eclipse 官方發行的 OM2M 1.4.1。下載、checksum 核對與啟動步驟見 [om2m/README.md](om2m/README.md#取得-om2m)。

開發規格、分工與驗收方式請見[開發文件索引](docs/development/README.md)。[正式交付清單](docs/development/ACCEPTANCE.md#final-delivery-and-demo)列出實作、實驗及展示證據。

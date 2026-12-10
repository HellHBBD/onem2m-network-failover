# OM2M 平台 preflight

## 課程參考與本次觀測

- Lab 4 指引使用 OM2M 1.4.1（`da120910`），記載 callback 需先就緒、`m2m:sgn` 的 namespaced 欄位及 `rss` 與標準 `net` 的區別；這些是課程參考，不能直接套用到其他 build。
- 本機 Lab 8 的 IN-CSE 候選包含 Eclipse OM2M core 與 HTTP binding OSGi bundles `1.1.0.20261031-0626`。這是 bundle 版本，不等於已驗證的 OM2M release。core SHA-256：`f185fab9f5c5aafac3b54031cb62f8521a1f8cf4f1b977e0c9997ba02ef66116`。
- 使用現有 Java 8、獨立 loopback/PID namespace、複製的 bundles 與空白試驗資料目錄。HTTP listener 有回應，但 `/~/in-cse/in-name`、`/in-cse/in-name`、`/in-name` 與 `/onem2m/~/in-cse/in-name` 回 HTTP 404，沒有 oneM2M RSC；在限時內未取得 CSEBase。這只證明該隔離啟動未達 CSE 就緒，不能判定哪種 URI 或功能不受支援。
- 未建立或修改既有 Lab 資源。AE、CIN、通知、權限及認證均未進入實測；以下是驗證門檻，不是已驗證線路規格。

## 整合與驗收門檻

| 負責 | 驗證與保留的最小證據 |
|---|---|
| A | 在可用的課程 IN-CSE 訂定 build／實際 CSEBase，使用專案專用資源。記錄 AE 註冊、指定的 `aei` 與 `rn` 的區別、CREATE/GET（HTTP、RSC、RI）、JSON 字串 `con`、`/la` 或已驗證等價位址，及空容器／無 parent／拒絕存取的分別。 |
| A | 使用數筆保留 CIN（含相同建立時間）證明可完整列舉並依 helper 契約排序，不以 `/la` 代用。驗證 `mni/mbs/mia` 的接受、讀回與實際效果，及 `enc/exc`、過期設定、通知失敗處置。未支援逐項列出。 |
| A + B | 對三個預期 SUB 記錄 vrq、驗證回應、實際新增 CIN 事件、rep/資源參照與確認回應；區分 HTTP 成功、oneM2M RSC 與應用層 ACK。驗證 callback 提示回查、資源歸屬、拒絕不可信資料及舊 run。 |
| A + B | 用各角色測試有效及拒絕操作（含非授權 CREATE/UPDATE/DELETE、必要 RETRIEVE/Discovery、SUB 權限）。另驗證平台能否拒絕未驗證或與 originator 不符的角色，以及 TLS／實際 listener 邊界。若不能驗證身分綁定，只記錄 ACP 行為與隔離部署限制，不標認證通過。 |

只保留去識別化結果，勿保存實際憑證或原始敏感 log。若通知、受控 CSE 存取或保留歷史無法滿足契約，A/B 先處理平台相容性，再進行實際串接；不影響以 mock 平行開發。

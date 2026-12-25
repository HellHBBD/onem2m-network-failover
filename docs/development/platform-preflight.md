# OM2M 平台 preflight

## 使用版本

所有成員的實驗與展示都使用 Eclipse 官方發行的 OM2M 1.4.1；下載、checksum 核對與啟動步驟見 [om2m/README.md](../../om2m/README.md#取得-om2m)。

- IN-CSE build `1.1.0.20210212-1040`，原始碼 tag `1.4.1`；core bundle SHA-256：`d830dab91137fc1f7e49bb48742c1e23de24552f849af1788c3fea681148edea`。
- zip 的 SHA-256：`6a598b120f7a4b62ac11997fd26331f29229eb853050fdf4912bf42d53e67bdf`。Eclipse 未公布 checksum，此值由本團隊計算。
- 先前候選的 Lab build（`1.1.0.20261031-0626` 與 `1.1.0.20261117-0634`）不再使用。前者含有 Lab 5 講義對 `Notifier.java` 的兩處修改：通知改以 `adminRequestingEntity` 為來源身分，以及略過失敗過多時的訂閱刪除。後者的實測行為相同。官方發行檔兩者皆無。

## 已觀測行為

- CSEBase 位於 `/~/in-cse/in-name`。資源、通知、保留歷史與 ACP 的實測結果，以及 `mbs`、`mia`、`enc`、`exc` 等不支援項目，見 [VERIFICATION.md](../../om2m/VERIFICATION.md)。
- 送往 HTTP 位址的通知以 `/in-cse` 為來源身分，不含管理員身分。經 `prepare-cse` 收緊後的實測權限見 [已知限制](../../om2m/README.md#已知限制)。
- 出廠設定於第 5 次連續通知失敗時刪除訂閱。`prepare-cse` 將複本的上限由 3 提高為 1000000；上限仍然存在。
- Lab 4 指引（OM2M 1.4.1，`da120910`）記載 callback 需先就緒、`m2m:sgn` 的 namespaced 欄位及 `rss` 與標準 `net` 的區別；這些是課程參考，仍以上述實測為準。

## 整合與驗收門檻

| 負責 | 驗證與保留的最小證據 |
|---|---|
| A | 在上述官方 IN-CSE 確認 build／實際 CSEBase，使用專案專用資源。記錄 AE 註冊、指定的 `aei` 與 `rn` 的區別、CREATE/GET（HTTP、RSC、RI）、JSON 字串 `con`、`/la` 或已驗證等價位址，及空容器／無 parent／拒絕存取的分別。 |
| A | 使用數筆保留 CIN（含相同建立時間）證明可完整列舉並依 helper 契約排序，不以 `/la` 代用。驗證 `mni/mbs/mia` 的接受、讀回與實際效果，及 `enc/exc`、過期設定、通知失敗處置。未支援逐項列出。 |
| A + B | 對三個預期 SUB 記錄 vrq、驗證回應、實際新增 CIN 事件、rep/資源參照與確認回應；區分 HTTP 成功、oneM2M RSC 與應用層 ACK。驗證 callback 提示回查、資源歸屬、拒絕不可信資料及舊 run。 |
| A + B | 用各角色測試有效及拒絕操作（含非授權 CREATE/UPDATE/DELETE、必要 RETRIEVE/Discovery、SUB 權限）。另驗證平台能否拒絕未驗證或與 originator 不符的角色，以及 TLS／實際 listener 邊界。若不能驗證身分綁定，只記錄 ACP 行為與隔離部署限制，不標認證通過。 |

只保留去識別化結果，勿保存實際憑證或原始敏感 log。若通知、受控 CSE 存取或保留歷史無法滿足契約，A/B 先處理平台相容性，再進行實際串接；不影響以 mock 平行開發。

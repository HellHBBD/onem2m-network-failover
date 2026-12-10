# 安全與本機設定

## Configuration

以 [`config/settings.example.json`](../../config/settings.example.json) 為非機密預設，`ONEM2M_SETTINGS_FILE`（選填，本機 `config/settings.local.json`）覆蓋同名設定；下表的環境變數單獨讀取，不接受 JSON 內的身分或秘密。未知設定鍵、無效設定或必要值缺失時不要啟用服務。控制數值是版本契約，驗收不得更改；`mni` 可在 1–1000 內調整，但須足以保留當前試驗的證據。

| 環境變數 | 作用與持有者 |
|---|---|
| `ONEM2M_SETTINGS_FILE` | 非機密本機設定檔；未指定使用範例預設，將 CSEBase placeholder 替換為已驗證 URL 後才可連線。 |
| `OM2M_ADMIN_ORIGINATOR`, `OM2M_ADMIN_AUTH_HEADERS` | 僅 A 的初始化／維護程序。 |
| `OM2M_DEVICE_ORIGINATOR`, `OM2M_DEVICE_AUTH_HEADERS` | 僅 Device 執行程序。 |
| `OM2M_CONTROLLER_ORIGINATOR`, `OM2M_CONTROLLER_AUTH_HEADERS` | 僅 Controller 執行程序。 |
| `OM2M_VIEWER_ORIGINATOR`, `OM2M_VIEWER_AUTH_HEADERS` | 僅 A 的 CSE 授權測試，不提供給瀏覽器。 |
| `TEST_MODE` | `true` 或 `false`；預設 `false`。Device/Controller 設定一致。 |
| `INTERNAL_TOKEN` | B 的兩程序與 A 的啟停工具使用；無預設，必須非空。對應 `X-Internal-Token`。 |
| `TEST_TOKEN` | TEST_MODE=true 時 Node-RED 與 C 的本機 CLI 使用；非空且與 INTERNAL_TOKEN 不同。對應 `X-Test-Token`。 |

各角色 `*_AUTH_HEADERS` 若使用，為字串到字串的 JSON 物件；只在已驗證 CSE 接受該機制時配置，不得蓋寫協定標頭。若平台要求憑證或 CA，由 A 在本機執行環境配置，不能略過伺服器驗證。秘密透過程序環境或未版控的 Node-RED credential store 注入，禁止寫入 flow、靜態網站、測量檔或稽核訊息。

預設 Controller（1880）與 Device（8001）綁定 `bind_host=127.0.0.1`；`controller_url` 與 `device_url` 是可從同一環境存取的 origin（不得含 URL 憑證、查詢或 fragment）。僅在專案專用的隔離環境可改用其他受控介面；確認回呼從 CSE 可達。未驗證身分綁定或 TLS 時只限專用 loopback／隔離環境，不得將 CSE、回呼、Node-RED editor、測試或內部介面暴露給共用網段。Dashboard 唯讀 HTTP 只在此邊界內不驗 token；不開放跨來源存取。TLS 或私有網路本身都不是角色身分驗證的證據。

## Roles and ACP

管理員建立 AE、CNT、ACP 與 SUB；`pvs` 僅授權管理角色管理 policy。依 [資源表](CONTRACT.md#2-resource-contract) 配置 `pv` 的 `acor`／`acop`，以平台已驗證的 ACP 參照設定 `acpi`，並核對子資源的實際權限。給需歷史查詢的讀者最少 RETRIEVE／Discovery；寫入者只有指定容器的 CIN CREATE，不能修改或刪除業務資源；不給 Viewer 管理或控制權。訂閱及通知所需操作由 A 在 preflight 證實，不為求通過而授予通配角色。分別測試允許及拒絕，不能將提供 `X-M2M-Origin` 或單獨的 ACP 拒絕視為已證明身分綁定。

## Callback trust

通知只作為提示：不依通知 body 中的 `con` 改決策、狀態或 ACK。驗證請求只回應握手，不建立 run 資料。事件提示僅在已配置的 callback 路由處理；以預期 subscription 與 container 識別，從可信設定的 CSEBase 使用執行角色，重新取得該容器的 CIN。只接受依平台已驗證方式定位、可確認資源類型與容器成員關係的 CIN；不跟隨通知提供的 URL、重導或任意資源路徑。若通知只提供非結構化 CIN ID，以預期容器的有界歷史查詢定位該 ID。讀取失敗、參照無法確認、錯容器、格式無效或舊 run 不採信為控制資料；當前 run 可辨識的無效觀測依 §4 中斷連續性。合併重複提示、限制並行查詢；對同一容器依提示接收順序處理，仍依 §4 和 §9 處理資料錯序，不以 `/la` 取代指定事件。

即使能回查，若 CSE 未驗證身分，仍不能證明寫入者、回呼來源或拒絕服務防護。實作可先使用已驗證的 mock boundary；A/B 須完成 [平台驗證](platform-preflight.md) 與 [安全驗收](ACCEPTANCE.md) 才能聲稱實驗環境具備對應保護。

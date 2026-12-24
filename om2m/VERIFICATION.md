# 平台實測紀錄

## 環境

- 日期：2026-12-22；Linux、OpenJDK 8、Python 3.13，全部服務在同一主機的 loopback。
- OM2M：官方 `1.4.1` tag 的核心、HTTP binding、JAXB 與 H2 persistence 模組，由原始碼編譯。
- 與官方發行版的差異：OSGi HTTP 服務使用 Apache Felix HTTP 3.4.8，而非 Equinox Jetty；未包含 CoAP、MQTT、網頁介面與 SDT 模組。
- B 的 Device 與 Controller 尚未完成，生命週期與回呼以測試端點代替。

因此下列第一組結果證明 OM2M 1.4.1 核心的行為；Lab 版本的結果另列於後。

## 結果（自行編譯的 1.4.1）

| 項目 | 結果 | 說明 |
|---|---|---|
| P01 啟動、CREATE、RETRIEVE | 通過 | CSEBase `/~/in-cse/in-name`；HTTP 201/RSC 2001、HTTP 200/RSC 2000 |
| P02 訂閱驗證與新增 CIN 通知 | 平台端通過 | 三個訂閱各收到一次驗證請求；新增 CIN 後收到事件。待 B 的實際回呼 |
| P00 啟動順序 | 平台端通過 | 訂閱驗證後才呼叫 start。待 B 的實際服務 |
| 保留歷史 | 通過 | `mni=1000` 時完整列舉 1000 筆，耗時 0.22 秒，淘汰最舊的資料 |
| 空容器、缺少容器、拒絕存取 | 通過 | 可分別辨識 |
| S01、S02 | 通過 | 授權寫入成功；Device 與 Viewer 建立命令皆為 HTTP 403 |
| S03 | 通過，有一項缺口 | 所有角色的 UPDATE、DELETE 均被拒絕；讀取者可建立訂閱（缺口） |
| S04 | 部分通過 | 六個 ACP 的 `pv`、`pvs` 正確，執行角色無法讀寫 ACP，預設管理員帳號無效；沒有身分綁定，傳輸為明文 HTTP |
| S05 `mni` | 通過 | 讀回與淘汰皆正確 |
| S05 `mbs`、`mia`、`enc`、`exc` | 平台不支援 | `mbs`、`mia` 可讀回但不生效；`enc`、`exc` 沒有效果 |
| `exposure` | 未判定 | 測試主機沒有非 loopback 位址 |
| S06、S07 應用端 | 未執行 | 待 B 的服務 |

安全檢核共 134 項通過、5 項缺口、4 項平台不支援，沒有失敗。影響與緩解見 [README](README.md#已知限制)。

## 結果（Lab 的 OM2M）

- 日期：2026-12-24；WSL2 Ubuntu 20.04、OpenJDK 1.8.0_452、Python 3.8.10。
- 使用課程 Lab 的 `in-cse` build，以 `prepare-cse` 複製後執行；原資料夾未變更。
- 核心 bundle 為 `org.eclipse.om2m.core_1.1.0.20261117-0634`。這是 bundle 版本，與上一組的 `1.4.1` 不是同一個 build，因此兩組結果分開記錄。
- B 的兩個回呼以固定回應 HTTP 200 的測試端點代替。

| 項目 | 結果 |
|---|---|
| 單元測試 | 25 項通過（含 repository 安全測試 2 項） |
| 預檢 | 沒有失敗；`mbs`、`mia`、`enc`、`exc` 同樣不支援 |
| 初始化 | 六個 ACP、兩個 AE、六個 CNT 建立成功，`acp_admin` 收緊成功 |
| 保留歷史 | `mni=1000` 完整列舉 1000 筆，耗時 0.25 秒，淘汰最舊的資料 |
| 安全檢核 | 134 項通過、5 項缺口、4 項平台不支援，沒有失敗；與上表相同 |
| 通知失敗處置 | 與上表不同：12 次通知失敗後訂閱仍存在（自行編譯版本為 5 次後刪除） |
| `exposure` | 通過：從 WSL 的 172.31.196.149 無法連入 8080、1880、8001。1880 與 8001 當時是測試端點，接上 B 的服務後需重跑 |
| 與 B、C 的實際服務整合 | 未在此環境執行 |

## 重現

```bash
python scripts/nf.py env
python scripts/nf.py prepare-cse --from <in-cse 資料夾>
python scripts/nf.py start --cse-home runtime/om2m    # B 的服務需已啟動，或加上 --device-cmd 與 --controller-cmd
python scripts/nf.py preflight
python tests/security/verify_w13.py
```

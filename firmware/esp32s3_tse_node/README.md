# ESP32-S3 雙核心 PSRAM WebSocket 即時音訊串流韌體 (`esp32s3_tse_node`)

本韌體為「『聲』臨其『靜』」之正式端雲協同音訊節點，執行於 **ESP32-S3-CAM (`N16R8`)**，透過 2.4GHz 區域網路 Wi-Fi 與筆電 FastAPI 後端 (`WS /ws/v1/esp32`) 建立全雙工 Binary WebSocket，以固定 **`20ms = 320 samples = 640 Bytes`** (`16kHz / 16-bit LE / Mono`) 即時雙向串流音訊。

---

## 1. 檔案架構

| 檔案 | 職責說明 |
| :--- | :--- |
| `config.h` | 鎖定硬體腳位（`GPIO 14/15/16`、`17/18/21`、`2`、`48`）與統一音訊契約常數（嚴禁更動） |
| `network_config.h` | Wi-Fi SSID/密碼、FastAPI 筆電 IPv4/埠號、Jitter Buffer (`40~60ms`) 與 RGB 調校參數 |
| `psram_ring_buffer.h` | 8MB OPI PSRAM 跨核安全環形緩衝區（內建開機位元圖樣讀寫自檢與 Jitter Buffer 預熱／裁切） |
| `audio_hal.h` | 傳統 `#include <driver/i2s.h>` 驅動初始化、0.5 秒 500Hz 開機提示音與消直流預熱 |
| `esp32s3_tse_node.ino` | 雙核心 FreeRTOS 任務、低延遲 Wi-Fi (`WIFI_PS_NONE`)、`WebSocketsClient` 零配置傳送、`ArduinoJson v7` 狀態同步與序列埠 CLI |

---

## 2. 雙核心與記憶體分工

- **8MB OPI PSRAM**：配置應用層 `TX Ring Buffer` (`16 × 640B = 10,240B`) 與 `RX Ring Buffer` (`16 × 640B = 10,240B`)，開機執行讀寫自檢；I2S DMA Buffer (`4 × 160 frames`) 嚴格維持於內部 SRAM。
- **Core 0**：
  - `micCaptureTask` (`Prio 10`)：獨佔 `I2S0` (`INMP441`) 每 `20ms` 採集 32-bit 資料，執行右移 `MIC_GAIN_SHIFT = 15`、一階消直流與 `int16_t` 飽和夾限，推入 PSRAM TX 緩衝並透過 `Task Notification` 次毫秒喚醒網路任務。
  - `wsClientTask` (`Prio 5`)：強制停用 Wi-Fi 省電 (`WIFI_PS_NONE`)，獨佔操作 `WebSocketsClient`，以就地遮罩（zero-malloc）發送 640 Bytes 原生 PCM，接收回傳音訊（支援多包與分片重組）寫入 PSRAM RX 緩衝，並以 `ArduinoJson v7` 每 1 秒傳送 JSON 心跳同步後端 `bypass` / `ai_denoise` 與聲紋註冊狀態。
- **Core 1**：
  - `dacPlaybackTask` (`Prio 10`)：維護 **`2～3` 個封包 (`40ms～60ms`) Jitter Buffer**，於欠載／恢復／裁切邊界施加 4ms 柔和淡入淡出消除爆音，展開為 L/R 雙聲道寫入 `I2S1` (`PCM5102A`)。
  - `loop()` (`Prio 1`)：50Hz 更新 `GPIO 48` WS2812 RGB 與 `GPIO 2` 指示燈、1Hz 輸出 RTT 與緩衝健康遙測、處理序列埠互動式設定指令。

---

## 3. Arduino IDE 2.x 強制環境與函式庫設定

> **重要**：嚴禁升級至 `esp32` 3.x 核心，程式碼內建編譯期 `#error` 與 `static_assert` 保護 `GPIO 33~37`（OPI PSRAM 內部專用腳位）。

### 開發板管理員與 Tools 設定
| 設定項目 | 指定選項 |
| :--- | :--- |
| **esp32 核心版本** | `esp32` by Espressif Systems **`2.0.14`** 或 **`2.0.17`** |
| **Board** | `ESP32S3 Dev Module` |
| **Flash Size** | `16MB (128Mb)` |
| **PSRAM** | **`OPI PSRAM`**（必選） |
| **燒錄孔位** | ESP32-S3-CAM 板載 `UART (COM)` Type-C 孔 |

### 指定第三方程式庫（程式庫管理員安裝）
1. **`WebSockets`** by Markus Sattler — 版本 **`2.7.2`**
2. **`ArduinoJson`** by Benoit Blanchon — 版本 **`7.4.3`**

---

## 4. 快速上手與聯調步驟

### 步驟 1：啟動筆電後端伺服器
雙擊執行 `backend\start_backend.bat`，記下畫面顯示的筆電區域網 `IPv4` 位址（例如 `192.168.1.105`），並確認 Windows 防火牆允許 TCP `8000` 埠的區域網路連線。

### 步驟 2：填寫連線資訊並燒錄
在 Arduino IDE 開啟 `esp32s3_tse_node.ino`，切換至 **`network_config.h`** 分頁修改以下欄位後上傳：
```cpp
#define DEFAULT_WIFI_SSID       "你的_2.4GHz_WiFi名稱"
#define DEFAULT_WIFI_PASSWORD   "你的WiFi密碼"
#define DEFAULT_SERVER_HOST     "192.168.1.105"  // 填入筆電 IPv4
#define DEFAULT_SERVER_PORT     8000
```

> **Wi-Fi 頻段提醒**：ESP32-S3 晶片硬體僅支援 **2.4GHz Wi-Fi (`802.11 b/g/n`)**；筆電與手機可連同一台路由器或手機熱點之 5GHz／2.4GHz 同一子網段互通，但 `DEFAULT_WIFI_SSID` 請務必填寫 **2.4GHz** 名稱（使用 iPhone 熱點時請開啟「最大相容性」）。

### 步驟 3：現場熱切換設定（免重新燒錄！）
若於教室／簡報現場更換熱點或筆電 IP 變動，無需重編譯韌體，直接打開序列埠監控視窗（**`115200 baud`**，結尾選 `Newline` 或 `Both NL & CR`）輸入指令即自動存入 NVS 並重連：

| 序列埠指令 | 功能說明 |
| :--- | :--- |
| `help` | 顯示所有可用指令 |
| `status` | 印出 Wi-Fi、IP、RSSI、伺服器端點、後端模式、RTT、PSRAM 與 Jitter 狀態 |
| `wifi <ssid> [password]` | 變更 Wi-Fi 並存至 NVS 立即重連（SSID 含空白時改用 `ssid` 與 `pass` 分別設定） |
| `ssid <wifi_ssid>` | 單獨設定含空白之 Wi-Fi 名稱 |
| `pass <wifi_password>` | 單獨設定含空白之 Wi-Fi 密碼 |
| `server <host_ip> [port]` | 即時切換 FastAPI 筆電 IP（支援 `server 192.168.1.105 8000` 或 `server 192.168.1.105:8000`） |
| `jitter <prefill> <max>` | 執行期微調 Jitter Buffer（預設 `jitter 2 3` 代表 `40~60ms`） |
| `loopback on` / `loopback off` | 切換離線本地硬體直通除錯模式（免 Wi-Fi 驗收麥克風與耳機） |
| `resetcfg` | 清除 NVS 覆寫，還原為 `network_config.h` 編譯預設值 |
| `reboot` | 重新啟動 ESP32-S3 |

> 若之後在 Arduino IDE 修改 `network_config.h` 並重新燒錄，韌體會自動比對預設值雜湊並套用新設定，不會被舊 NVS 卡住。

---

## 5. GPIO 48 RGB 與 GPIO 2 指示燈狀態對照表

| 燈號顏色 (`GPIO 48`) | `GPIO 2` LED | 系統狀態 |
| :--- | :--- | :--- |
| **紅燈恆亮** | 快閃 | OPI PSRAM 自檢失敗或 I2S0 / I2S1 初始化失敗 |
| **暖黃燈** | 恆亮 | 開機初始化 PSRAM 與 I2S 驅動 |
| **青色燈** | 恆亮 | 播放開機 0.5 秒 500Hz 提示音（或處於 `loopback on` 本地除錯待機） |
| **橘燈慢閃** | 熄滅 | Wi-Fi 連線中、斷線重連或尚未設定 SSID |
| **紫燈閃爍** | 熄滅 | Wi-Fi 已連線，正在等待／重連 FastAPI (`WS /ws/v1/esp32`) |
| **綠燈**（說話時增亮） | 說話時亮起 | 已連上 FastAPI，目前為 **`bypass`（原音直通）** 模式 |
| **藍燈**（說話時增亮） | 說話時亮起 | 已連上 FastAPI，目前為 **`ai_denoise`（AI 聲紋降噪）** 模式 |

---

## 6. 驗收指標與常見排錯

正常串流時序列埠每秒輸出如下遙測：
```text
[STREAM] BYPASS(VP-) | RSSI:-46dBm | RTT:  6.2/ 11.8ms | Mic: 1580 Dac: 1576 | TX: 0 RX: 2 (U/O/T:0/0/0) | 50/50 fps
[STREAM] AI_TSE(VP+) | RSSI:-47dBm | RTT: 14.5/ 22.1ms | Mic: 1620 Dac: 1180 | TX: 0 RX: 2 (U/O/T:0/0/0) | 50/50 fps
```
- **封包速率**：`50/50 fps` 代表嚴格對齊每秒 50 個 20ms (`640B`) 封包雙向收發。
- **Phase 1 Bypass 驗收**：`BYPASS` 模式下 `RTT` 通常落於 `4~12ms`，加上 Jitter Buffer `40ms` 可穩定達成區域網 `< 50ms` 目標，且 `Mic` 與 `Dac` RMS 幾乎一致。
- **Phase 3 AI TSE 驗收**：於 Flutter App 完成聲紋註冊並開啟 AI 降噪後，ESP32-S3 燈號於 1 秒內由 **綠燈轉藍燈**，`AI_TSE(VP+)` 背景噪音段 `Dac` RMS 顯著低於 `Mic` RMS，端到端延遲維持 `< 100ms`。

| 常見異常 | 根因與排除方式 |
| :--- | :--- |
| **一直停在橘燈閃爍連不上 Wi-Fi** | 確認連線對象為 **2.4GHz** Wi-Fi（ESP32-S3 不支援 5GHz），並用 `status` 檢查 SSID 是否拼錯。 |
| **停在紫燈閃爍連不上 FastAPI** | 1) 確認筆電已執行 `start_backend.bat`；2) 筆電與 ESP32-S3 須在同一子網段；3) 確認 Windows 防火牆已允許 `python.exe` / TCP `8000` 埠（私人網路）。 |
| **播放偶發斷音 (`U` 欠載數字持續增加)** | Wi-Fi 訊號干擾較大（`RSSI < -75dBm`）；可拉近路由器或於序列埠執行 `jitter 3 5` 放寬緩衝至 `60~100ms`。 |
| **接 `AT-510W` 擴音器出現高頻嘯叫** | 麥克風與喇叭過近造成聲學回授；請使用長 `3.5mm` AUX 線拉開距離或改戴有線耳機。 |
| **電池供電時聽見微弱 Wi-Fi 嗒嗒底噪** | 檢查 `3V3 / GND` 旁是否已緊貼焊點並聯 `0.1μF (104)` 陶瓷電容＋`10μF~100μF` 電解電容，且 `MT3608` 電感與 `INMP441` 上下遠離隔離。 |
| **綠燈變紅燈（紅綠顛倒）** | 個別副廠板載 WS2812 燈珠顏色順序不同；將 `network_config.h` 之 `#define RGB_SWAP_RG 0` 改為 `1` 即可。 |

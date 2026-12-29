# 『聲』臨其『靜』—— NotebookLM 專題完整整合資料包

> 本文件專為匯入 Google NotebookLM（Gemini Notebook）製作簡報與技術問答整理而成。內容完整收錄專案 7 份核心 Markdown 文件原文（Part 1～7），並附上從實際原始碼彙整之關鍵工程參數與實作亮點（Part 8）。
> 已刻意排除 `.venv`、`.python`、`models`、`build`、`.apk` 等大量二進位／環境檔案，且不包含任何 Wi-Fi 密碼或私人憑證。

---

## 目錄

- **Part 1**：`README.md` — 專案總覽、統一契約與開發藍圖
- **Part 2**：`GEMINI.md` — 強制開發規範、硬體腳位鎖定與算力限制
- **Part 3**：`firmware/WIRING_GUIDE.md` — 詳細硬體接線圖與洞洞板組裝手冊
- **Part 4**：`firmware/esp32s3_tse_node/README.md` — 雙核心 PSRAM WebSocket 串流韌體
- **Part 5**：`firmware/esp32s3_i2s_selftest/README.md` — 單機 I2S 硬體驗收程式
- **Part 6**：`backend/README.md` — FastAPI + ONNX Runtime GPU FP16 後端伺服器
- **Part 7**：`mobile_app/README.md` — Flutter 聲紋註冊與 60fps 雙軌波形儀表板
- **Part 8**：核心程式碼實作亮點與精確工程參數附錄

---

## Part 1：README.md — 專案總覽、統一契約與開發藍圖

> 來源檔案：`README.md`

# 『聲』臨其『靜』—— 基於 AI 聲紋辨識與 ESP32-S3 的即時通話降噪系統

一套採用端雲協同（End-Cloud Co-design）架構的可攜式即時目標說話者抽取（Target Speaker Extraction, TSE）系統。透過手機 App 錄製 5～10 秒個人聲紋，於區域網路 5GHz Wi-Fi 下串流 ESP32-S3 雙向 I2S 音訊至本地筆電 GPU 進行 `< 10ms` 半精度推論，過濾背景噪音與旁人語音，端到端延遲控制在 `< 100ms`。

## 專案目錄結構

- `GEMINI.md`：Antigravity 工作區強制開發規範（鎖定腳位、舊版 `driver/i2s.h`、音訊契約與 2GB VRAM 算力限制）
- `firmware/WIRING_GUIDE.md`：ESP32-S3-CAM + INMP441 + PCM5102A + TP4056 + MT3608 詳細硬體接線圖與洞洞板組裝手冊
- `firmware/esp32s3_i2s_selftest/`：單機 I2S 收放音硬體驗收程式（開機 0.5s 500Hz 提示音、雙核心 OPI PSRAM 即時直通、GPIO 48 綠轉藍聲控燈號，供麵包板／洞洞板焊接前後驗收）
- `firmware/esp32s3_tse_node/`：ESP32-S3-CAM (N16R8) Arduino 雙核心 WebSocket 串流韌體（Espressif `esp32` 2.0.14 / 2.0.17）
- `backend/`：Python 3.10 + FastAPI + ONNX Runtime GPU (FP16) 聲紋註冊與即時降噪伺服器（含 `debug_tap.py` 雙軌側錄與 `evaluate_wav_tse.py` 離線 A/B 評測工具）
- `mobile_app/`：Flutter 聲紋註冊、模式切換與 60fps 雙軌波形 / $\Delta\text{SNR}$ 視覺化 App（已產出 Release `.apk` 與一鍵預覽腳本）

## 通訊與音訊統一契約

| 項目 | 鎖定規格 |
| :--- | :--- |
| 音訊取樣格式 | `16000 Hz` / `16-bit Signed PCM` / `Mono` |
| 串流封包單位 | `20ms` = `320 samples` = `640 Bytes` |
| ESP32 ↔ FastAPI | Binary WebSocket（雙向 640 Bytes PCM 串流） |
| Flutter → FastAPI | HTTP POST（5～10 秒 16kHz 單聲道 WAV 聲紋註冊） |
| Flutter ↔ FastAPI | JSON WebSocket（`bypass` / `ai_denoise` 控制、10～15 Hz 推送能量與 $\Delta\text{SNR}$） |

## 開發藍圖

- [ ] **Phase 1 (Week 1–2，功能全數通過／僅剩洞洞板焊接)**：麵包板單機 I2S 硬體驗收（`esp32s3_i2s_selftest`）、雙核心 PSRAM Wi-Fi WebSocket 串流韌體（`esp32s3_tse_node`）與 FastAPI Bypass 串流**均已實機驗證通過**；**目前僅剩洞洞板（`7cm×9cm` / `8cm×12cm`）排母焊接與焊後 `5.0V` 電池獨立供電複檢**
- [x] **Phase 2 (Week 3–4，已實機驗證通過)**：筆電獨立 Python 3.10 + CUDA 12.1 環境建置（`setup_backend.ps1`）＋ `POST /api/v1/enroll`（自適應 VAD + 音量正規化 + SpeechBrain ECAPA-TDNN 192 維 L2 聲紋快取）已實機驗證通過
- [x] **Phase 3 (Week 5–7，已實機驗證通過)**：ONNX Runtime GPU FP16 雙階段因果 TSE 引擎（`gtcrn_fp16.onnx` + `causal_tse_fp16.onnx`）＋ 80ms Sliding Window / `sqrt(Hann)` Overlap-Add ＋ RMS 靜音門檻 ＋ 背景滾動 ECAPA-TDNN 語者比對 ＋ `evaluate_wav_tse.py` 離線 A/B 評測與 `debug_tap.py` 雙軌側錄器均已實機驗證通過
- [x] **Phase 4 (Week 8，功能與四端聯調已通過／待焊後終檢)**：Flutter App 控制介面、60fps 雙軌波形／$\Delta\text{SNR}$ 儀表板、Android Release APK 打包及四端實機聯調（麵包板 ESP32-S3 + FastAPI GPU + Flutter App）**全數成功**；待洞洞板焊接完成後進行焊後終檢與展示演練

---

## Part 2：GEMINI.md — 強制開發規範、硬體腳位鎖定與算力限制

> 來源檔案：`GEMINI.md`

# 『聲』臨其『靜』—— 強制開發規範 (Workspace Rules)

本檔案為 Antigravity 工作區常駐規範，所有程式碼產生、架構設計與除錯皆須嚴格遵守以下不可妥協之限制：

## 1. 硬體與腳位鎖定（嚴禁更動或新增外接電阻）
- **主控板**：ESP32-S3-CAM (`N16R8`，16MB Flash / 8MB OPI PSRAM，已卸下鏡頭排線釋放 GPIO；燒錄連接板載 `UART (COM)` Type-C 孔）。
- **禁用腳位**：**GPIO 33 ～ 37** 為內部 8MB OPI PSRAM 專用，程式碼與走線嚴禁讀寫、配置或觸碰。
- **電源穩壓與濾波迴路（無外接電阻）**：
  - `3.7V 聚合物鋰電池 (正/負)` ➔ `TP4056 1A Type-C 充電保護板 (B+/B- 轉 OUT+/OUT-，嚴禁電池直跨 OUT)` ➔ `MT3608 DC-DC 升壓模組 (VIN+/VIN- 轉 VOUT+/VOUT-)` ➔ **上電前必先用三用電表調穩至 `5.0V`** 後接入 ESP32-S3-CAM `5V (VIN) / GND`（嚴禁接入 `3.3V` 軌）。
  - ESP32-S3-CAM `3V3 / GND` 輸出並聯 **`0.1μF (104)` 陶瓷電容 ＋ `10μF～100μF` 電解電容**（緊貼音訊模組焊點濾除升壓漣波）後，供電給 `INMP441` 與 `PCM5102A`。
- **I2S0 麥克風輸入（INMP441 6孔雙排，Core 0 負責；麵包板須跨插中央凹槽）**：
  - `I2S_MIC_PORT`: `I2S_NUM_0`（`VDD`->濾波3.3V, `GND`->GND, `L/R`->GND 鎖定左聲道；嚴禁接 5V）
  - `I2S_MIC_SCK` (BCLK): `GPIO 14`
  - `I2S_MIC_WS` (LRCLK): `GPIO 15`
  - `I2S_MIC_SD` (DOUT): `GPIO 16`
- **I2S1 DAC 輸出（PCM5102A 單排6針 ➔ 3.5mm AUX 接 AT-510W 擴音器或有線耳機，Core 1 負責）**：
  - `I2S_DAC_PORT`: `I2S_NUM_1`（`VIN`->濾波3.3V, `GND`->GND, `SCK`->GND 啟用內部 PLL 免 MCLK；背板跳線 `XSMT`->3V3 解靜音、`FLT/DEMP/FMT`->GND 標準 I2S）
  - `I2S_DAC_BCK` (BCLK): `GPIO 17`
  - `I2S_DAC_LCK` (LRCLK): `GPIO 18`
  - `I2S_DAC_DIN` (DOUT): `GPIO 21`
- **板載狀態指示燈**：
  - 單色 LED (`LED_PIN`): `GPIO 2`
  - WS2812 RGB (`RGB_PIN`): `GPIO 48`
- **洞洞板（`7cm×9cm` 或 `8cm×12cm`）組裝與防嘯叫鐵律**：
  - 先焊 `2.54mm` 單排排母底座再插模組；三個對外插孔（`ESP32 UART Type-C`、`TP4056 Type-C`、`PCM5102A 3.5mm`）統一朝向板邊；`MT3608` 升壓電感與 `INMP441` 上下遠離隔離；接 `AT-510W` 擴音器測試時須以長 AUX 線拉開與麥克風距離或改戴有線耳機防聲學回授嘯叫。

## 2. 韌體驅動與套件版本鎖定
- **Arduino 核心**：強制使用 Espressif `esp32` **2.0.14** 或 **2.0.17** 穩定版（Board: `ESP32S3 Dev Module`, Flash: `16MB (128Mb)`, PSRAM: `OPI PSRAM`）。
- **I2S 驅動 API**：強制使用傳統 `#include <driver/i2s.h>`（`i2s_driver_install`、`i2s_set_pin`、`i2s_read`、`i2s_write`）。**嚴禁**改寫為 ESP-IDF 5.x / Arduino ESP32 3.x 的 `driver/i2s_std.h` 或新版 `ESP_I2S` API。
- **指定第三方庫**：
  - `WebSockets` (Markus Sattler, `2.7.2`)
  - `ArduinoJson` (Benoit Blanchon, `7.4.3`)
- **雙核心與記憶體分工**：
  - 利用 8MB OPI PSRAM（`ps_malloc` / `MALLOC_CAP_SPIRAM`）配置應用層 Ring Buffer（注意：I2S DMA Buffer 維持於內部 SRAM）。
  - Core 0：專職 I2S0 採集（24-bit 於 32-bit 容器右移 `MIC_GAIN_SHIFT = 15` 並做 `int16_t` 飽和夾限）與發送 640 Bytes 二進位封包。
  - Core 1：接收回傳封包，維護 2～3 個封包（40ms～60ms）Jitter Buffer 後寫入 I2S1 播放。

## 3. 統一音訊與通訊契約
- **串流音訊規格**：`16000 Hz` / `16-bit Signed PCM (Little-Endian)` / `Mono`。
- **封包大小**：固定 `20ms` = `320 samples` = **`640 Bytes`**。
- **端到端延遲目標**：整體 `< 100ms`（Phase 1 區域網 Bypass `< 50ms`）。
- **三端通訊介面**：
  1. `ESP32 ↔ FastAPI`（Binary WebSocket）：雙向 640 Bytes PCM 音訊流。
  2. `Flutter → FastAPI`（HTTP POST）：上傳 5～10 秒 16kHz 單聲道 WAV 註冊聲紋（VAD 裁切 + 音量正規化 + ECAPA-TDNN 192/256 維 L2 正規化向量快取於記憶體）。
  3. `Flutter ↔ FastAPI`（JSON WebSocket）：模式切換（`ai_denoise` / `bypass`）與後端 10～15 Hz 推送波形能量及 $\Delta\text{SNR}$。

## 4. 後端算力與記憶體限制
- **目標硬體**：HP 15s 筆電（NVIDIA GeForce MX350/MX450 約 **2GB VRAM** ＋ **8GB 系統 RAM**，Python 3.10 + CUDA 11.8/12.1）。
- **推論預算**：因果輕量化 TSE 模型（因果 Conv-TasNet / VoiceFilter / SpEx+）須以 **ONNX Runtime GPU / TensorRT FP16** 半精度執行，單次 20ms 步進推論壓在 **`10ms` 以內**；嚴禁載入超出 2GB VRAM 之大型非因果模型或造成記憶體洩漏。
- **串流邊界處理**：維護 `60ms～80ms` 滑動歷史視窗（Sliding Window）搭配漢寧窗重疊相加（Overlap-Add）輸出最新 `20ms` 音訊；推論前須經 **RMS 能量門檻偵測**，低於門檻略過推論直接回傳靜音。

## 5. 專案目錄與指定套件分工
- `firmware/`：ESP32-S3 Arduino 雙核心韌體專案（`esp32s3_i2s_selftest` 單機硬體驗收、`esp32s3_tse_node` 雙核心 WebSocket 串流節點）
- `backend/`：FastAPI + ONNX/CUDA 即時聲紋抽取伺服器（指定套件：`fastapi`, `uvicorn[standard]`, `websockets`, `python-multipart`, `torch`/`torchaudio` CUDA 版, `onnxruntime-gpu`, `speechbrain`, `numpy`, `scipy`, `soundfile`, `librosa`）
- `mobile_app/`：Flutter 手機聲紋註冊與 60fps 雙軌波形視覺化 App（指定機制：`permission_handler`、`record` 16kHz Mono WAV 錄製、`AppLifecycleState` 前景自動重連 WebSocket、`CustomPaint` / `fl_chart` 60fps 渲染）

---

## Part 3：firmware/WIRING_GUIDE.md — 詳細硬體接線圖與洞洞板組裝手冊

> 來源檔案：`firmware/WIRING_GUIDE.md`

# 『聲』臨其『靜』—— 詳細硬體接線圖與組裝手冊

本文件為 **ESP32-S3-CAM (`N16R8`)** 雙向 I2S 音訊節點之完整接線基準，適用於 **Phase 1 麵包板插線測試** 與 **`7cm×9cm` / `8cm×12cm` 洞洞板（萬用板）排母焊接**。全電路**嚴禁新增或修改外接電阻**（零外接電阻設計），所有腳位與 `firmware/esp32s3_i2s_selftest/config.h` 及 `firmware/esp32s3_tse_node/config.h` 100% 鎖定同步。

> **四大硬體鐵律（上電前務必默念確認）**
> 1. **禁止觸碰 `GPIO 33 ～ 37`**：為內部 8MB OPI PSRAM 專用腳位，走線與焊錫嚴禁碰觸或短路。
> 2. **先調壓再接主控板**：`MT3608` 接上 ESP32 前，**務必先以三用電表調穩至 `5.0V`**，且僅能接入 `5V (VIN)`，嚴禁接入 `3.3V` 軌。
> 3. **雙關鍵接地跳線**：`INMP441 L/R` 必接 `GND`（鎖定左聲道）；`PCM5102A SCK` 必接 `GND`（啟用內部 PLL 免 MCLK）。
> 4. **卸除鏡頭排線**：ESP32-S3-CAM 必須卸下鏡頭排線，以釋放 `GPIO 15 / 16 / 17 / 18`。

---

## 1. 系統總接線架構圖 (Mermaid)

```mermaid
flowchart LR
    subgraph PWR["① 獨立電源、總開關與升壓穩壓級（洞洞板置於上方遠離麥克風）"]
        direction LR
        BAT["3.7V 聚合物鋰電池<br/>正(+) / 負(-)"]
        TP["TP4056 1A Type-C<br/>充電保護板<br/>(Type-C 朝板邊)"]
        SW["直插滑動開關<br/>(3 腳 SPDT / 2.54mm，耐流 ≥0.5A~1A)<br/>OFF=關機充電／USB燒錄<br/>ON=電池供電"]
        MT["MT3608 DC-DC 升壓<br/>⚠ 接板前電表調穩 5.0V"]
        BAT -- "紅線 ➔ B+<br/>黑線 ➔ B-<br/>(嚴禁直跨 OUT)" --> TP
        TP -- "OUT+ ➔ 中間公共腳 (紅線)" --> SW
        SW -- "任一側腳 ➔ VIN+ (紅線，另一側空接)" --> MT
        TP -- "OUT- ➔ VIN- (黑線直連)" --> MT
    end

    subgraph MCU["② 雙核心主控板（已卸鏡頭排線）"]
        ESP["ESP32-S3-CAM (N16R8)<br/>16MB Flash / 8MB OPI PSRAM<br/>燒錄：UART (COM) Type-C 孔<br/>板載燈：GPIO 2 / GPIO 48<br/>⛔ 禁用：GPIO 33~37"]
    end

    subgraph FILT["③ 3.3V 退耦濾波（緊貼音訊焊點）"]
        CAP["並聯退耦電容組<br/>0.1μF (104) 陶瓷電容<br/>＋ 10μF~100μF 電解電容<br/>(長腳+接3V3 / 白條短腳-接GND)"]
    end

    subgraph MIC["④ I2S0 數位麥克風 (Core 0)"]
        INM["INMP441 (6 孔雙排)<br/>⚠ 嚴禁接 5V<br/>麵包板必跨中央凹槽<br/>L/R 必接 GND"]
    end

    subgraph DAC["⑤ I2S1 音訊輸出 (Core 1)"]
        PCM["PCM5102A (單排 6 針)<br/>SCK 必接 GND (內部 PLL)<br/>背板：XSMT=3V3<br/>FLT/DEMP/FMT=GND"]
        SPK["3.5mm 有線耳機<br/>或 AT-510W 擴音器<br/>(長 AUX 線隔離防嘯叫)"]
    end

    MT -- "VOUT+ (5.0V) ➔ 5V (VIN)<br/>VOUT- ➔ GND" --> ESP
    ESP -- "3V3 / GND" --> CAP
    CAP -- "濾波 3.3V ➔ VDD<br/>GND ➔ GND & L/R" --> INM
    CAP -- "濾波 3.3V ➔ VIN<br/>GND ➔ GND & SCK" --> PCM
    ESP -- "GPIO 14 ➔ SCK (BCLK)<br/>GPIO 15 ➔ WS (LRCLK)" --> INM
    INM -- "SD (DOUT) ➔ GPIO 16" --> ESP
    ESP -- "GPIO 17 ➔ BCK<br/>GPIO 18 ➔ LCK (LRCK)<br/>GPIO 21 ➔ DIN" --> PCM
    PCM -- "3.5mm AUX 孔 (朝板邊)" --> SPK
```

---

## 2. 逐腳接線總表（焊接與三用電表逐腳點檢用）

> **腳位辨識提醒**：不同副廠 ESP32-S3-CAM (`N16R8`) 排針排列偶有細微差異，請**一律以開發板印製之絲印 GPIO 編號為準**，切勿僅憑排針第幾孔盲插。

### A. 電源穩壓與濾波迴路（零外接電阻）

| 起點模組與腳位 | 終點模組與腳位 | 建議線色 | 驗收重點與防呆說明 |
| :--- | :--- | :--- | :--- |
| `3.7V 鋰電池 (+)` | `TP4056` **`B+`** | 粗紅線 | **嚴禁**跨接至 `OUT+`，確保充放電保護生效 |
| `3.7V 鋰電池 (-)` | `TP4056` **`B-`** | 粗黑線 | **嚴禁**跨接至 `OUT-`，焊接前必核對極性 |
| `TP4056` **`OUT+`** | `直插滑動開關` **`中間腳 (公共腳)`** | 粗紅線 | 串接於正極（建議耐流 ≥ `0.5A～1A`）；撥至 `OFF` 可安心關機充電並切斷升壓耗電、防 USB 燒錄互灌；直接插焊於 `2.54mm` 洞洞板，烙鐵 2～3 秒內快焊防融化塑膠底座導致撥桿卡死 |
| `直插滑動開關` **`任一側腳 (ON 側)`** | `MT3608` **`VIN+`** | 粗紅線 | 3 腳 SPDT 款僅接中間腳與任一側腳，另一側腳空接（撥向接線側＝`ON`、撥向空腳側＝`OFF`）；若為 6 腳 DPDT 款可將左右兩排對應腳並聯使耐流加倍；兩側若有金屬外殼固定腳（不導通），須一併焊牢於空焊盤防撥斷 |
| `TP4056` **`OUT-`** | `MT3608` **`VIN-`** | 粗黑線 | 負極直連不經開關，保護後進入系統參考共地 |
| `MT3608` **`VOUT+`** | `ESP32-S3` **`5V (VIN)`** | 粗紅線 | **上電前必空載以三用電表調穩至 `5.00V`**；嚴禁接 `3V3`！ |
| `MT3608` **`VOUT-`** | `ESP32-S3` **`GND`** | 粗黑線 | 與主控板低阻抗共地 |
| `ESP32-S3` **`3V3` / `GND`** | `0.1μF (104)` 陶瓷電容 | 並聯跨接 | 無極性；緊貼 `INMP441` / `PCM5102A` 焊點濾除高頻雜訊 |
| `ESP32-S3` **`3V3` / `GND`** | `10μF～100μF` 電解電容 | 並聯跨接 | **有極性**：長腳 `+` 接 `3V3`、白條短腳 `-` 接 `GND` |

### B. I2S0 數位麥克風：`INMP441`（6 孔雙排，Core 0 負責）

實體 6 孔雙排絲印排列（翻至背面絲印側，依實物絲印為準）：
- 左排由上而下：`VDD`、`GND`、`SD`
- 右排由上而下：`L/R`、`WS`、`SCK`

| INMP441 腳位 | 連接目標 | 訊號方向 | 建議線色 | 驗收重點說明 |
| :--- | :--- | :--- | :--- | :--- |
| **`VDD`** | **濾波 `3.3V`** | 電源輸入 | 橘線 | 工作電壓 1.62~3.63V，**嚴禁誤接 5V** |
| **`GND`** | **系統 `GND`** | 電源地 | 黑線 | 與 ESP32 及 DAC 共地 |
| **`L/R`** | **系統 `GND`** | 準位設定 | 白／黑跳線 | **必接 GND 鎖定左聲道**（浮接或接 3.3V 會導致收音全為 0） |
| **`SCK`** (BCLK) | `ESP32-S3` **`GPIO 14`** | ESP32 ➔ Mic | 黃線 | I2S0 位元時脈 |
| **`WS`** (LRCLK) | `ESP32-S3` **`GPIO 15`** | ESP32 ➔ Mic | 綠線 | I2S0 16kHz 字元時脈（須卸鏡頭排線） |
| **`SD`** (DOUT) | `ESP32-S3` **`GPIO 16`** | Mic ➔ ESP32 | 藍線 | I2S0 數位音訊輸入（須卸鏡頭排線） |

### C. I2S1 音訊 DAC：`PCM5102A`（單排 6 針，Core 1 負責）

典型紫色 `GY-PCM5102` 模組正面單排 6 針絲印順序由左至右為：**`SCK` — `BCK` — `DIN` — `LCK` — `GND` — `VIN`**（仍請以實物絲印為準）。

| PCM5102A 腳位 | 連接目標 | 訊號方向 | 建議線色 | 驗收重點說明 |
| :--- | :--- | :--- | :--- | :--- |
| **`VIN`** | **濾波 `3.3V`** | 電源輸入 | 橘線 | 由濾波 3.3V 供電並就近退耦降低底噪 |
| **`GND`** | **系統 `GND`** | 電源地 | 黑線 | 數位／類比共地 |
| **`SCK`** | **系統 `GND`** | 準位設定 | 白／黑跳線 | **必接 GND**！強制啟用內部 BCK PLL（免外接 MCLK） |
| **`BCK`** | `ESP32-S3` **`GPIO 17`** | ESP32 ➔ DAC | 黃線 | I2S1 位元時脈（`512kHz`） |
| **`LCK`** (LRCK) | `ESP32-S3` **`GPIO 18`** | ESP32 ➔ DAC | 綠線 | I2S1 16kHz 字元時脈 |
| **`DIN`** | `ESP32-S3` **`GPIO 21`** | ESP32 ➔ DAC | 紫線 | I2S1 音訊資料輸出 |
| **`3.5mm AUX 孔`** | 有線耳機 ／ `AT-510W` | 類比輸出 | 3.5mm AUX | 接 `AT-510W` 時必用長 AUX 線拉開與麥克風距離防嘯叫 |

#### PCM5102A 背面 4 組跳線焊盤確認（`H` = `3V3`、`L` = `GND`）

| 背面焊盤編號 | 對應晶片腳位 | 指定設定 | 功能說明 |
| :--- | :--- | :--- | :--- |
| **`H1L`** | `FLT` | 接 **`L` (`GND`)** | 正常延遲數位濾波 |
| **`H2L`** | `DEMP` | 接 **`L` (`GND`)** | 關閉 44.1kHz 去加重 |
| **`H3L`** | **`XSMT`** | 接 **`H` (`3V3`)** | **解除軟靜音（若誤接 L 或懸空會完全無聲！）** |
| **`H4L`** | **`FMT`** | 接 **`L` (`GND`)** | **標準 I2S 格式**（切勿設 H 左對齊） |

### D. ESP32-S3-CAM 板載資源與絕對禁用腳位

| 腳位 | 角色 | 說明 |
| :--- | :--- | :--- |
| **`GPIO 2`** | 板載單色 LED | 內建免外接，與語音偵測同步亮滅 |
| **`GPIO 48`** | 板載 WS2812 RGB | 內建免外接（綠＝Bypass、藍＝AI 降噪／收音、紅＝硬體失敗） |
| **`UART (COM)` Type-C** | 燒錄與序列埠監控 | 韌體上傳與 `115200 baud` 除錯專用孔 |
| **`GPIO 33 ～ 37`** | **⛔ 內部 OPI PSRAM 專用** | **嚴禁任何走線、排針跳線、搭錫或程式讀寫** |

---

## 3. 實體組裝佈局圖（麵包板與 `7×9cm` / `8×12cm` 洞洞板）

### 3.1 麵包板 `INMP441` 跨槽原則

```text
   ✓ 正確（跨插中央凹槽，左右兩排絕緣）        ✕ 錯誤（同側直插，同橫排全短路！）
   ┌───────┬──┬───────┐                     ┌─────────────────┐
   │  VDD ●│凹│● L/R  │                     │  VDD ●━━━● L/R  │ ◀ 電源短路!
   │  GND ●│槽│● WS   │                     │  GND ●━━━● WS   │ ◀ 時脈接地!
   │  SD  ●│  │● SCK  │                     │  SD  ●━━━● SCK  │ ◀ 資料短路!
   └───────┴──┴───────┘                     └─────────────────┘
```

### 3.2 洞洞板（`7cm×9cm` 或 `8cm×12cm`）元件面俯視配置圖

```text
                      洞洞板寬度：9cm（或 12cm）
                                           ▲ [滑動開關 撥桿朝上板邊]
      ┌────────────────────────────────────┴───┴─────────────────┐
      │                                ┌─────────┐               │
 ◀[Type-C] TP4056 充電板  [3.7V鋰電池] │ 滑動開關│┌────────────┐ │
   朝左邊│ (B+/B-接電池)  (背膠或底盒) │直插3P/6P││MT3608 升壓 │ │
      │  │ (OUT+➔開關)                 │OUT+➔VIN+││(調穩 5.0V) │ │
      │  └──────────────┘              └─────────┘└────────────┘ │
      │─ ─ ─ ─ ─ ─ ⚡ 高頻升壓雜訊隔離帶（上下遠離）⚡ ─ ─ ─ ─ ─│
      │  ┌──────────────┐   ┌─────────────────┐                  │
      │  │ 3.3V退耦電容 │   │  ESP32-S3-CAM   │  ┌──────────────┐│
      │  │ 0.1μF(104) ＋│   │    (N16R8)      │  │   PCM5102A   ││
      │  │ 10~100μF 電解│   │ [先焊 2.54 排母] │  │ [先焊6P排母] ││
      │  └──────────────┘   │                 │  │  SCK=GND     │[3.5mm]▶
      │  ┌──────────────┐   │ ⛔ 33~37 勿碰錫 │  │  XSMT=3V3    │ 朝右邊
      │  │   INMP441    │   │                 │  └──────────────┘│
      │  │ [先焊雙3P排母]│   │                 │  [就近0.1μF電容] │
      │  │  左下最遠離  │   └───[UART Type-C]─┘                  │
      └──────────────────────────────▼───────────────────────────┘
                                  朝下板邊
```

**洞洞板焊接 6 大要領**：
1. **先焊排母底座**：先在洞洞板焊好 `2.54mm` 單排排母，再用電表蜂鳴檔測通斷無誤後，最後才將 `ESP32-S3-CAM`、`INMP441`、`PCM5102A` 插入底座，避免烙鐵過熱損壞 MEMS 麥克風或晶片。
2. **外接孔與開關統一朝向板邊**：`TP4056 Type-C`、`ESP32 UART Type-C`、`PCM5102A 3.5mm` 與 **`直插滑動開關`**（撥桿朝向板邊）均對齊外緣，裝入外殼或日常插拔、開關機完全不卡線。
3. **天線區淨空**：`ESP32-S3` 板載 PCB 天線下方請勿佈設粗電源線或大面積走錫，避免影響 2.4GHz Wi-Fi 穩定度。
4. **上下對角隔離**：`MT3608` 升壓電感置於右上角，`INMP441` 置於左下角，大幅降低電源開關電磁干擾串入麥克風。
5. **就近退耦電容**：`0.1μF (104)` 與 `10μF~100μF` 盡量縮短引腳，直接焊在距離 `INMP441` / `PCM5102A` 電源排母最近的焊點。
6. **`滑動開關` 快焊與最後接電池**：將滑動開關直接插焊於洞洞板邊緣（若針腳為 `2.0mm` 腳距，可用鑷子輕掰外兩腳對準 `2.54mm` 洞洞板）；左右若有金屬外殼固定腳（不導通），務必焊牢於空焊盤防撥斷；單腳 **2～3 秒內**快焊完成防高溫融化塑膠底座（若為 6 腳 DPDT 可並聯兩排提升耐流）；全部焊完並確認滑動開關撥至 `OFF` 後，最後才接上鋰電池（電池開機跑 Wi-Fi 串流時可順手量測開關兩端壓降確認 `< 0.05V`）。

---

## 4. 硬體材料表 (BOM) —— 零外接電阻

| 編號 | 零件名稱 | 規格／備註 | 數量 |
| :---: | :--- | :--- | :---: |
| 1 | **ESP32-S3-CAM** | `N16R8`（16MB Flash / 8MB OPI PSRAM，已卸除鏡頭排線） | 1 |
| 2 | **INMP441 數位麥克風** | 6 孔雙排全向性 MEMS I2S 麥克風 | 1 |
| 3 | **PCM5102A 音訊 DAC** | 單排 6 針立體聲 I2S 解碼模組（含 3.5mm 孔） | 1 |
| 4 | **3.7V 聚合物鋰電池** | 附保護板或由 TP4056 負責充放保護 | 1 |
| 5 | **TP4056 1A Type-C 充電保護板** | 帶 `B+/B-` 與 `OUT+/OUT-` 獨立保護焊盤版本 | 1 |
| 6 | **直插滑動開關** | 3 腳 SPDT（或 6 腳 DPDT 並聯），2.54mm 腳距、耐流 ≥ 0.5A~1A，串接於 `TP4056 OUT+` 與 `MT3608 VIN+` 之間 | 1 |
| 7 | **MT3608 DC-DC 升壓模組** | 上電前須空載調穩至 `5.00V` | 1 |
| 8 | **退耦濾波電容組** | `0.1μF (104)` 陶瓷電容 ＋ `10μF～100μF` 電解電容 | 各 1～2 顆 |
| 9 | **洞洞板與排母** | `7cm×9cm` 或 `8cm×12cm` 洞洞板 ＋ `2.54mm` 單排排母 | 1 套 |
| 10 | **音訊監聽輸出** | 3.5mm 有線耳機，或 `AT-510W` 擴音器＋長 `3.5mm` 公對公 AUX 線 | 1 組 |

---

## 5. 上電前 8 步三用電表安檢表

- [ ] **1. 鏡頭排線與禁用腳位**：確認 `ESP32-S3-CAM` 鏡頭排線已卸除，且 `GPIO 33 ～ 37` 完全空腳無碰錫。
- [ ] **2. 斷電短路初檢**：未通電下，三用電表蜂鳴檔量測 `5V` 對 `GND`、`3.3V` 對 `GND`，確認均無持續導通短路。
- [ ] **3. 電池、保護板與滑動開關**：確認 `3.7V 鋰電池` 僅接於 `TP4056 B+/B-`（未跨 `OUT`）；蜂鳴檔確認滑動開關撥至 `OFF` 側時 `OUT+`（中間腳）與 `VIN+`（接線側腳）斷開、撥至 `ON` 側時導通，`OUT-` 與 `VIN-` 直連，且焊／接鋰電池前必先撥至 **`OFF`**。
- [ ] **4. MT3608 空載先調壓至 `5.00V`**：斷開 ESP32 連線，確認滑動開關撥至 `OFF` 時 `MT3608 VOUT+ / VOUT-` 為 **`0V`**；將滑動開關撥至 `ON` 後用三用電表調穩至 `5.00V (±0.05V)`；再撥回 `OFF` 才接回 ESP32 **`5V (VIN)`**（絕不接 `3V3`；日後插電腦 USB 燒錄請先將滑動開關撥至 `OFF` 防互灌）。
- [ ] **5. 濾波電容極性**：確認 `10μF~100μF` 電解電容長腳 `+` 接 `3.3V`、白條短腳 `-` 接 `GND`。
- [ ] **6. INMP441 逐腳導通檢查**：蜂鳴檔確認 `L/R` 與 `GND` 導通，`SCK / WS / SD` 對應 `GPIO 14 / 15 / 16`，且 `VDD` 僅接 `3.3V`。
- [ ] **7. PCM5102A 逐腳與背板確認**：蜂鳴檔確認 `SCK` 與 `GND` 導通，`BCK / LCK / DIN` 對應 `GPIO 17 / 18 / 21`，背板 `XSMT=3V3`、`FLT/DEMP/FMT=GND`。
- [ ] **8. 初次通電與單機自檢**：插上有線耳機（或長 AUX 線拉開 `AT-510W` 擴音器），先維持滑動開關為 **`OFF`**，經 `UART (COM)` Type-C 燒錄 `firmware/esp32s3_i2s_selftest`，依序驗收「開機 0.5 秒 500Hz 提示音 ➔ 綠燈待機 ➔ 說話藍燈即時直通 ➔ 拔除 USB 並將滑動開關撥至 **`ON`** 改由 5.0V 電池獨立啟動」。

---

## Part 4：firmware/esp32s3_tse_node/README.md — 雙核心 PSRAM WebSocket 串流韌體

> 來源檔案：`firmware/esp32s3_tse_node/README.md`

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

---

## Part 5：firmware/esp32s3_i2s_selftest/README.md — 單機 I2S 硬體驗收程式

> 來源檔案：`firmware/esp32s3_i2s_selftest/README.md`

# ESP32-S3 單機 I2S 收放音硬體驗收程式 (`esp32s3_i2s_selftest`)

本程式專供 **Phase 1 麵包板插線測試、5.0V 獨立電池供電測試、以及洞洞板（萬用板）排母焊接前後** 進行完整單機硬體驗收，無須連線 Wi-Fi 或啟動後端伺服器即可獨立運作。

---

## 1. 鎖定腳位接線表（焊接前請逐腳三用電表蜂鳴檔確認）

> **警告**：ESP32-S3-CAM (`N16R8`) 之 **GPIO 33 ～ 37** 為內部 8MB OPI PSRAM 專用腳位，洞洞板走線與排母焊接時嚴禁觸碰或短路！全電路無須任何外接電阻。

### 0. 電源穩壓與濾波迴路（獨立供電驗收必檢）
- `3.7V 聚合物鋰電池 (正/負)` ➔ `TP4056 充電板 (B+/B-)`（嚴禁直接跨接至 `OUT+/OUT-`）➔ `TP4056 (OUT+)` 經 **`迷你船型開關 KCD11`** 串接至 `MT3608 (VIN+)`，`TP4056 (OUT-)` 直連 `MT3608 (VIN-)`（充電與電腦 USB 燒錄時請先將 `KCD11` 切至 `OFF` 防互灌）。
- **上電前鐵律**：`MT3608 (VOUT+/VOUT-)` 接入 ESP32-S3-CAM `5V (VIN) / GND` 前，**務必先以三用電表旋鈕調穩至 `5.0V`**，嚴禁接入 `3.3V` 電源軌！
- ESP32-S3-CAM `3V3 / GND` 並聯 **`0.1μF (104)` 陶瓷電容 ＋ `10μF～100μF` 電解電容**（緊貼兩顆音訊模組電源焊點），濾除 MT3608 升壓漣波。
- **洞洞板（`7cm×9cm` / `8cm×12cm`）配置要領**：先焊 `2.54mm` 單排排母底座再插模組；三個對外插孔（`ESP32 UART Type-C`、`TP4056 Type-C`、`PCM5102A 3.5mm`）統一朝向板邊；`MT3608` 與 `INMP441` 上下遠離隔離；麵包板插接時 **6 孔雙排 `INMP441` 必須跨插中央凹槽**。

### A. I2S0 數位麥克風：`INMP441`（6 孔雙排模組，Core 0 負責）
| INMP441 腳位 | 連接目標 | 驗收重點說明 |
| :--- | :--- | :--- |
| `VDD` | **濾波 3.3V** | 嚴禁誤接 5V；建議就近並聯 `100nF` + `10µF` 退耦電容至 `GND` |
| `GND` | **GND** | 與主控板及 DAC 共地 |
| `L/R` | **GND** | 鎖定左聲道（若浮接或誤接 3.3V 將導致收音全為 0） |
| `SCK` (BCLK) | **GPIO 14** | I2S0 位元時脈 |
| `WS` (LRCLK) | **GPIO 15** | I2S0 左右聲道字元選擇時脈 |
| `SD` (DOUT) | **GPIO 16** | I2S0 資料輸入（麥克風送往 ESP32-S3） |

### B. I2S1 音訊解碼器：`PCM5102A`（單排 6 針模組，Core 1 負責）
| PCM5102A 腳位 | 連接目標 | 驗收重點說明 |
| :--- | :--- | :--- |
| `VIN` | **濾波 3.3V** | 供電腳（與主控共地並加濾波電容降低底噪） |
| `GND` | **GND** | 數位／類比共地 |
| `SCK` | **GND** | **必接 GND**！強制啟用 PCM5102A 內部 BCK PLL（免 MCLK） |
| `BCK` | **GPIO 17** | I2S1 位元時脈（韌體自動鎖定 `32 * fs = 512kHz`） |
| `LCK` (LRCK) | **GPIO 18** | I2S1 字元時脈（`16kHz`） |
| `DIN` | **GPIO 21** | I2S1 音訊資料輸出（ESP32-S3 送往 DAC 3.5mm 耳機孔） |

> **PCM5102A 背板焊點與擴音防嘯叫備註**：
> 1. 若模組背面／側邊有未焊跳線，請確認 `XSMT` 接 `3V3`（解除靜音），`FLT`、`DEMP`、`FMT` 接 `GND`（標準 I2S 格式）。
> 2. 驗收時請插上 **3.5mm 有線耳機**，或使用較長的 `3.5mm` 公對公 AUX 音源線拉開 **`AT-510W` 可攜式擴音器** 與 `INMP441` 麥克風的距離，避免近距離即時直通產生聲學回授嘯叫。

### C. 板載狀態指示燈
- **GPIO 2**：板載單色狀態 LED（與聲控藍燈同步點亮）
- **GPIO 48**：板載 WS2812 RGB 全彩指示燈

---

## 2. Arduino IDE 強制燒錄設定

請於 Arduino IDE 2.x 確認以下設定（**嚴禁使用 esp32 3.x 核心**，否則編譯器將觸發防呆錯誤）：

| 設定項目 (Tools 選單) | 指定選項 |
| :--- | :--- |
| **開發板管理員版本** | `esp32` by Espressif Systems **`2.0.14`** 或 **`2.0.17`** |
| **Board** | `ESP32S3 Dev Module` |
| **Flash Size** | `16MB (128Mb)` |
| **PSRAM** | **`OPI PSRAM`**（必開！供 8MB OPI PSRAM Ring Buffer 驗收） |
| **USB CDC On Boot** | 走 UART0 (CH340) 燒錄埠選 `Disabled`；走 Native USB 埠選 `Enabled` |

---

## 3. 四階段標準驗收流程（麵包板 ／ 洞洞板焊接後通用）

1. **上電斷路／短路初檢（未插電）**：
   - 以三用電表量測 `3.3V` 對 `GND`、`5V` 對 `GND` 阻值，確認無短路後再插入 USB 或 5.0V 電池供電。
2. **開機自檢與 0.5 秒 500Hz 提示音驗收**：
   - 按下 `RST` 鍵：
     - **暖黃燈**（約 0.25 秒）：初始化並讀寫測試 8MB OPI PSRAM Ring Buffer 與 I2S0 / I2S1 驅動。
     - **青色燈**（約 0.6 秒）：3.5mm 耳機雙耳應清晰聽見 **0.5 秒平順無爆音之 500Hz「嗶——」提示音**（代表 `GPIO 17/18/21` 與 `PCM5102A` 焊接及 PLL 鎖定 100% 正常）。
3. **即時收放音直通與綠轉藍聲控燈號驗收**：
   - 提示音結束後，`GPIO 48` 轉為 **柔和綠燈恆亮**（待機狀態）。
   - 對著 `INMP441` 輕敲或說話：
     - 耳機雙耳應立即同步聽見清晰原音直通（端到端延遲約 `40~50ms`，無破音、無週期性斷音）。
     - 說話瞬間 `GPIO 48` 由 **綠燈轉為藍燈**（音量愈大藍光愈亮，停頓約 `120ms` 後自動回綠燈），且 `GPIO 2` 單色 LED 同步亮滅。
4. **5.0V 獨立供電離線驗收**：
   - 拔除電腦 USB 線，改由行動電源或 5.0V 穩壓電池盒供電（韌體未放 `while(!Serial)` 阻塞，可直接冷啟動），確認依然具備「開機 500Hz 提示音 ➔ 綠燈待機 ➔ 說話藍燈與耳機即時直通」。

---

## 4. 序列埠監控 (`115200 baud`) 與常見故障速查表

正常運作時序列埠每 `250ms` 輸出如下指標：
```text
[OK]   OPI PSRAM Ready : 8192 KB total / 8189 KB free
[OK]   I2S0 (INMP441: GPIO 14,15,16) & I2S1 (PCM5102A: GPIO 17,18,21) Ready.
[TEST] Playing 0.5s 500Hz boot tone on PCM5102A...
[READY] Passthrough active! Speak into INMP441 (Standby=GREEN, Voice=BLUE).
[AUDIO] RMS:   38.4 | Peak:   142 | LED: GREEN (STANDBY)
[AUDIO] RMS: 1920.6 | Peak:  6850 | LED: BLUE (VOICE)
```

| 異常現象 | 根因定位與排錯方式 |
| :--- | :--- |
| **開機恆亮紅燈、`GPIO 2` 快閃** | OPI PSRAM 讀寫失敗或 I2S 腳位配置錯誤；檢查 `Tools -> PSRAM -> OPI PSRAM` 及 `GPIO 33~37` 是否被外接電路干擾。 |
| **無 500Hz 開機提示音，但燈號正常綠轉藍** | 麥克風正常，問題出在 **PCM5102A 側**：檢查 `SCK` 是否確實接地 (`GND`)、`GPIO 17(BCK)/18(LCK)/21(DIN)` 是否虛焊或錯位、耳機插頭是否插到底。 |
| **有 500Hz 開機提示音，但說話無聲且恆亮綠燈** | DAC 正常，問題出在 **INMP441 側**：查看序列埠是否出現 `[DIAG] 警告：INMP441 連續 0.5 秒讀值無變化`，檢查 `GPIO 14/15/16` 虛焊、`L/R` 是否確實接 `GND`、`VDD` 是否有 `3.3V`。 |
| **安靜時也一直卡在藍燈 (`RMS > 350`)** | 3.3V 電源紋波過大或麥克風 `GND` 接觸不良；請於 `INMP441` 的 `VDD` 與 `GND` 間就近補上 `100nF` 陶瓷電容與 `10µF` 電解／鉭質電容，或微調程式內 `VOICE_RMS_THRESHOLD`。 |
| **待機顯示紅燈、故障顯示綠燈（紅綠顛倒）** | 個別副廠 ESP32-S3-CAM 板載燈珠採用 `RGB` 而非標準 `GRB` 排列；將 `esp32s3_i2s_selftest.ino` 頂部 `#define RGB_SWAP_RG 0` 改為 `1` 即可修正（藍燈通道不受影響）。 |

---

## Part 6：backend/README.md — FastAPI + ONNX Runtime GPU FP16 後端伺服器

> 來源檔案：`backend/README.md`

# Backend — 『聲』臨其『靜』FastAPI + ONNX Runtime GPU FP16 即時降噪伺服器

專為 **HP 15s 筆電（NVIDIA GeForce MX350 2GB VRAM / 8GB RAM）** 最佳化的端雲協同後端，負責：
1. **HTTP 聲紋註冊 (`POST /api/v1/enroll`)**：接收 Flutter App 上傳的 5～10 秒 `16kHz / 16-bit / Mono WAV`，執行自適應 **VAD 靜音裁切**、**音量正規化**，並以預訓練 **SpeechBrain ECAPA-TDNN (`speechbrain/spkrec-ecapa-voxceleb`)** 抽取 **192 維 L2 正規化聲紋向量**快取於記憶體。
2. **ESP32-S3 雙向即時音訊串流 (`WS /ws/v1/esp32`)**：接收 `20ms = 320 samples = 640 Bytes` Little-Endian PCM16 封包，於 `bypass` 模式次毫秒直通；於 `ai_denoise` 模式經過 **RMS 靜音門檻防呆 ➔ 80ms 滑動歷史視窗 ＋ `sqrt(Hann)` Overlap-Add ➔ ONNX Runtime GPU FP16 雙階段因果引擎 (`gtcrn_fp16.onnx` ＋ `causal_tse_fp16.onnx`) ＋ 背景非同步滾動 ECAPA-TDNN 語者比對**，單步推論壓在 **`< 10ms`**。
3. **Flutter 控制與遙測通道 (`WS /ws/v1/app`)**：接收 `bypass` / `ai_denoise` 模式切換與 `ping` 心跳，並以 **12.5 Hz (80ms)** 即時推送雙軌能量 (`raw_rms` / `clean_rms`)、$\Delta\text{SNR}$ 與推論延遲。

---

## 一鍵安裝與啟動（零系統環境污染）

所有 Python 3.10、CUDA 12.1 PyTorch、ONNX Runtime GPU 與預訓練模型權重均獨立安裝於 `backend\.python`、`backend\.venv` 與 `backend\models`，無需手動安裝數 GB 的 CUDA Toolkit / cuDNN：

### 1. 一鍵完整安裝（首次建置或重建環境）
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File c:\esp32s3-ai-tse\backend\setup_backend.ps1
```

### 2. 啟動區域網 FastAPI 伺服器
直接雙擊 `backend\start_backend.bat`，或於終端機執行：
```powershell
cd c:\esp32s3-ai-tse\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```
啟動後終端機會印出筆電的區域網 `IPv4`（例如 `192.168.1.105`），將 `<IPv4>:8000` 填入 Flutter App 並關閉「離線模擬 (Mock)」開關即可實機連動！

---

## 測試、壓測與無硬體模擬

```powershell
cd c:\esp32s3-ai-tse\backend

# 1. 執行單元與 API/WebSocket 整合測試
.\.venv\Scripts\python.exe -m pytest -v

# 2. 實測 MX350 20ms 推論延遲、噪音抑制與 VRAM 使用量
.\.venv\Scripts\python.exe scripts\benchmark_latency.py

# 3. 尚未接上 ESP32-S3 硬體時，模擬 640B/20ms 音訊串流讓 Flutter 顯示真實即時波形
.\.venv\Scripts\python.exe scripts\simulate_esp32_client.py --host 127.0.0.1:8000 --seconds 60
```

---

## API 與 WebSocket 契約速查

| 端點 | 協定 | 說明 |
| :--- | :--- | :--- |
| `GET /health` | HTTP JSON | GPU / CUDA / ONNX Provider 與模型就緒狀態 |
| `GET /api/v1/status` | HTTP JSON | 詳細 VRAM、模型、連線數與最新遙測摘要 |
| `POST /api/v1/enroll` | HTTP Multipart (`file`) | 上傳 5～10s 16kHz Mono WAV，回傳 `status/success/duration_sec/embedding_dim/message` |
| `DELETE /api/v1/enroll` | HTTP JSON | 清除記憶體聲紋快取並切回 `bypass` |
| `POST /api/v1/mode` | HTTP JSON | 切換 `{"mode": "bypass" \| "ai_denoise"}` |
| `WS /ws/v1/app` | JSON WebSocket | Flutter 控制指令 (`set_mode`/`ping`) 與 12.5 Hz 雙軌能量 / $\Delta\text{SNR}$ 廣播 |
| `WS /ws/v1/esp32` | Binary WebSocket | ESP32-S3 雙向 640 Bytes (20ms) 16kHz 16-bit LE Mono PCM 串流（別名 `/ws/audio`） |

---

## Part 7：mobile_app/README.md — Flutter 聲紋註冊與 60fps 雙軌波形儀表板

> 來源檔案：`mobile_app/README.md`

# Mobile App — 『聲』臨其『靜』Flutter 聲紋註冊與 60fps 雙軌波形儀表板

負責 `5～10 秒` `16000 Hz / 16-bit Signed PCM / Mono WAV` 聲紋錄製上傳、模式切換（`bypass` / `ai_denoise`）、`AppLifecycleState` 前景自動重連與 **60fps 雙軌波形 / ΔSNR** 渲染；內建 **離線 Mock 模擬引擎**，無需硬體或後端即可完整驗收。

## 常用啟動與打包指令

### 1. 在 Windows 筆電用 Chrome 秒開預覽
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter run -d chrome
```

### 2. 在你的 iPhone 17 透過同一個 Wi-Fi 預覽（Safari 行動網頁 / 加入主畫面）
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter run -d web-server --web-hostname 0.0.0.0 --web-port 8080
```
啟動後，用 iPhone 17 打開 `http://<筆電區域網IP>:8080`，點選 Safari 下方分享鈕 ➔ **「加入主畫面」** 即可全螢幕操作（若於非 HTTPS 區域網測試，可直接點擊畫面中的「免麥克風：載入 6 秒測試聲紋體驗註冊」驗證全流程）。

### 3. 打包獨立安裝檔 `.apk`（傳給學校同學的 Android 手機安裝）
```powershell
cd c:\esp32s3-ai-tse\mobile_app
flutter build apk --release
```
輸出檔案位置：`mobile_app\build\app\outputs\flutter-apk\app-release.apk`

---

## Part 8：核心程式碼實作亮點與精確工程參數附錄

以下參數皆直接萃取自專案原始碼，未包含 `network_config.h` 等可能含有連線憑證之設定檔。

### 8.1 韌體端硬體與音訊基準（`firmware/esp32s3_tse_node/config.h`）

| 項目 | 鎖定值／定義 | 說明 |
| :--- | :--- | :--- |
| 目標開發板 | `ESP32S3 Dev Module` (`ESP32-S3-CAM N16R8`) | 16MB Flash / 8MB OPI PSRAM |
| Arduino 核心 | Espressif `esp32` `2.0.14` / `2.0.17` | 僅限傳統 `#include <driver/i2s.h>` |
| 禁用腳位 | `GPIO 33 ～ 37` | 內部 8MB OPI PSRAM 專用，嚴禁操作 |
| I2S0 麥克風（INMP441） | `I2S_NUM_0`：`SCK=14`, `WS=15`, `SD=16` | `VDD->3V3`, `GND->GND`, `L/R->GND` |
| I2S1 DAC（PCM5102A） | `I2S_NUM_1`：`BCK=17`, `LCK=18`, `DIN=21` | `VIN->3V3`, `GND->GND`, `SCK->GND` |
| 板載狀態燈號 | `LED_PIN=2`, `RGB_PIN=48` | 單色 LED 與 WS2812 RGB |
| 音訊與封包常數 | `SAMPLE_RATE=16000`, `CHUNK_SAMPLES=320`, `CHUNK_BYTES=640` | 16-bit Signed PCM / Mono / 20ms |
| 增益位移 | `MIC_GAIN_SHIFT=15` | 24-bit 轉 16-bit 安全右移搭配 `int16_t` 飽和夾限 |

### 8.2 後端串流 DSP 與 2GB VRAM 算力保護（`backend/app/config.py`, `tse_engine.py`）

- **統一滑動視窗與 STFT Overlap-Add**：
  - `SLIDING_WINDOW_MS = 80`（`SLIDING_WINDOW_SAMPLES = 1280 = LCM(320, 256)`，恰好等於 4 個 ESP32 封包、5 個 STFT Hop）。
  - `STFT_N_FFT = 512`、`STFT_HOP_SAMPLES = 256`（`16ms` hop，對齊預訓練 GTCRN 規格）、`STFT_FREQ_BINS = 257`。
  - 採用 `sqrt(Hann)` 視窗達成 COLA（Constant Overlap-Add）完美重構，搭配 `FIFO_PREFILL_SAMPLES = 192`（`12ms` 最小無欠載排隊緩衝），確保每次輸入 `320 samples` (`640B`) 必精準輸出 `320 samples` (`640B`)。
- **RMS 靜音門檻防呆（Silent Threshold Guard）**：
  - `RMS_GATE_THRESHOLD = 0.0095`，搭配 `RMS_GATE_HANGOVER_CHUNKS = 8`（`160ms` 尾音保護）。
  - 低於門檻且尾音保護結束時，略過神經網路推論直接輸出靜音，有效節省 MX350 GPU 算力。
- **2GB VRAM 算力與遙測保護**：
  - `GPU_VRAM_LIMIT_BYTES` 預設上限 **`1024 MB`**（`GPU_VRAM_LIMIT_MB = 1024`），為 HP 15s 筆電之 NVIDIA GeForce MX350（2048 MiB VRAM / 8GB RAM）保留充足餘裕。
  - 單步推論預算 `INFERENCE_BUDGET_MS = 10.0` ms（相對於 `20ms` 封包步進）。
  - `TELEMETRY_INTERVAL_SEC = 0.08`（`12.5 Hz`，嚴格落於 `10～15 Hz` 規範區間）。
- **非阻塞背景滾動 ECAPA-TDNN 語者比對**：
  - `SPEAKER_VERIFY_WINDOW_SAMPLES = 0.70s` 滾動語音視窗，每 `SPEAKER_VERIFY_INTERVAL_CHUNKS = 4` 個封包（`80ms`）於背景單執行緒觸發一次餘弦相似度更新，不阻塞 20ms 音訊主執行緒。
  - `ECAPA_DEVICE` 預設為 **`cpu`**，避免背景語者比對與 ONNX Runtime CUDA 在 MX350 Windows WDDM 排程搶佔造成推論延遲毛刺。
  - 語者相似度平滑區間：`SPEAKER_SIM_LOW = 0.15` ～ `SPEAKER_SIM_HIGH = 0.26`、`BYSTANDER_ATTENUATION_FLOOR = 0.0`。
  - 後處理參數：`POST_FILTER_STRENGTH = 1.65`、`POST_NOISE_GATE_RMS = 0.0035`。

### 8.3 ONNX FP16 雙階段模型建構與 Windows 相容性（`backend/app/tse_onnx_builder.py`, `speaker_encoder.py`）

- **Stage 1：`gtcrn_fp16.onnx`（環境降噪）**：
  - 由預訓練 16kHz 因果 **GTCRN**（48K 參數，`gtcrn_simple.onnx`，約 500 KB）轉換而得，專責即時消除穩態與非穩態背景噪音（風扇、車流、白噪、咖啡廳底噪）。
- **Stage 2：`causal_tse_fp16.onnx`（目標語者條件抽取）**：
  - 因果 VoiceFilter 風格 FiLM 語者條件時頻遮罩網路，融合 80ms 滑動視窗頻譜歷史、192 維 ECAPA-TDNN 目標聲紋向量、目標語者頻譜先驗與滾動語者相似度，輸出平順因果時頻遮罩保留目標說話者並抑制旁人語音。
- **FP16 數值穩定性保護策略**：
  - 轉檔時設定 `keep_io_types=True`，並透過 `op_block_list` 保留對低精度敏感的運算維持 FP32：`LayerNormalization`、`InstanceNormalization`、`BatchNormalization`、`Softmax`、`ReduceMean`、`ReduceSum`、`Pow`、`Sqrt`、`Reciprocal`、`Div`、`GRU`。
- **SpeechBrain Windows 相容與記憶體防洩漏**：
  - 下載與載入 `speechbrain/spkrec-ecapa-voxceleb`（192 維 L2 正規化聲紋）時採用 `LocalStrategy.COPY`，避免 Windows 非開發者模式 symlink 權限錯誤（`WinError 1314`）。
  - 推論階段採用 `torch.inference_mode()`，並於註冊完成後釋放暫存快取防止 2GB VRAM 記憶體洩漏。
  - 若啟用 `TSE_SKIP_MODEL_DOWNLOAD` 且無本地權重，具備 `offline-mfcc-fallback-192` 安全離線降級機制；另補齊新舊版 `torchaudio.list_audio_backends` 相容處理。

### 8.4 行動端 Flutter 架構與介面常數（`mobile_app/lib/core/constants.dart`, `dashboard_screen.dart`）

- **音訊與註冊常數**：
  - 嚴格對齊 `16000 Hz / 16-bit Signed PCM / Mono`（`bytesPerSecond = 32000 Bytes/s`）。
  - 聲紋註冊時長限制：`minEnrollSeconds = 5` ～ `maxEnrollSeconds = 10` 秒。
- **後端端點契約**：
  - 預設連接埠 `8000`，聲紋註冊 `POST /api/v1/enroll`，即時控制與遙測 `WS /ws/v1/app`。
- **60fps 雙軌視覺化與元件模組**：
  - `waveformHistoryLength = 180` 點（約 3 秒視覺長度 @ 60fps 插值更新）。
  - 主控台採深色科技配色（背景 `#0B101E`、主視覺藍 `#38BDF8`），模組化拆分為 `ConnectionBar`、`EnrollmentCard`、`ModeToggleCard`、`DualWaveformCard`。
- **生命週期與離線持久化**：
  - `DashboardScreen` 混入 `WidgetsBindingObserver`，監聽 `AppLifecycleState.resumed` 於 App 切回前景時自動重連 WebSocket。
  - 內建本機偏好設定鍵值（伺服器位址 `tse_server_host`、Mock 模式開關 `tse_mock_mode`、TLS 開關 `tse_use_tls`），支援無後端離線 Mock 體驗。

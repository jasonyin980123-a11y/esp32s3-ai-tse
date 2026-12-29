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

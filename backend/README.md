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

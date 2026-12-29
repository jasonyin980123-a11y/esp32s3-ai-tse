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

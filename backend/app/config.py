"""集中管理統一音訊契約、通訊協定、2GB VRAM 算力預算與串流參數。

所有常數嚴格對齊根目錄 `GEMINI.md` 與 `mobile_app/lib/core/constants.dart`。
"""

from __future__ import annotations

import os
from pathlib import Path

# ==================== 專案路徑 ====================
BACKEND_ROOT: Path = Path(__file__).resolve().parent.parent
MODELS_DIR: Path = BACKEND_ROOT / "models"
RECORDINGS_DIR: Path = BACKEND_ROOT / "recordings"
SPEECHBRAIN_ECAPA_DIR: Path = MODELS_DIR / "speechbrain_ecapa"
GTCRN_FP32_ONNX_PATH: Path = MODELS_DIR / "gtcrn_simple.onnx"
GTCRN_FP16_ONNX_PATH: Path = MODELS_DIR / "gtcrn_fp16.onnx"
CAUSAL_TSE_FP16_ONNX_PATH: Path = MODELS_DIR / "causal_tse_fp16.onnx"

# ==================== 統一音訊與封包契約 (GEMINI.md) ====================
SAMPLE_RATE: int = 16000
NUM_CHANNELS: int = 1
BITS_PER_SAMPLE: int = 16
BYTES_PER_SAMPLE: int = BITS_PER_SAMPLE // 8
CHUNK_MS: int = 20
CHUNK_SAMPLES: int = 320  # 20ms @ 16kHz
CHUNK_BYTES: int = CHUNK_SAMPLES * BYTES_PER_SAMPLE  # 640 Bytes

# 聲紋註冊時長範圍（Flutter 端為 5~10 秒，後端保留合理容錯邊界）
MIN_ENROLL_SECONDS: float = 4.5
MAX_ENROLL_SECONDS: float = 15.0
MIN_VOICED_SECONDS: float = 1.0
EMBEDDING_DIM: int = 192  # SpeechBrain ECAPA-TDNN VoxCeleb 192-dim

# ==================== 串流視窗與 Overlap-Add 參數 ====================
# 80ms 滑動歷史視窗 = 1280 samples = LCM(320, 256) = 4 個 ESP32 封包 = 5 個 STFT Hop
SLIDING_WINDOW_MS: int = 80
SLIDING_WINDOW_SAMPLES: int = 1280
STFT_N_FFT: int = 512
STFT_HOP_SAMPLES: int = 256  # 16ms hop (對齊 GTCRN 預訓練權重規格)
STFT_FREQ_BINS: int = STFT_N_FFT // 2 + 1  # 257 bins
FIFO_PREFILL_SAMPLES: int = 192  # 12ms 最小無欠載重採樣排隊對齊緩衝

# ==================== RMS 靜音門檻防呆與語者相似度參數 ====================
RMS_GATE_THRESHOLD: float = float(os.getenv("TSE_RMS_GATE_THRESHOLD", "0.0095"))
RMS_GATE_HANGOVER_CHUNKS: int = int(os.getenv("TSE_RMS_HANGOVER_CHUNKS", "8"))  # 160ms 尾音保護

# 滾動 ECAPA-TDNN 非同步目標語者驗證參數（不阻塞 20ms 音訊主執行緒）
SPEAKER_VERIFY_WINDOW_SAMPLES: int = int(SAMPLE_RATE * 0.50)  # 0.50s 滾動語音視窗（加快旁人切換反應）
SPEAKER_VERIFY_INTERVAL_CHUNKS: int = 3  # 每 60ms 觸發一次背景相似度更新
SPEAKER_SIM_LOW: float = float(os.getenv("TSE_SPEAKER_SIM_LOW", "0.28"))
SPEAKER_SIM_HIGH: float = float(os.getenv("TSE_SPEAKER_SIM_HIGH", "0.42"))
BYSTANDER_ATTENUATION_FLOOR: float = float(os.getenv("TSE_BYSTANDER_FLOOR", "0.0"))
POST_FILTER_STRENGTH: float = float(os.getenv("TSE_POST_FILTER_STRENGTH", "1.65"))
POST_NOISE_GATE_RMS: float = float(os.getenv("TSE_POST_NOISE_GATE_RMS", "0.0035"))

# ==================== 2GB VRAM 算力保護與推論限制 ====================
# 目標硬體：HP 15s NVIDIA GeForce MX350 (2048 MiB VRAM / 8GB RAM)
GPU_VRAM_LIMIT_BYTES: int = int(os.getenv("TSE_GPU_VRAM_LIMIT_MB", "1024")) * 1024 * 1024
INFERENCE_BUDGET_MS: float = 10.0
TELEMETRY_INTERVAL_SEC: float = 0.08  # 12.5 Hz (嚴格落於 10~15 Hz 規範)

# 允許透過環境變數控制是否跳過自動下載或強制 CPU 測試
FORCE_CPU: bool = os.getenv("TSE_FORCE_CPU", "0").strip() in {"1", "true", "True"}
# 預設將背景 ECAPA-TDNN 語者比對放於 CPU，避免與 ONNX Runtime CUDA 在 MX350 WDDM 排程搶佔造成延遲毛刺
ECAPA_DEVICE: str = os.getenv("TSE_ECAPA_DEVICE", "cpu").strip().lower()
SKIP_MODEL_DOWNLOAD: bool = os.getenv("TSE_SKIP_MODEL_DOWNLOAD", "0").strip() in {
    "1",
    "true",
    "True",
}
DEBUG_TAP_AUTO: bool = os.getenv("TSE_DEBUG_TAP_AUTO", "0").strip() in {
    "1",
    "true",
    "True",
}

# Pretrained model sources
ECAPA_HF_REPO: str = "speechbrain/spkrec-ecapa-voxceleb"
GTCRN_DOWNLOAD_URL: str = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speech-enhancement-models/gtcrn_simple.onnx"
)

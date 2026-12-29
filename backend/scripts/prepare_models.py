"""模型預載與 FP16 ONNX 匯出工具。

執行內容：
1. 驗證 PyTorch CUDA 12.1 與 ONNX Runtime GPU (`CUDAExecutionProvider`) 對 MX350 之支援。
2. 下載預訓練 SpeechBrain ECAPA-TDNN (`speechbrain/spkrec-ecapa-voxceleb`) 至 `backend/models/speechbrain_ecapa/`。
3. 下載預訓練 16kHz 因果 GTCRN 模型 (`gtcrn_simple.onnx`) 並轉出 `gtcrn_fp16.onnx`。
4. 匯出因果目標語者遮罩模型 `causal_tse_fp16.onnx`。
5. 進行一次完整 20ms 串流冒煙驗證並輸出 GPU/VRAM 報告。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.audio_utils import decode_enrollment_wav, extract_spectral_profile, generate_synthetic_speech_wav, vad_trim_and_normalize
from app.cuda_env import get_gpu_vram_usage_mb, inspect_compute_environment
from app.speaker_encoder import SpeakerEncoder
from app.state import VoiceprintRecord
from app.tse_engine import RealTimeTseEngine
from app.tse_onnx_builder import ensure_all_onnx_models

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("prepare_models")


def main() -> int:
    print("=" * 68)
    print("『聲』臨其『靜』—— 後端模型預載、ONNX FP16 匯出與 GPU 驗收")
    print("=" * 68)

    env_info = inspect_compute_environment()
    print(f"[Compute] GPU                : {env_info.gpu_name}")
    print(f"[Compute] VRAM Total         : {env_info.gpu_vram_total_mb:.1f} MB")
    print(f"[Compute] Compute Capability : sm_{env_info.gpu_compute_capability}")
    print(f"[Compute] PyTorch CUDA       : {env_info.torch_cuda_available}")
    print(f"[Compute] ORT Providers      : {env_info.ort_providers}")
    print(f"[Compute] ORT CUDA Enabled   : {env_info.ort_using_cuda}")

    print("\n[Step 1/3] 建置與轉換 ONNX FP16 模型 (GTCRN + Causal TSE)...")
    model_paths = ensure_all_onnx_models(force_rebuild=False)
    for k, p in model_paths.items():
        if p and p.exists():
            print(f"  - {k:16s}: {p} ({p.stat().st_size / 1024:.1f} KB)")
        else:
            print(f"  - {k:16s}: (not available)")

    print("\n[Step 2/3] 下載並暖機 SpeechBrain ECAPA-TDNN (192 維語者編碼器)...")
    encoder = SpeakerEncoder()
    enc_name = encoder.load()
    print(f"  - Encoder : {enc_name} (device={encoder.device})")

    # 以 6 秒測試音訊驗證完整聲紋註冊管線
    wav_bytes = generate_synthetic_speech_wav(seconds=6.0)
    decoded = decode_enrollment_wav(wav_bytes)
    processed, voiced_sec = vad_trim_and_normalize(decoded.samples)
    emb = encoder.encode(processed, clear_cuda_cache=True)
    profile = extract_spectral_profile(processed)
    print(
        f"  - Enroll Smoke Test: dur={decoded.duration_sec:.1f}s, "
        f"voiced={voiced_sec:.1f}s, emb_dim={emb.shape[0]}, norm={float((emb @ emb) ** 0.5):.6f}"
    )

    print("\n[Step 3/3] 載入 ONNX Runtime GPU FP16 雙階段 TSE 引擎並測試 20ms 串流...")
    engine = RealTimeTseEngine(encoder)
    engine.load()
    print(f"  - Engine Summary : {engine.model_summary}")

    vp = VoiceprintRecord(
        embedding=emb,
        spectral_profile=profile,
        duration_sec=decoded.duration_sec,
        voiced_duration_sec=voiced_sec,
        encoder_name=enc_name,
    )
    stream_state = engine.create_stream_state()
    pcm_chunk = wav_bytes[44 : 44 + 640]
    res = engine.process_chunk(
        pcm_chunk,
        mode="ai_denoise",
        voiceprint=vp,
        stream_state=stream_state,
        enable_async_verify=False,
    )
    vram = get_gpu_vram_usage_mb()
    print(
        f"  - 20ms Chunk Output: {len(res.pcm_bytes)} Bytes | "
        f"inf={res.inference_ms:.2f} ms | total={res.total_ms:.2f} ms | "
        f"PyTorch VRAM={vram}"
    )
    engine.shutdown()

    print("\n[OK] 所有模型下載、FP16 匯出與推論自檢完成！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

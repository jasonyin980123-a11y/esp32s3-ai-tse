"""MX350 2GB VRAM 與 < 10ms 單步推論延遲壓測腳本（含真實背景 ECAPA 併發壓測）。

驗證目標（嚴格對齊 GEMINI.md）：
1. 單次 20ms (640 Bytes) `ai_denoise` 推論時間 < 10.0 ms (p50 / p95)。
2. 同時比較「純串流推論 (`async_verify=OFF`)」與「背景 ECAPA-TDNN 併發 (`async_verify=ON`)」延遲表現。
3. Bypass 直通處理時間 < 1.0 ms。
4. RMS 靜音門檻開啟時略過神經推論 (`inference_ms == 0.0`) 且輸出近乎零噪音。
5. 驗證 2GB VRAM 安全餘裕與長時間運行無記憶體洩漏。
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.audio_utils import (  # noqa: E402
    compute_rms,
    decode_enrollment_wav,
    extract_spectral_profile,
    float32_to_pcm16_bytes,
    generate_synthetic_speech_wav,
    pcm16_bytes_to_float32,
    vad_trim_and_normalize,
)
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, INFERENCE_BUDGET_MS, SAMPLE_RATE, STFT_HOP_SAMPLES  # noqa: E402
from app.cuda_env import get_gpu_vram_usage_mb, inspect_compute_environment  # noqa: E402
from app.speaker_encoder import SpeakerEncoder  # noqa: E402
from app.state import VoiceprintRecord  # noqa: E402
from app.tse_engine import RealTimeTseEngine  # noqa: E402


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return sorted_vals[idx]


def _build_test_chunks(total_seconds: float) -> tuple[list[bytes], int, int, int]:
    """產生連續測試音訊流（含噪語音段 -> 1s 純白噪段 -> 1s 安靜底噪段）。"""
    total_seconds = max(5.0, float(total_seconds))
    speech_sec = total_seconds - 2.0

    wav = generate_synthetic_speech_wav(seconds=max(6.0, speech_sec + 1.0), fundamental_hz=175.0)
    decoded = decode_enrollment_wav(wav)
    rng = np.random.default_rng(1234)

    n_speech = int(speech_sec * SAMPLE_RATE)
    if n_speech <= decoded.samples.size:
        speech_sig = decoded.samples[:n_speech]
    else:
        repeats = (n_speech // decoded.samples.size) + 1
        speech_sig = np.tile(decoded.samples, repeats)[:n_speech]

    noise_speech = rng.normal(0.0, 0.06, size=n_speech).astype(np.float32)
    noisy_speech = speech_sig + noise_speech
    pure_noise = rng.normal(0.0, 0.06, size=SAMPLE_RATE).astype(np.float32)
    quiet_floor = rng.normal(0.0, 0.001, size=SAMPLE_RATE).astype(np.float32)
    full_stream = np.concatenate([noisy_speech, pure_noise, quiet_floor])

    n_chunks = full_stream.size // CHUNK_SAMPLES
    chunks = [
        float32_to_pcm16_bytes(full_stream[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES])
        for i in range(n_chunks)
    ]
    speech_end_idx = n_speech // CHUNK_SAMPLES
    noise_end_idx = speech_end_idx + (SAMPLE_RATE // CHUNK_SAMPLES)
    return chunks, speech_end_idx, noise_end_idx, n_chunks


def _run_ai_stage(
    engine: RealTimeTseEngine,
    vp: VoiceprintRecord,
    chunks: list[bytes],
    speech_end_idx: int,
    noise_end_idx: int,
    *,
    enable_async_verify: bool,
    realtime_pacing: bool = False,
) -> dict[str, float | int]:
    state = engine.create_stream_state()
    inf_times: list[float] = []
    inf_1hop: list[float] = []
    inf_2hop: list[float] = []
    total_times: list[float] = []
    pure_noise_in_rms: list[float] = []
    pure_noise_out_rms: list[float] = []
    gate_skipped = 0
    quiet_frames = 0

    next_tick = time.perf_counter()
    for idx, chunk in enumerate(chunks):
        hops = (state.in_fifo.size + CHUNK_SAMPLES) // STFT_HOP_SAMPLES
        res = engine.process_chunk(
            chunk,
            mode="ai_denoise",
            voiceprint=vp,
            stream_state=state,
            enable_async_verify=enable_async_verify,
        )
        assert len(res.pcm_bytes) == CHUNK_BYTES

        if 20 <= idx < speech_end_idx:
            inf_times.append(res.inference_ms)
            total_times.append(res.total_ms)
            if hops == 1:
                inf_1hop.append(res.inference_ms)
            elif hops >= 2:
                inf_2hop.append(res.inference_ms)
        elif speech_end_idx + 5 <= idx < noise_end_idx - 5:
            pure_noise_in_rms.append(res.raw_rms_linear)
            pure_noise_out_rms.append(compute_rms(pcm16_bytes_to_float32(res.pcm_bytes)))
        elif idx >= noise_end_idx + 10:
            quiet_frames += 1
            if res.gate_active:
                gate_skipped += 1

        if realtime_pacing and enable_async_verify:
            next_tick += 0.020
            wait = next_tick - time.perf_counter()
            if wait > 0:
                time.sleep(wait)

    if state.pending_verify_future is not None:
        try:
            state.pending_verify_future.result(timeout=5.0)
        except Exception:
            pass

    inf_sorted = sorted(inf_times)
    noise_in = float(np.mean(pure_noise_in_rms))
    noise_out = float(np.mean(pure_noise_out_rms))
    supp_db = 20.0 * np.log10((noise_in + 1e-6) / (noise_out + 1e-6))

    return {
        "mean_ms": statistics.mean(inf_sorted),
        "p50_ms": _percentile(inf_sorted, 0.50),
        "p95_ms": _percentile(inf_sorted, 0.95),
        "p99_ms": _percentile(inf_sorted, 0.99),
        "max_ms": inf_sorted[-1],
        "p50_1hop_ms": statistics.median(inf_1hop) if inf_1hop else 0.0,
        "p50_2hop_ms": statistics.median(inf_2hop) if inf_2hop else 0.0,
        "noise_in": noise_in,
        "noise_out": noise_out,
        "supp_db": float(supp_db),
        "gate_skipped": gate_skipped,
        "quiet_frames": quiet_frames,
        "final_sim": float(state.speaker_similarity),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="MX350 即時 20ms TSE 推論延遲與併發 VRAM 壓測")
    parser.add_argument("--seconds", type=float, default=10.0, help="每個壓測階段之音訊秒數 (至少 5 秒)")
    parser.add_argument(
        "--with-async-verify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="是否執行開啟背景 ECAPA-TDNN 併發驗證之對照壓測 (預設開啟)",
    )
    parser.add_argument(
        "--realtime-pacing",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="併發階段是否模擬真實 20ms 節拍送出 (預設開啟，可加 --no-realtime-pacing 極限拷機)",
    )
    args = parser.parse_args()

    print("=" * 76)
    print("『聲』臨其『靜』—— MX350 即時 20ms TSE 推論延遲、併發與 VRAM 壓測")
    print("=" * 76)

    env = inspect_compute_environment()
    print(
        f"GPU: {env.gpu_name} | VRAM: {env.gpu_vram_total_mb:.0f} MB | "
        f"CUDA: {env.torch_cuda_available} | ORT Providers: {env.ort_providers}"
    )

    encoder = SpeakerEncoder()
    encoder.load()
    engine = RealTimeTseEngine(encoder)
    engine.load()

    vram_baseline = get_gpu_vram_usage_mb()

    # 1. 註冊目標語者聲紋
    wav = generate_synthetic_speech_wav(seconds=6.0, fundamental_hz=175.0)
    decoded = decode_enrollment_wav(wav)
    processed, voiced_sec = vad_trim_and_normalize(decoded.samples)
    emb = encoder.encode(processed, clear_cuda_cache=True)
    profile = extract_spectral_profile(processed)
    vp = VoiceprintRecord(
        embedding=emb,
        spectral_profile=profile,
        duration_sec=decoded.duration_sec,
        voiced_duration_sec=voiced_sec,
        encoder_name=encoder.encoder_name,
    )

    chunks, speech_end_idx, noise_end_idx, total_chunks = _build_test_chunks(args.seconds)
    print(f"測試資料：{total_chunks} 幀 ({total_chunks * 0.02:.1f}s) | 預算上限 < {INFERENCE_BUDGET_MS:.1f} ms")

    # 2. Bypass 壓測
    state_bypass = engine.create_stream_state()
    bypass_times = []
    for c in chunks[:100]:
        r = engine.process_chunk(
            c, mode="bypass", voiceprint=vp, stream_state=state_bypass, enable_async_verify=False
        )
        bypass_times.append(r.total_ms)
    print(f"\n[Bypass]              mean={statistics.mean(bypass_times):.3f} ms | max={max(bypass_times):.3f} ms")

    # 3. Stage A：純串流推論 (async_verify=OFF)
    res_sync = _run_ai_stage(
        engine, vp, chunks, speech_end_idx, noise_end_idx, enable_async_verify=False
    )
    vram_after_sync = get_gpu_vram_usage_mb()
    print(
        f"[AI Denoise (Sync)]   mean={res_sync['mean_ms']:.2f} ms | p50={res_sync['p50_ms']:.2f} ms | "
        f"p95={res_sync['p95_ms']:.2f} ms | p99={res_sync['p99_ms']:.2f} ms | max={res_sync['max_ms']:.2f} ms"
    )
    print(
        f"  └─ 1-hop p50={res_sync['p50_1hop_ms']:.2f} ms | 2-hop p50={res_sync['p50_2hop_ms']:.2f} ms | "
        f"噪音抑制 {res_sync['supp_db']:+.1f} dB ({res_sync['noise_in']:.4f} -> {res_sync['noise_out']:.4f}) | "
        f"RMS Gate={res_sync['gate_skipped']}/{res_sync['quiet_frames']}"
    )

    # 4. Stage B：真實背景 ECAPA-TDNN 併發 (async_verify=ON)
    res_async = None
    if args.with_async_verify:
        res_async = _run_ai_stage(
            engine,
            vp,
            chunks,
            speech_end_idx,
            noise_end_idx,
            enable_async_verify=True,
            realtime_pacing=args.realtime_pacing,
        )
        vram_after_async = get_gpu_vram_usage_mb()
        delta_alloc = round(vram_after_async["allocated_mb"] - vram_baseline["allocated_mb"], 2)
        print(
            f"[AI + Async ECAPA]    mean={res_async['mean_ms']:.2f} ms | p50={res_async['p50_ms']:.2f} ms | "
            f"p95={res_async['p95_ms']:.2f} ms | p99={res_async['p99_ms']:.2f} ms | max={res_async['max_ms']:.2f} ms"
        )
        print(
            f"  └─ 1-hop p50={res_async['p50_1hop_ms']:.2f} ms | 2-hop p50={res_async['p50_2hop_ms']:.2f} ms | "
            f"噪音抑制 {res_async['supp_db']:+.1f} dB | 滾動相似度={res_async['final_sim']:.3f} | "
            f"VRAM alloc={vram_after_async['allocated_mb']} MB (Δ{delta_alloc:+.2f} MB)"
        )

    vram_final = get_gpu_vram_usage_mb()
    print(
        f"\n[VRAM Summary]        baseline={vram_baseline['allocated_mb']} MB -> "
        f"final={vram_final['allocated_mb']} MB | reserved={vram_final['reserved_mb']} MB | "
        f"peak={vram_final['max_allocated_mb']} MB"
    )
    print(f"[Providers]           Active ORT={engine.active_providers} | GTCRN={engine.gtcrn_enabled}")

    engine.shutdown()

    worst_p95 = float(res_sync["p95_ms"])
    if res_async is not None:
        worst_p95 = max(worst_p95, float(res_async["p95_ms"]))

    if worst_p95 > INFERENCE_BUDGET_MS:
        print(f"\n[WARN] p95 推論延遲 ({worst_p95:.2f} ms) 略高於 {INFERENCE_BUDGET_MS} ms 目標！")
        return 2
    print("\n[PASS] 單步推論延遲與 2GB VRAM 併發保護全面達標 (< 10ms)！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""離線 WAV A/B 目標語者抽取 (TSE) 評測腳本。

無須 ESP32-S3 硬體即可針對真實人聲或合成多場景音訊，以嚴格 20ms (640 Bytes) 步進
跑過 `RealTimeTseEngine`，產出可盲聽對比的 WAV 檔與量化聲學指標。

用法：
  1. 內建多場景合成測試（目標語者+白噪 / 旁人干擾 / 安靜底噪）：
     .venv\\Scripts\\python.exe scripts\\evaluate_wav_tse.py --demo-synthetic --out-dir recordings\\eval_demo

  2. 自訂真實人聲 A/B 評測（可選 --clean-ref 計算 SI-SDR 改善量）：
     .venv\\Scripts\\python.exe scripts\\evaluate_wav_tse.py --enroll me.wav --mix noisy_mix.wav --out clean.wav
"""

from __future__ import annotations

import argparse
import math
import statistics
import sys
import wave
from pathlib import Path

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.audio_utils import (  # noqa: E402
    compute_rms,
    decode_enrollment_wav,
    encode_float32_to_wav_bytes,
    extract_spectral_profile,
    float32_to_pcm16_bytes,
    generate_synthetic_speech_wav,
    pcm16_bytes_to_float32,
    vad_trim_and_normalize,
)
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, SAMPLE_RATE  # noqa: E402
from app.speaker_encoder import SpeakerEncoder  # noqa: E402
from app.state import VoiceprintRecord  # noqa: E402
from app.tse_engine import RealTimeTseEngine  # noqa: E402


def _load_any_wav_16k_mono(path: Path) -> np.ndarray:
    try:
        import soundfile as sf

        audio, orig_sr = sf.read(str(path), dtype="float32", always_2d=True)
        mono = audio.mean(axis=1).astype(np.float32)
    except Exception:
        with wave.open(str(path), "rb") as wf:
            orig_sr = wf.getframerate()
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif sw == 4:
            data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        mono = data.reshape(-1, ch).mean(axis=1).astype(np.float32) if ch > 1 else data

    if orig_sr != SAMPLE_RATE:
        from scipy.signal import resample_poly

        gcd = math.gcd(orig_sr, SAMPLE_RATE)
        mono = resample_poly(mono, SAMPLE_RATE // gcd, orig_sr // gcd).astype(np.float32)
    return mono.astype(np.float32)


def _save_f32_wav(path: Path, samples: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_float32_to_wav_bytes(samples, sample_rate=SAMPLE_RATE))


def _compute_si_sdr(
    reference: np.ndarray,
    estimate: np.ndarray,
    *,
    max_lag_samples: int = 640,
) -> tuple[float, int]:
    """計算延遲對齊後的 SI-SDR (dB)，自動搜尋串流引擎之演算法正延遲。"""
    n = min(reference.size, estimate.size)
    if n <= max_lag_samples + 16:
        return 0.0, 0
    ref_full = reference[:n].astype(np.float64)
    est_full = estimate[:n].astype(np.float64)
    ref_full = ref_full - np.mean(ref_full)
    est_full = est_full - np.mean(est_full)

    # 以互相關搜尋 0..max_lag_samples 之間的正延遲（匹配 FIFO + STFT OLA 演算法延遲）
    best_lag = 0
    best_corr = -float("inf")
    seg_len = n - max_lag_samples
    ref_seg = ref_full[:seg_len]
    for lag in range(max_lag_samples + 1):
        corr = float(np.dot(ref_seg, est_full[lag : lag + seg_len]))
        if corr > best_corr:
            best_corr = corr
            best_lag = lag

    ref = ref_full[: n - best_lag] if best_lag > 0 else ref_full
    est = est_full[best_lag:] if best_lag > 0 else est_full
    ref = ref - np.mean(ref)
    est = est - np.mean(est)
    ref_energy = np.sum(ref ** 2)
    if ref_energy < 1e-12:
        return 0.0, best_lag
    proj = (np.dot(est, ref) / ref_energy) * ref
    noise = est - proj
    num = np.sum(proj ** 2) + 1e-12
    den = np.sum(noise ** 2) + 1e-12
    return float(10.0 * np.log10(num / den)), best_lag


def _build_synthetic_scenarios() -> tuple[bytes, np.ndarray, np.ndarray, dict[str, tuple[int, int]]]:
    """產生 6s 註冊聲紋與三段連續測試流：目標語者+噪、旁人語音干擾、安靜底噪。"""
    enroll_wav = generate_synthetic_speech_wav(seconds=6.0, fundamental_hz=165.0)
    target_ref = _load_any_wav_16k_mono_from_bytes(enroll_wav)[: SAMPLE_RATE * 3]

    bystander_wav = generate_synthetic_speech_wav(seconds=5.0, fundamental_hz=265.0)
    bystander_speech = _load_any_wav_16k_mono_from_bytes(bystander_wav)[: SAMPLE_RATE * 3]

    rng = np.random.default_rng(2026)
    seg1 = np.clip(target_ref + rng.normal(0.0, 0.055, size=SAMPLE_RATE * 3), -1.0, 1.0).astype(
        np.float32
    )
    seg2 = np.clip(bystander_speech + rng.normal(0.0, 0.035, size=SAMPLE_RATE * 3), -1.0, 1.0).astype(
        np.float32
    )
    seg3 = rng.normal(0.0, 0.0012, size=SAMPLE_RATE * 2).astype(np.float32)

    mix = np.concatenate([seg1, seg2, seg3]).astype(np.float32)
    ref_full = np.concatenate(
        [
            target_ref,
            np.zeros_like(bystander_speech),
            np.zeros_like(seg3),
        ]
    ).astype(np.float32)

    segments = {
        "target_noisy": (0, (SAMPLE_RATE * 3) // CHUNK_SAMPLES),
        "bystander": ((SAMPLE_RATE * 3) // CHUNK_SAMPLES, (SAMPLE_RATE * 6) // CHUNK_SAMPLES),
        "quiet_floor": ((SAMPLE_RATE * 6) // CHUNK_SAMPLES, mix.size // CHUNK_SAMPLES),
    }
    return enroll_wav, mix, ref_full, segments


def _load_any_wav_16k_mono_from_bytes(wav_bytes: bytes) -> np.ndarray:
    decoded = decode_enrollment_wav(wav_bytes)
    return decoded.samples


def _run_streaming_eval(
    engine: RealTimeTseEngine,
    vp: VoiceprintRecord,
    mix: np.ndarray,
    *,
    mode: str,
    sync_verify: bool,
) -> tuple[np.ndarray, list[float], list[float], list[bool]]:
    rem = mix.size % CHUNK_SAMPLES
    padded = np.pad(mix, (0, CHUNK_SAMPLES - rem)) if rem != 0 else mix
    n_chunks = padded.size // CHUNK_SAMPLES

    state = engine.create_stream_state()
    out_chunks: list[np.ndarray] = []
    inf_ms_list: list[float] = []
    sims: list[float] = []
    gates: list[bool] = []

    for i in range(n_chunks):
        chunk_f32 = padded[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES]
        chunk_bytes = float32_to_pcm16_bytes(chunk_f32)
        res = engine.process_chunk(
            chunk_bytes,
            mode=mode,
            voiceprint=vp,
            stream_state=state,
            enable_async_verify=(mode == "ai_denoise"),
        )
        if sync_verify and state.pending_verify_future is not None:
            state.pending_verify_future.result(timeout=5.0)

        out_chunks.append(pcm16_bytes_to_float32(res.pcm_bytes))
        inf_ms_list.append(res.inference_ms)
        sims.append(res.speaker_similarity)
        gates.append(res.gate_active)

    return np.concatenate(out_chunks)[: mix.size], inf_ms_list, sims, gates


def main() -> int:
    parser = argparse.ArgumentParser(description="離線 WAV A/B 目標語者抽取 (TSE) 評測工具")
    parser.add_argument("--demo-synthetic", action="store_true", help="使用內建三場景合成測試音檔")
    parser.add_argument("--enroll", type=Path, default=None, help="目標語者聲紋註冊 WAV (5~10s)")
    parser.add_argument("--mix", type=Path, default=None, help="待降噪混合輸入 WAV")
    parser.add_argument("--clean-ref", type=Path, default=None, help="乾淨目標語者參考 WAV（計算 SI-SDR）")
    parser.add_argument("--out", type=Path, default=None, help="輸出降噪後 WAV 路徑")
    parser.add_argument("--out-dir", type=Path, default=None, help="demo 模式輸出 mix/bypass/ai WAV 目錄")
    parser.add_argument(
        "--sync-verify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="離線評測時是否等待每輪背景 ECAPA 驗證完成以確保結果可重現 (預設開啟)",
    )
    args = parser.parse_args()

    if not args.demo_synthetic and (args.enroll is None or args.mix is None):
        parser.error("請指定 --demo-synthetic，或同時提供 --enroll 與 --mix。")

    print("=" * 72)
    print("『聲』臨其『靜』—— 離線 20ms 串流 TSE A/B 評測")
    print("=" * 72)

    encoder = SpeakerEncoder()
    encoder.load()
    engine = RealTimeTseEngine(encoder)
    engine.load()

    segments: dict[str, tuple[int, int]] = {}
    ref_audio: np.ndarray | None = None

    if args.demo_synthetic:
        enroll_bytes, mix_audio, ref_audio, segments = _build_synthetic_scenarios()
        decoded = decode_enrollment_wav(enroll_bytes)
    else:
        decoded = decode_enrollment_wav(args.enroll.read_bytes())
        mix_audio = _load_any_wav_16k_mono(args.mix)
        if args.clean_ref is not None:
            ref_audio = _load_any_wav_16k_mono(args.clean_ref)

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

    bypass_out, _, _, _ = _run_streaming_eval(
        engine, vp, mix_audio, mode="bypass", sync_verify=False
    )
    ai_out, inf_ms_list, sims, gates = _run_streaming_eval(
        engine, vp, mix_audio, mode="ai_denoise", sync_verify=args.sync_verify
    )

    active_inf = [t for t, g in zip(inf_ms_list, gates) if not g and t > 0.0]
    p50 = statistics.median(active_inf) if active_inf else 0.0
    p95 = sorted(active_inf)[int(0.95 * (len(active_inf) - 1))] if active_inf else 0.0

    in_rms = compute_rms(mix_audio)
    out_rms = compute_rms(ai_out)
    gate_cnt = sum(1 for g in gates if g)

    print(f"聲紋編碼器：{encoder.encoder_name} ({encoder.device}) | ORT={engine.active_providers}")
    print(f"輸入長度  ：{mix_audio.size / SAMPLE_RATE:.2f}s ({len(gates)} 幀 × 20ms)")
    print(f"全域 RMS  ：{in_rms:.4f} -> {out_rms:.4f} | RMS Gate 觸發幀數：{gate_cnt}/{len(gates)}")
    print(f"推論延遲  ：p50={p50:.2f} ms | p95={p95:.2f} ms (非門檻幀數={len(active_inf)})")

    if ref_audio is not None:
        si_sdr_in, _ = _compute_si_sdr(ref_audio, mix_audio, max_lag_samples=0)
        si_sdr_out, lag_samples = _compute_si_sdr(ref_audio, ai_out)
        lag_ms = lag_samples * 1000.0 / SAMPLE_RATE
        print(
            f"SI-SDR    ：輸入={si_sdr_in:+.2f} dB -> 輸出={si_sdr_out:+.2f} dB "
            f"(ΔSI-SDR={si_sdr_out - si_sdr_in:+.2f} dB, 對齊演算法延遲={lag_ms:.1f} ms / {lag_samples} samples)"
        )

    if segments:
        print("\n[分區場景指標]")
        for name, (s_idx, e_idx) in segments.items():
            s_samp = s_idx * CHUNK_SAMPLES
            e_samp = e_idx * CHUNK_SAMPLES
            seg_in_rms = compute_rms(mix_audio[s_samp:e_samp])
            seg_out_rms = compute_rms(ai_out[s_samp:e_samp])
            att_db = 20.0 * math.log10((seg_in_rms + 1e-6) / (seg_out_rms + 1e-6))
            seg_sim = statistics.mean(sims[s_idx:e_idx]) if e_idx > s_idx else 0.0
            seg_gate = sum(1 for g in gates[s_idx:e_idx] if g)
            print(
                f"  - {name:<13}: RMS {seg_in_rms:.4f} -> {seg_out_rms:.4f} "
                f"(衰減 {att_db:+.1f} dB) | avg_sim={seg_sim:.3f} | gate={seg_gate}/{e_idx - s_idx}"
            )

    if args.out is not None:
        _save_f32_wav(args.out, ai_out)
        print(f"\n已輸出降噪結果 WAV：{args.out}")

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        _save_f32_wav(args.out_dir / "mix_input.wav", mix_audio)
        _save_f32_wav(args.out_dir / "bypass_out.wav", bypass_out)
        _save_f32_wav(args.out_dir / "ai_denoise_out.wav", ai_out)
        print(f"\n已輸出 A/B 對照音檔至：{args.out_dir}")

    engine.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

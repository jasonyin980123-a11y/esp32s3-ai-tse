"""單元測試：ONNX FP16 即時 TSE 引擎 (RMS 靜音門檻、80ms 視窗 OLA、噪音抑制與旁人衰減)。"""

from __future__ import annotations

import numpy as np
import pytest

from app.audio_utils import (
    compute_rms,
    decode_enrollment_wav,
    extract_spectral_profile,
    float32_to_pcm16_bytes,
    generate_synthetic_speech_wav,
    pcm16_bytes_to_float32,
    vad_trim_and_normalize,
)
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, EMBEDDING_DIM, SAMPLE_RATE
from app.speaker_encoder import SpeakerEncoder
from app.state import VoiceprintRecord
from app.tse_engine import RealTimeTseEngine


@pytest.fixture(scope="module")
def tse_bundle() -> tuple[SpeakerEncoder, RealTimeTseEngine, VoiceprintRecord, np.ndarray]:
    encoder = SpeakerEncoder()
    encoder.load()
    engine = RealTimeTseEngine(encoder)
    engine.load()

    wav_bytes = generate_synthetic_speech_wav(seconds=6.0, fundamental_hz=170.0)
    decoded = decode_enrollment_wav(wav_bytes)
    processed, voiced_sec = vad_trim_and_normalize(decoded.samples)
    emb = encoder.encode(processed, clear_cuda_cache=True)
    profile = extract_spectral_profile(processed)

    assert emb.shape == (EMBEDDING_DIM,)
    assert abs(float(np.linalg.norm(emb)) - 1.0) < 1e-4

    vp = VoiceprintRecord(
        embedding=emb,
        spectral_profile=profile,
        duration_sec=decoded.duration_sec,
        voiced_duration_sec=voiced_sec,
        encoder_name=encoder.encoder_name,
    )
    yield encoder, engine, vp, decoded.samples
    engine.shutdown()


def test_bypass_is_bit_exact(tse_bundle) -> None:
    _, engine, vp, samples = tse_bundle
    state = engine.create_stream_state()
    chunk = float32_to_pcm16_bytes(samples[:CHUNK_SAMPLES])
    res = engine.process_chunk(
        chunk, mode="bypass", voiceprint=vp, stream_state=state, enable_async_verify=False
    )
    assert res.pcm_bytes == chunk
    assert res.inference_ms == 0.0
    assert res.delta_snr_db == 0.0


def test_rms_silence_gate_skips_inference(tse_bundle) -> None:
    _, engine, vp, _ = tse_bundle
    state = engine.create_stream_state()
    quiet = float32_to_pcm16_bytes(np.zeros(CHUNK_SAMPLES, dtype=np.float32))

    # 跑過尾音保護幀後應穩定觸發靜音門檻並略過神經推論
    last = None
    for _ in range(10):
        last = engine.process_chunk(
            quiet, mode="ai_denoise", voiceprint=vp, stream_state=state, enable_async_verify=False
        )
        assert len(last.pcm_bytes) == CHUNK_BYTES

    assert last is not None
    assert last.gate_active is True
    assert last.inference_ms == 0.0
    assert compute_rms(pcm16_bytes_to_float32(last.pcm_bytes)) < 1e-3


def test_ai_denoise_maintains_640b_alignment_and_suppresses_noise(tse_bundle) -> None:
    _, engine, vp, _ = tse_bundle
    state = engine.create_stream_state()
    rng = np.random.default_rng(42)
    noise = rng.normal(0.0, 0.07, size=SAMPLE_RATE).astype(np.float32)

    out_chunks = []
    inf_times = []
    for i in range(50):  # 50 * 20ms = 1.0s
        c = float32_to_pcm16_bytes(noise[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES])
        res = engine.process_chunk(
            c, mode="ai_denoise", voiceprint=vp, stream_state=state, enable_async_verify=False
        )
        assert len(res.pcm_bytes) == CHUNK_BYTES
        out_chunks.append(pcm16_bytes_to_float32(res.pcm_bytes))
        if i >= 10:
            inf_times.append(res.inference_ms)

    # 若預訓練 GTCRN 已啟用，純背景白噪輸出 RMS 應顯著低於輸入 RMS
    if engine.gtcrn_enabled:
        in_rms = compute_rms(noise[SAMPLE_RATE // 2 :])
        out_rms = compute_rms(np.concatenate(out_chunks[25:]))
        assert out_rms < in_rms * 0.65

    # 中位數單步推論時間應符合 < 10ms 預算（保留測試機器排程微小抖動容限 12ms）
    assert float(np.median(inf_times)) < 12.0


def test_bystander_gate_attenuates_non_target_speech(tse_bundle) -> None:
    _, engine, vp, samples = tse_bundle

    # 情境 1：目標語者閘門全開 (speaker_gate = 1.0)
    st_target = engine.create_stream_state()
    st_target.speaker_gate = 1.0
    target_outs = []
    for i in range(25):
        c = float32_to_pcm16_bytes(samples[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES])
        r = engine.process_chunk(
            c, mode="ai_denoise", voiceprint=vp, stream_state=st_target, enable_async_verify=False
        )
        target_outs.append(pcm16_bytes_to_float32(r.pcm_bytes))

    # 情境 2：旁人語音低相似度閘門 (speaker_gate = 0.05)
    st_bystander = engine.create_stream_state()
    st_bystander.speaker_gate = 0.05
    bystander_outs = []
    for i in range(25):
        c = float32_to_pcm16_bytes(samples[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES])
        r = engine.process_chunk(
            c, mode="ai_denoise", voiceprint=vp, stream_state=st_bystander, enable_async_verify=False
        )
        bystander_outs.append(pcm16_bytes_to_float32(r.pcm_bytes))

    rms_target = compute_rms(np.concatenate(target_outs[8:]))
    rms_bystander = compute_rms(np.concatenate(bystander_outs[8:]))
    assert rms_bystander < rms_target * 0.35


def test_strict_gate_mutes_below_low_and_does_not_snap_early(tse_bundle) -> None:
    _, engine, vp, samples = tse_bundle

    def _run_with_gate(gate_val: float) -> np.ndarray:
        st = engine.create_stream_state()
        st.speaker_gate = gate_val
        outs = []
        for i in range(25):
            c = float32_to_pcm16_bytes(samples[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES])
            r = engine.process_chunk(
                c,
                mode="ai_denoise",
                voiceprint=vp,
                stream_state=st,
                enable_async_verify=False,
            )
            outs.append(pcm16_bytes_to_float32(r.pcm_bytes))
        return np.concatenate(outs[8:])

    out_zero = _run_with_gate(0.0)
    rms_zero = compute_rms(out_zero)
    rms_partial = compute_rms(_run_with_gate(0.20))
    rms_full = compute_rms(_run_with_gate(1.0))

    assert np.all(out_zero == 0.0)
    assert rms_zero <= 1e-6
    assert rms_full > 0.01
    assert rms_partial < rms_full * 0.45

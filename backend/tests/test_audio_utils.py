"""單元測試：統一音訊契約 (16kHz/16-bit/Mono/640B)、WAV 驗證、VAD 與正規化。"""

from __future__ import annotations

import numpy as np
import pytest

from app.audio_utils import (
    AudioValidationError,
    compute_rms,
    decode_enrollment_wav,
    encode_float32_to_wav_bytes,
    extract_spectral_profile,
    float32_to_pcm16_bytes,
    generate_synthetic_speech_wav,
    pcm16_bytes_to_float32,
    split_pcm_into_chunks,
    vad_trim_and_normalize,
)
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, SAMPLE_RATE, STFT_FREQ_BINS


def test_pcm16_roundtrip_640_bytes() -> None:
    t = np.linspace(0.0, 0.02, CHUNK_SAMPLES, endpoint=False, dtype=np.float32)
    wave = (0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    raw = float32_to_pcm16_bytes(wave)
    assert len(raw) == CHUNK_BYTES
    restored = pcm16_bytes_to_float32(raw)
    assert restored.shape == (CHUNK_SAMPLES,)
    assert np.max(np.abs(restored - wave)) < 1e-3


def test_decode_valid_6s_synthetic_wav() -> None:
    wav_bytes = generate_synthetic_speech_wav(seconds=6.0)
    decoded = decode_enrollment_wav(wav_bytes)
    assert decoded.sample_rate == SAMPLE_RATE
    assert decoded.original_channels == 1
    assert 5.9 <= decoded.duration_sec <= 6.1
    assert not decoded.resampled


def test_decode_rejects_short_and_corrupt_wav() -> None:
    short_wav = generate_synthetic_speech_wav(seconds=2.0)
    with pytest.raises(AudioValidationError):
        decode_enrollment_wav(short_wav)

    with pytest.raises(AudioValidationError):
        decode_enrollment_wav(b"NOT_A_WAV_FILE_HEADER_1234567890" * 4)

    silent = np.zeros(SAMPLE_RATE * 6, dtype=np.float32)
    silent_wav = encode_float32_to_wav_bytes(silent)
    with pytest.raises(AudioValidationError):
        decode_enrollment_wav(silent_wav)


def test_vad_trim_removes_leading_and_trailing_silence() -> None:
    speech_wav = generate_synthetic_speech_wav(seconds=5.0)
    speech = decode_enrollment_wav(speech_wav).samples
    padded = np.concatenate(
        [
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
            speech,
            np.zeros(SAMPLE_RATE * 2, dtype=np.float32),
        ]
    )
    processed, voiced_sec = vad_trim_and_normalize(padded)
    # 原始 9 秒，去除前後各 2 秒靜音後應明顯短於 7.5 秒且保有有效語音
    assert 3.0 <= voiced_sec <= 7.5
    assert 0.05 <= compute_rms(processed) <= 0.25
    assert float(np.max(np.abs(processed))) <= 0.96


def test_extract_spectral_profile_shape_and_bounds() -> None:
    wav = generate_synthetic_speech_wav(seconds=5.0)
    samples = decode_enrollment_wav(wav).samples
    profile = extract_spectral_profile(samples)
    assert profile.shape == (STFT_FREQ_BINS,)
    assert float(np.min(profile)) >= 0.14
    assert float(np.max(profile)) <= 1.01


def test_split_pcm_into_chunks() -> None:
    one = b"\x01\x02" * 320
    assert split_pcm_into_chunks(one) == [one]

    two = one + one
    parts = split_pcm_into_chunks(two)
    assert len(parts) == 2
    assert all(len(p) == CHUNK_BYTES for p in parts)

    short = b"\x01\x02" * 10
    padded = split_pcm_into_chunks(short)
    assert len(padded) == 1 and len(padded[0]) == CHUNK_BYTES

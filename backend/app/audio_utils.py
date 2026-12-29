"""音訊解析、規格驗收、VAD 靜音裁切與音量正規化工具。

嚴格對齊統一音訊契約：16000 Hz / 16-bit Signed PCM (Little-Endian) / Mono。
"""

from __future__ import annotations

import io
import math
import struct
import wave
from dataclasses import dataclass

import numpy as np

from .config import (
    BITS_PER_SAMPLE,
    CHUNK_BYTES,
    CHUNK_SAMPLES,
    MAX_ENROLL_SECONDS,
    MIN_ENROLL_SECONDS,
    MIN_VOICED_SECONDS,
    NUM_CHANNELS,
    SAMPLE_RATE,
    STFT_FREQ_BINS,
    STFT_HOP_SAMPLES,
    STFT_N_FFT,
)


@dataclass(frozen=True)
class DecodedAudio:
    samples: np.ndarray  # float32, shape (N,), range [-1.0, 1.0], 16kHz Mono
    sample_rate: int
    original_sample_rate: int
    original_channels: int
    original_bits_per_sample: int
    duration_sec: float
    resampled: bool


class AudioValidationError(ValueError):
    """音訊格式、長度或音量不符合聲紋註冊契約。"""


def pcm16_bytes_to_float32(pcm_bytes: bytes) -> np.ndarray:
    """將 Little-Endian 16-bit Signed PCM 位元組轉為 [-1.0, 1.0] float32 陣列。"""
    if len(pcm_bytes) % 2 != 0:
        pcm_bytes = pcm_bytes[:-1]
    if not pcm_bytes:
        return np.zeros(0, dtype=np.float32)
    int16_arr = np.frombuffer(pcm_bytes, dtype="<i2")
    return (int16_arr.astype(np.float32) / 32768.0).copy()


def float32_to_pcm16_bytes(samples: np.ndarray) -> bytes:
    """將 [-1.0, 1.0] float32 陣列安全飽和夾限並轉為 Little-Endian int16 位元組。"""
    clipped = np.clip(samples, -1.0, 1.0)
    scaled = np.round(clipped * 32767.0).astype("<i2")
    return scaled.tobytes()


def encode_float32_to_wav_bytes(
    samples: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """將單聲道 float32 音訊編碼為標準 16-bit PCM RIFF/WAVE 位元組（供測試與除錯用）。"""
    pcm_bytes = float32_to_pcm16_bytes(samples)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(NUM_CHANNELS)
        wf.setsampwidth(BITS_PER_SAMPLE // 8)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _parse_wav_fallback(wav_bytes: bytes) -> tuple[np.ndarray, int, int, int]:
    """輕量級 RIFF/WAVE 解析器（避免 soundfile 缺編解碼器時失敗）。"""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            sr = wf.getframerate()
            n_frames = wf.getnframes()
            raw = wf.readframes(n_frames)
    except wave.Error as exc:
        raise AudioValidationError(f"無法解析 WAV 檔案標頭：{exc}") from exc

    if sampwidth == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    elif sampwidth == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise AudioValidationError(f"不支援的取樣位元深度：{sampwidth * 8}-bit")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)

    return data.astype(np.float32), sr, channels, sampwidth * 8


def decode_enrollment_wav(wav_bytes: bytes) -> DecodedAudio:
    """驗證並解碼上傳之聲紋 WAV 檔案，回傳 16kHz 單聲道 float32 音訊。"""
    if not wav_bytes or len(wav_bytes) < 44:
        raise AudioValidationError("音訊檔案過小（小於 44 Bytes），非有效 WAV 檔案。")

    if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise AudioValidationError("檔案格式錯誤：請上傳標準 RIFF/WAVE (.wav) 音訊檔。")

    # 優先使用 soundfile（支援 PCM16/PCM24/Float32 WAV），失敗則退回標準 wave 模組
    orig_bits = BITS_PER_SAMPLE
    try:
        import soundfile as sf

        with sf.SoundFile(io.BytesIO(wav_bytes)) as f:
            orig_sr = int(f.samplerate)
            orig_ch = int(f.channels)
            subtype = (f.subtype or "").upper()
            if "PCM_16" in subtype:
                orig_bits = 16
            elif "PCM_24" in subtype:
                orig_bits = 24
            elif "PCM_32" in subtype or "FLOAT" in subtype:
                orig_bits = 32
            elif "PCM_U8" in subtype:
                orig_bits = 8
            audio = f.read(dtype="float32", always_2d=True)
            mono = audio.mean(axis=1).astype(np.float32)
    except Exception:
        mono, orig_sr, orig_ch, orig_bits = _parse_wav_fallback(wav_bytes)

    if orig_sr <= 0 or mono.size == 0:
        raise AudioValidationError("音訊內容為空，請重新錄製 5～10 秒語音。")

    duration_sec = float(mono.size) / float(orig_sr)
    if duration_sec < MIN_ENROLL_SECONDS:
        raise AudioValidationError(
            f"錄音長度僅 {duration_sec:.1f} 秒，請至少錄滿 5 秒以確保聲紋品質。"
        )
    if duration_sec > MAX_ENROLL_SECONDS:
        raise AudioValidationError(
            f"錄音長度達 {duration_sec:.1f} 秒，請控制在 5～10 秒以內。"
        )

    resampled = False
    if orig_sr != SAMPLE_RATE:
        resampled = True
        try:
            import librosa

            mono = librosa.resample(mono, orig_sr=orig_sr, target_sr=SAMPLE_RATE).astype(
                np.float32
            )
        except Exception:
            from scipy.signal import resample_poly

            gcd = math.gcd(orig_sr, SAMPLE_RATE)
            mono = resample_poly(mono, SAMPLE_RATE // gcd, orig_sr // gcd).astype(
                np.float32
            )

    # 移除極端 NaN / Inf 並做直流偏移去除 (DC Removal)
    mono = np.nan_to_num(mono, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    mono = mono - float(np.mean(mono))

    overall_rms = compute_rms(mono)
    if overall_rms < 1e-4:
        raise AudioValidationError("偵測到全靜音或音量過低，請靠近麥克風重新朗讀錄製。")

    return DecodedAudio(
        samples=mono,
        sample_rate=SAMPLE_RATE,
        original_sample_rate=orig_sr,
        original_channels=orig_ch,
        original_bits_per_sample=orig_bits,
        duration_sec=float(mono.size) / float(SAMPLE_RATE),
        resampled=resampled,
    )


def compute_rms(samples: np.ndarray) -> float:
    """計算 float32 訊號的均方根能量 (RMS)。"""
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)) + 1e-12))


def scale_rms_for_display(linear_rms: float) -> float:
    """將線性 PCM RMS 映射至 Flutter 雙軌波形儀表板易讀範圍 [0.0, 1.0]。"""
    if linear_rms <= 1e-5:
        return 0.0
    # 一般正常人聲 RMS 約 0.05 ~ 0.30；放大 2.6 倍並以柔和壓縮確保大聲不貼頂
    scaled = linear_rms * 2.6
    if scaled > 0.75:
        scaled = 0.75 + 0.25 * math.tanh((scaled - 0.75) * 2.0)
    return float(min(1.0, max(0.0, scaled)))


def vad_trim_and_normalize(
    samples: np.ndarray,
    sample_rate: int = SAMPLE_RATE,
    frame_ms: int = 20,
    target_rms_dbfs: float = -20.0,
) -> tuple[np.ndarray, float]:
    """聲紋註冊前處理：能量自適應 VAD 靜音裁切 ＋ 目標 RMS/Peak 音量正規化。

    回傳 `(processed_samples, voiced_duration_sec)`。
    """
    frame_len = max(1, int(sample_rate * frame_ms / 1000))
    n_frames = len(samples) // frame_len
    if n_frames == 0:
        return normalize_volume(samples, target_rms_dbfs=target_rms_dbfs), float(
            len(samples)
        ) / float(sample_rate)

    trimmed_len = n_frames * frame_len
    frames = samples[:trimmed_len].reshape(n_frames, frame_len)
    frame_rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)

    # 自適應門檻：取第 20 百分位當底噪、第 90 百分位當語音峰值，避免誤裁輕聲語句或合成測試音
    noise_floor = float(np.percentile(frame_rms, 20))
    speech_peak = float(np.percentile(frame_rms, 90))
    adaptive_thresh = max(
        0.005,
        min(noise_floor * 2.0 + 0.003, speech_peak * 0.22),
    )

    active = frame_rms >= adaptive_thresh

    # 形態學擴張（前後各保留 3 幀 = 60ms 氣音與尾音，避免字首字尾被截斷）
    pad_frames = 3
    if np.any(active):
        kernel = np.ones(pad_frames * 2 + 1, dtype=np.int32)
        dilated = np.convolve(active.astype(np.int32), kernel, mode="same") > 0
        voiced = frames[dilated].reshape(-1).astype(np.float32)
    else:
        voiced = samples.astype(np.float32)

    voiced_sec = float(voiced.size) / float(sample_rate)
    if voiced_sec < MIN_VOICED_SECONDS:
        # 若環境底噪高導致自適應裁切過嚴，退回使用原音訊做去頭尾裁切，確保不遺失有效語音
        voiced = samples.astype(np.float32)
        voiced_sec = float(voiced.size) / float(sample_rate)

    normalized = normalize_volume(voiced, target_rms_dbfs=target_rms_dbfs)
    return normalized, voiced_sec


def normalize_volume(
    samples: np.ndarray,
    target_rms_dbfs: float = -20.0,
    peak_limit: float = 0.95,
) -> np.ndarray:
    """將音訊 RMS 正規化至目標 dBFS，並做軟性峰值保護避免削波失真。"""
    if samples.size == 0:
        return samples.astype(np.float32)

    rms = compute_rms(samples)
    if rms < 1e-6:
        return samples.astype(np.float32)

    target_rms = 10.0 ** (target_rms_dbfs / 20.0)
    gain = min(target_rms / rms, 12.0)  # 限制最大增益避免純底噪過度放大
    out = (samples * gain).astype(np.float32)

    peak = float(np.max(np.abs(out)))
    if peak > peak_limit:
        out = (out * (peak_limit / peak)).astype(np.float32)

    return out


def extract_spectral_profile(samples: np.ndarray) -> np.ndarray:
    """從註冊語音抽取 257 維目標語者頻譜包絡先驗（供即時 TSE 因果遮罩輔助加權）。"""
    if samples.size < STFT_N_FFT:
        return np.ones(STFT_FREQ_BINS, dtype=np.float32)

    window = np.sqrt(np.hanning(STFT_N_FFT).astype(np.float32) + 1e-8)
    n_hops = max(1, (samples.size - STFT_N_FFT) // STFT_HOP_SAMPLES + 1)
    mags = np.empty((n_hops, STFT_FREQ_BINS), dtype=np.float32)

    for i in range(n_hops):
        start = i * STFT_HOP_SAMPLES
        frame = samples[start : start + STFT_N_FFT] * window
        spec = np.fft.rfft(frame, n=STFT_N_FFT)
        mags[i] = np.abs(spec).astype(np.float32)

    # 對數壓縮後的平均頻譜包絡正規化至 [0.15, 1.0]
    log_profile = np.mean(np.log1p(mags * 4.0), axis=0)
    max_val = float(np.max(log_profile)) + 1e-6
    norm_profile = np.clip(log_profile / max_val, 0.15, 1.0).astype(np.float32)
    return norm_profile


def split_pcm_into_chunks(pcm_bytes: bytes) -> list[bytes]:
    """將收到的二進位封包安全切分為標準 640 Bytes (20ms) 片段。"""
    if len(pcm_bytes) == CHUNK_BYTES:
        return [pcm_bytes]
    if len(pcm_bytes) < CHUNK_BYTES:
        # 補零對齊至 640 Bytes（防呆處理不完整尾包）
        return [pcm_bytes.ljust(CHUNK_BYTES, b"\x00")]
    chunks: list[bytes] = []
    for offset in range(0, len(pcm_bytes), CHUNK_BYTES):
        part = pcm_bytes[offset : offset + CHUNK_BYTES]
        if len(part) < CHUNK_BYTES:
            part = part.ljust(CHUNK_BYTES, b"\x00")
        chunks.append(part)
    return chunks


def generate_synthetic_speech_wav(
    seconds: float = 6.0,
    fundamental_hz: float = 165.0,
    sample_rate: int = SAMPLE_RATE,
) -> bytes:
    """產生近似語音共振峰與音節起伏的 16kHz 單聲道測試 WAV（對齊 Flutter 測試聲紋）。"""
    n_samples = int(seconds * sample_rate)
    t = np.arange(n_samples, dtype=np.float64) / float(sample_rate)

    # 模擬音節停頓包絡 + 基頻微抖動 + 三組泛音共振峰
    syllable_env = 0.25 + 0.75 * np.maximum(0.0, np.sin(2.0 * np.pi * 2.2 * t))
    f0 = fundamental_hz * (1.0 + 0.08 * np.sin(2.0 * np.pi * 0.7 * t))
    phase = 2.0 * np.pi * np.cumsum(f0) / float(sample_rate)

    sig = (
        0.48 * np.sin(phase)
        + 0.28 * np.sin(2.0 * phase + 0.3)
        + 0.16 * np.sin(3.0 * phase + 0.8)
        + 0.08 * np.sin(5.0 * phase + 1.4)
    )
    wave_f32 = (0.35 * syllable_env * sig).astype(np.float32)
    return encode_float32_to_wav_bytes(wave_f32, sample_rate=sample_rate)


def validate_chunk_samples_count(samples: np.ndarray) -> bool:
    return samples.ndim == 1 and samples.shape[0] == CHUNK_SAMPLES


def inspect_wav_header_quick(wav_bytes: bytes) -> dict[str, int]:
    """快速解析標準 RIFF/WAVE 標頭欄位供除錯日誌使用。"""
    if len(wav_bytes) < 44 or wav_bytes[:4] != b"RIFF":
        return {}
    audio_format, num_ch, sr, _byte_rate, _block_align, bits = struct.unpack_from(
        "<HHIIHH", wav_bytes, 20
    )
    return {
        "audio_format": audio_format,
        "channels": num_ch,
        "sample_rate": sr,
        "bits_per_sample": bits,
    }

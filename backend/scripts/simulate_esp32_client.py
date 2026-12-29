"""模擬 ESP32-S3 雙核心音訊串流節點 (`esp32s3_tse_node`)。

在尚未接上 ESP32-S3 硬體時，以嚴格 20ms (640 Bytes) 節奏持續透過
`WS /ws/v1/esp32` 雙向串流含噪模擬語音或真實 WAV 檔案，支援：
1. 內建合成語音＋噪音串流（預設 `--seconds 30`）
2. 自訂 WAV 檔案串流（`--wav-in input.wav`）並錄下後端回傳音訊（`--wav-out output.wav`）
3. 人工注入 Wi-Fi 封包抖動（`--jitter-ms 15`）
4. 自動兼容後端主動推播之 `{"type": "ack", ...}` 文字狀態幀

用法：
  .venv\\Scripts\\python.exe scripts\\simulate_esp32_client.py --host 127.0.0.1:8000 --seconds 30
  .venv\\Scripts\\python.exe scripts\\simulate_esp32_client.py --wav-in mix.wav --wav-out clean.wav
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import sys
import time
import wave
from pathlib import Path

import numpy as np
import websockets

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.audio_utils import float32_to_pcm16_bytes  # noqa: E402
from app.config import CHUNK_BYTES, CHUNK_SAMPLES, SAMPLE_RATE  # noqa: E402


def load_wav_as_pcm_chunks(wav_path: Path) -> list[bytes]:
    """讀取任意長度的 WAV 檔案，轉為 16kHz / 16-bit LE / Mono 並切分為 640B 封包。"""
    try:
        import soundfile as sf

        audio, orig_sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        mono = audio.mean(axis=1).astype(np.float32)
    except Exception:
        with wave.open(str(wav_path), "rb") as wf:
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

    rem = mono.size % CHUNK_SAMPLES
    if rem != 0:
        mono = np.pad(mono, (0, CHUNK_SAMPLES - rem), mode="constant")

    pcm_bytes = float32_to_pcm16_bytes(mono)
    return [
        pcm_bytes[i : i + CHUNK_BYTES]
        for i in range(0, len(pcm_bytes), CHUNK_BYTES)
    ]


def save_pcm_chunks_to_wav(chunks: list[bytes], wav_out: Path) -> None:
    wav_out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(wav_out), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(b"".join(chunks))


def build_demo_pcm_chunks(total_seconds: float) -> list[bytes]:
    n_samples = int(total_seconds * SAMPLE_RATE)
    t = np.arange(n_samples, dtype=np.float64) / float(SAMPLE_RATE)
    rng = np.random.default_rng(7)

    # 週期性講話（約每 3 秒一段話）＋ 持續背景白噪音
    phrase_gate = (np.sin(2.0 * np.pi * t / 3.2) > -0.15).astype(np.float64)
    syllable = 0.35 + 0.65 * np.abs(np.sin(2.0 * np.pi * 2.6 * t))
    f0 = 165.0 * (1.0 + 0.08 * np.sin(2.0 * np.pi * 0.7 * t))
    phase = 2.0 * np.pi * np.cumsum(f0) / float(SAMPLE_RATE)
    voice = 0.28 * phrase_gate * syllable * (
        0.5 * np.sin(phase) + 0.3 * np.sin(2 * phase) + 0.2 * np.sin(3 * phase)
    )
    bg_noise = rng.normal(0.0, 0.045, size=n_samples)
    sig = np.clip(voice + bg_noise, -1.0, 1.0)
    pcm16 = np.round(sig * 32767.0).astype("<i2")

    n_chunks = len(pcm16) // CHUNK_SAMPLES
    return [
        pcm16[i * CHUNK_SAMPLES : (i + 1) * CHUNK_SAMPLES].tobytes()
        for i in range(n_chunks)
    ]


async def run_client(
    host: str,
    seconds: float,
    *,
    wav_in: Path | None = None,
    wav_out: Path | None = None,
    jitter_ms: float = 0.0,
) -> None:
    uri = f"ws://{host}/ws/v1/esp32"
    if wav_in is not None:
        chunks = load_wav_as_pcm_chunks(wav_in)
        source_desc = f"WAV 檔案 '{wav_in}' ({len(chunks) * 0.02:.2f}s)"
    else:
        chunks = build_demo_pcm_chunks(seconds)
        source_desc = f"合成模擬語音 ({seconds:.1f}s)"

    print(f"[SIM-ESP32] 來源={source_desc} | 連線至 {uri} ({len(chunks)} 幀 × 640B, jitter={jitter_ms:.1f}ms)...")

    rtts: list[float] = []
    received_chunks: list[bytes] = []
    rng = random.Random(42)

    async with websockets.connect(uri, max_size=None) as ws:
        print("[SIM-ESP32] 已連線！開始每 20ms 雙向收發 640 Bytes PCM...")
        next_deadline = time.perf_counter()

        for idx, chunk in enumerate(chunks):
            if jitter_ms > 0.0:
                await asyncio.sleep(rng.uniform(0.0, jitter_ms / 1000.0))

            t0 = time.perf_counter()
            await ws.send(chunk)

            # 略過伺服器主動推播的 JSON ack 文字幀，持續等待對應的 640B 音訊封包
            while True:
                reply = await ws.recv()
                if isinstance(reply, str):
                    try:
                        ack = json.loads(reply)
                        print(f"[SIM-ESP32] 收到模式推播 ack -> mode={ack.get('mode')}, enrolled={ack.get('enrolled')}")
                    except json.JSONDecodeError:
                        pass
                    continue
                break

            rtt_ms = (time.perf_counter() - t0) * 1000.0
            rtts.append(rtt_ms)

            if not isinstance(reply, (bytes, bytearray)) or len(reply) != CHUNK_BYTES:
                print(f"[WARN] 第 {idx} 幀回傳長度異常：{len(reply)} Bytes")
            elif wav_out is not None:
                received_chunks.append(bytes(reply))

            if (idx + 1) % 50 == 0:
                recent = rtts[-50:]
                print(
                    f"[SIM-ESP32] 已串流 {(idx + 1) * 0.02:5.1f}s | "
                    f"最近 1s RTT avg={sum(recent)/len(recent):.2f} ms, max={max(recent):.2f} ms"
                )

            next_deadline += 0.020
            sleep_sec = next_deadline - time.perf_counter()
            if sleep_sec > 0:
                await asyncio.sleep(sleep_sec)

    if wav_out is not None and received_chunks:
        save_pcm_chunks_to_wav(received_chunks, wav_out)
        print(f"[SIM-ESP32] 已儲存回傳音訊至：{wav_out} ({len(received_chunks)} 幀)")

    print(
        f"[SIM-ESP32] 完成！共 {len(rtts)} 幀 | "
        f"總平均 RTT={sum(rtts)/len(rtts):.2f} ms | 最大 RTT={max(rtts):.2f} ms"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="ESP32-S3 20ms/640B WebSocket 模擬客戶端")
    parser.add_argument("--host", default="127.0.0.1:8000", help="FastAPI 位址 (host:port)")
    parser.add_argument("--seconds", type=float, default=30.0, help="模擬串流秒數（未使用 --wav-in 時生效）")
    parser.add_argument("--wav-in", type=Path, default=None, help="輸入 WAV 檔案路徑（自動轉 16kHz Mono）")
    parser.add_argument("--wav-out", type=Path, default=None, help="輸出伺服器回傳音訊之 WAV 路徑")
    parser.add_argument("--jitter-ms", type=float, default=0.0, help="人工注入之 Wi-Fi 最大抖動 (ms)")
    args = parser.parse_args()
    asyncio.run(
        run_client(
            args.host,
            args.seconds,
            wav_in=args.wav_in,
            wav_out=args.wav_out,
            jitter_ms=args.jitter_ms,
        )
    )


if __name__ == "__main__":
    main()

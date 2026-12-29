"""執行緒安全的雙軌 WAV 診斷錄音器 (Debug Audio Tap)。

專供 ESP32-S3 或模擬器串流聯調期間，即時同步側錄 `WS /ws/v1/esp32` 之：
- `raw_input.wav`  : 來自麥克風／模擬器的原始 16kHz / 16-bit LE / Mono PCM
- `clean_output.wav`: 經由 TSE 引擎（或 Bypass）回傳的 16kHz / 16-bit LE / Mono PCM
"""

from __future__ import annotations

import logging
import re
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import BITS_PER_SAMPLE, CHUNK_BYTES, NUM_CHANNELS, SAMPLE_RATE

logger = logging.getLogger(__name__)


def _sanitize_tag(tag: str | None) -> str:
    if not tag:
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", tag.strip()).strip("_")
    return cleaned[:32]


class DebugAudioTap:
    """執行緒安全的雙軌 PCM16 WAV 側錄器。"""

    def __init__(self, output_dir: Path, max_seconds: float = 120.0) -> None:
        self._output_dir = Path(output_dir)
        self._default_max_seconds = max(1.0, float(max_seconds))
        self._lock = threading.Lock()

        self._active: bool = False
        self._session_dir: Path | None = None
        self._raw_path: Path | None = None
        self._clean_path: Path | None = None
        self._raw_wf: wave.Wave_write | None = None
        self._clean_wf: wave.Wave_write | None = None

        self._started_at: float | None = None
        self._stopped_at: float | None = None
        self._max_seconds: float = self._default_max_seconds
        self._max_bytes: int = int(
            self._default_max_seconds * SAMPLE_RATE * NUM_CHANNELS * (BITS_PER_SAMPLE // 8)
        )
        self._bytes_written: int = 0
        self._chunks_written: int = 0
        self._last_summary: dict[str, Any] | None = None

    @property
    def is_active(self) -> bool:
        return self._active

    def start(
        self,
        *,
        tag: str | None = None,
        max_seconds: float | None = None,
    ) -> dict[str, Any]:
        """開啟新一輪雙軌診斷錄音（若正在錄音中則先安全停止上一輪）。"""
        with self._lock:
            if self._active:
                self._stop_unlocked()

            limit_sec = (
                max(1.0, float(max_seconds))
                if max_seconds is not None
                else self._default_max_seconds
            )
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_tag = _sanitize_tag(tag)
            dir_name = f"{stamp}_{safe_tag}" if safe_tag else stamp

            session_dir = self._output_dir / dir_name
            counter = 1
            while session_dir.exists():
                session_dir = self._output_dir / f"{dir_name}_{counter}"
                counter += 1

            session_dir.mkdir(parents=True, exist_ok=True)
            raw_path = session_dir / "raw_input.wav"
            clean_path = session_dir / "clean_output.wav"

            raw_wf = wave.open(str(raw_path), "wb")
            clean_wf = wave.open(str(clean_path), "wb")
            try:
                for wf in (raw_wf, clean_wf):
                    wf.setnchannels(NUM_CHANNELS)
                    wf.setsampwidth(BITS_PER_SAMPLE // 8)
                    wf.setframerate(SAMPLE_RATE)
            except Exception:
                raw_wf.close()
                clean_wf.close()
                raise

            self._session_dir = session_dir
            self._raw_path = raw_path
            self._clean_path = clean_path
            self._raw_wf = raw_wf
            self._clean_wf = clean_wf
            self._started_at = time.time()
            self._stopped_at = None
            self._max_seconds = limit_sec
            self._max_bytes = int(
                limit_sec * SAMPLE_RATE * NUM_CHANNELS * (BITS_PER_SAMPLE // 8)
            )
            self._bytes_written = 0
            self._chunks_written = 0
            self._active = True

            logger.info("Debug Tap 雙軌錄音啟動：%s (上限 %.1fs)", session_dir, limit_sec)
            return self._build_status_unlocked()

    def stop(self) -> dict[str, Any]:
        """安全關閉並結算目前雙軌 WAV 檔案。"""
        with self._lock:
            return self._stop_unlocked()

    def _stop_unlocked(self) -> dict[str, Any]:
        if not self._active:
            return self._build_status_unlocked()

        self._active = False
        self._stopped_at = time.time()

        for wf in (self._raw_wf, self._clean_wf):
            if wf is not None:
                try:
                    wf.close()
                except Exception as exc:
                    logger.warning("關閉 Debug Tap WAV 檔發生警告：%s", exc)

        self._raw_wf = None
        self._clean_wf = None

        summary = self._build_status_unlocked()
        self._last_summary = summary
        logger.info(
            "Debug Tap 雙軌錄音已停止：%s (%d chunks, %.2fs)",
            self._session_dir,
            self._chunks_written,
            summary["recorded_seconds"],
        )
        return summary

    def record_pair(self, raw_pcm: bytes, clean_pcm: bytes) -> None:
        """同步寫入一對 640B 原始與降噪 PCM 封包；未啟用時 O(1) 早退。"""
        if not self._active:
            return

        with self._lock:
            if not self._active or self._raw_wf is None or self._clean_wf is None:
                return

            if len(raw_pcm) != CHUNK_BYTES:
                raw_pcm = raw_pcm.ljust(CHUNK_BYTES, b"\x00")[:CHUNK_BYTES]
            if len(clean_pcm) != CHUNK_BYTES:
                clean_pcm = clean_pcm.ljust(CHUNK_BYTES, b"\x00")[:CHUNK_BYTES]

            if self._bytes_written + CHUNK_BYTES > self._max_bytes:
                self._stop_unlocked()
                return

            self._raw_wf.writeframesraw(raw_pcm)
            self._clean_wf.writeframesraw(clean_pcm)
            self._bytes_written += CHUNK_BYTES
            self._chunks_written += 1

            if self._bytes_written >= self._max_bytes:
                self._stop_unlocked()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return self._build_status_unlocked()

    def _build_status_unlocked(self) -> dict[str, Any]:
        bytes_per_sec = SAMPLE_RATE * NUM_CHANNELS * (BITS_PER_SAMPLE // 8)
        recorded_sec = round(self._bytes_written / float(bytes_per_sec), 3)
        return {
            "active": self._active,
            "session_dir": str(self._session_dir) if self._session_dir else None,
            "raw_wav_path": str(self._raw_path) if self._raw_path else None,
            "clean_wav_path": str(self._clean_path) if self._clean_path else None,
            "chunks_written": self._chunks_written,
            "bytes_written": self._bytes_written,
            "recorded_seconds": recorded_sec,
            "max_seconds": self._max_seconds,
            "started_at": self._started_at,
            "stopped_at": self._stopped_at,
        }

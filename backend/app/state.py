"""執行期全域共享狀態與即時遙測指標管理（執行緒安全）。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from .config import SPEAKER_SIM_HIGH, SPEAKER_SIM_LOW

TseMode = Literal["bypass", "ai_denoise"]


@dataclass
class VoiceprintRecord:
    embedding: np.ndarray  # shape (192,), float32, L2-normalized
    spectral_profile: np.ndarray  # shape (257,), float32, range [0.15, 1.0]
    duration_sec: float
    voiced_duration_sec: float
    encoder_name: str
    enrolled_at: float = field(default_factory=time.time)


@dataclass
class TelemetrySnapshot:
    mode: TseMode = "bypass"
    enrolled: bool = False
    raw_rms: float = 0.0
    clean_rms: float = 0.0
    delta_snr_db: float = 0.0
    latency_ms: float = 0.0
    inference_ms: float = 0.0
    speaker_similarity: float = 0.0
    gate_active: bool = False
    esp32_connected: bool = False
    frames_processed: int = 0
    updated_at: float = field(default_factory=time.time)

    def to_wire_dict(self) -> dict[str, object]:
        """輸出嚴格對齊 `mobile_app/lib/models/telemetry_data.dart` 的 JSON 遙測幀。"""
        return {
            "type": "telemetry",
            "mode": self.mode,
            "enrolled": self.enrolled,
            "raw_rms": round(float(self.raw_rms), 4),
            "clean_rms": round(float(self.clean_rms), 4),
            "delta_snr_db": round(float(self.delta_snr_db), 2),
            "latency_ms": round(float(self.latency_ms), 2),
            "inference_ms": round(float(self.inference_ms), 2),
            "speaker_similarity": round(float(self.speaker_similarity), 3),
            "gate_active": bool(self.gate_active),
            "esp32_connected": bool(self.esp32_connected),
        }


class RuntimeState:
    """統一管理 ESP32 音訊串流與 Flutter 控制端共享之聲紋向量、模式與遙測快照。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._mode: TseMode = "bypass"
        self._voiceprint: VoiceprintRecord | None = None
        self._esp32_clients: int = 0
        self._app_clients: int = 0
        self._speaker_sim_low: float = float(SPEAKER_SIM_LOW)
        self._speaker_sim_high: float = float(SPEAKER_SIM_HIGH)
        self._telemetry = TelemetrySnapshot()

    def get_speaker_thresholds(self) -> tuple[float, float]:
        with self._lock:
            return self._speaker_sim_low, self._speaker_sim_high

    def set_speaker_thresholds(
        self,
        sim_low: float,
        sim_high: float | None = None,
    ) -> tuple[float, float]:
        with self._lock:
            low = max(0.05, min(0.85, float(sim_low)))
            if sim_high is None:
                high = min(0.95, low + 0.14)
            else:
                high = max(low + 0.05, min(0.95, float(sim_high)))
            self._speaker_sim_low = low
            self._speaker_sim_high = high
            return low, high

    @property
    def mode(self) -> TseMode:
        with self._lock:
            return self._mode

    @property
    def is_enrolled(self) -> bool:
        with self._lock:
            return self._voiceprint is not None

    def set_mode(self, target_mode: str) -> TseMode:
        """切換模式（若尚未註冊聲紋而要求 ai_denoise，安全維持 bypass 並同步狀態）。"""
        with self._lock:
            normalized: TseMode = "ai_denoise" if target_mode == "ai_denoise" else "bypass"
            if normalized == "ai_denoise" and self._voiceprint is None:
                normalized = "bypass"
            self._mode = normalized
            self._telemetry.mode = normalized
            self._telemetry.updated_at = time.time()
            return self._mode

    def set_voiceprint(self, record: VoiceprintRecord) -> None:
        with self._lock:
            self._voiceprint = record
            self._telemetry.enrolled = True
            self._telemetry.updated_at = time.time()

    def clear_voiceprint(self) -> None:
        with self._lock:
            self._voiceprint = None
            self._mode = "bypass"
            self._telemetry.enrolled = False
            self._telemetry.mode = "bypass"
            self._telemetry.speaker_similarity = 0.0
            self._telemetry.updated_at = time.time()

    def get_voiceprint(self) -> VoiceprintRecord | None:
        with self._lock:
            return self._voiceprint

    def set_esp32_connected(self, delta: int) -> int:
        with self._lock:
            self._esp32_clients = max(0, self._esp32_clients + delta)
            self._telemetry.esp32_connected = self._esp32_clients > 0
            if self._esp32_clients == 0:
                self._telemetry.raw_rms = 0.0
                self._telemetry.clean_rms = 0.0
                self._telemetry.delta_snr_db = 0.0
                self._telemetry.inference_ms = 0.0
                self._telemetry.latency_ms = 0.0
                self._telemetry.gate_active = False
            self._telemetry.updated_at = time.time()
            return self._esp32_clients

    def set_app_connected(self, delta: int) -> int:
        with self._lock:
            self._app_clients = max(0, self._app_clients + delta)
            return self._app_clients

    def update_telemetry(
        self,
        *,
        raw_rms: float,
        clean_rms: float,
        delta_snr_db: float,
        latency_ms: float,
        inference_ms: float,
        speaker_similarity: float,
        gate_active: bool,
    ) -> None:
        with self._lock:
            self._telemetry.mode = self._mode
            self._telemetry.enrolled = self._voiceprint is not None
            self._telemetry.raw_rms = raw_rms
            self._telemetry.clean_rms = clean_rms
            self._telemetry.delta_snr_db = delta_snr_db
            self._telemetry.latency_ms = latency_ms
            self._telemetry.inference_ms = inference_ms
            self._telemetry.speaker_similarity = speaker_similarity
            self._telemetry.gate_active = gate_active
            self._telemetry.esp32_connected = self._esp32_clients > 0
            self._telemetry.frames_processed += 1
            self._telemetry.updated_at = time.time()

    def get_telemetry_wire(self) -> dict[str, object]:
        with self._lock:
            now = time.time()
            # 若超過 0.6 秒未收到 ESP32 封包，自動將波形能量柔和歸零避免儀表板卡死
            if (now - self._telemetry.updated_at) > 0.6 and self._telemetry.raw_rms > 0.0:
                self._telemetry.raw_rms *= 0.5
                self._telemetry.clean_rms *= 0.5
                if self._telemetry.raw_rms < 0.005:
                    self._telemetry.raw_rms = 0.0
                    self._telemetry.clean_rms = 0.0
                    self._telemetry.delta_snr_db = 0.0
            self._telemetry.mode = self._mode
            self._telemetry.enrolled = self._voiceprint is not None
            self._telemetry.esp32_connected = self._esp32_clients > 0
            return self._telemetry.to_wire_dict()

    def get_status_summary(self) -> dict[str, object]:
        with self._lock:
            vp = self._voiceprint
            return {
                "mode": self._mode,
                "enrolled": vp is not None,
                "embedding_dim": int(vp.embedding.shape[0]) if vp is not None else 0,
                "encoder": vp.encoder_name if vp is not None else None,
                "enrolled_duration_sec": round(vp.duration_sec, 2) if vp is not None else 0.0,
                "esp32_clients": self._esp32_clients,
                "app_clients": self._app_clients,
                "frames_processed": self._telemetry.frames_processed,
                "speaker_sim_low": round(self._speaker_sim_low, 3),
                "speaker_sim_high": round(self._speaker_sim_high, 3),
                "latest_telemetry": self._telemetry.to_wire_dict(),
            }

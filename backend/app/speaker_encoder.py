"""SpeechBrain ECAPA-TDNN 192 維語者聲紋抽取模組。

嚴格遵循 `GEMINI.md` 規範：
- 載入預訓練 `speechbrain/spkrec-ecapa-voxceleb` 抽取 192 維 L2 正規化聲紋向量。
- Windows 環境使用 `LocalStrategy.COPY` 避免非開發者模式 symlink 權限錯誤 (`WinError 1314`)。
- 2GB VRAM 保護：支援 `torch.inference_mode()` 並於註冊完成後釋放暫存快取避免記憶體洩漏。
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

import numpy as np

from .config import (
    ECAPA_DEVICE,
    ECAPA_HF_REPO,
    EMBEDDING_DIM,
    FORCE_CPU,
    SAMPLE_RATE,
    SKIP_MODEL_DOWNLOAD,
    SPEECHBRAIN_ECAPA_DIR,
)
from .cuda_env import configure_cuda_runtime

logger = logging.getLogger(__name__)


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm < 1e-8:
        out = np.zeros_like(arr, dtype=np.float32)
        if out.size > 0:
            out[0] = 1.0
        return out
    return (arr / norm).astype(np.float32)


class SpeakerEncoder:
    """封裝 SpeechBrain ECAPA-TDNN 聲紋編碼器與安全離線降級方案。"""

    def __init__(self, savedir: Path = SPEECHBRAIN_ECAPA_DIR) -> None:
        self._savedir = Path(savedir)
        self._lock = threading.Lock()
        self._classifier: Any = None
        self._device: str = "cpu"
        self._encoder_name: str = "uninitialized"
        self._loaded: bool = False

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def encoder_name(self) -> str:
        return self._encoder_name

    @property
    def device(self) -> str:
        return self._device

    def load(self) -> str:
        """預先載入並暖機 ECAPA-TDNN，確保初次 `/api/v1/enroll` 不逾時。"""
        with self._lock:
            if self._loaded:
                return self._encoder_name

            configure_cuda_runtime()

            if SKIP_MODEL_DOWNLOAD and not (self._savedir / "hyperparams.yaml").exists():
                logger.warning(
                    "已啟用 TSE_SKIP_MODEL_DOWNLOAD 且本地無 ECAPA 權重，切換為離線 192 維聲學特徵編碼器。"
                )
                self._classifier = None
                self._device = "cpu"
                self._encoder_name = "offline-mfcc-fallback-192"
                self._loaded = True
                return self._encoder_name

            try:
                import torch

                # 補齊新舊版 torchaudio / SpeechBrain 相容性（避免部分環境缺少 list_audio_backends）
                import torchaudio

                if not hasattr(torchaudio, "list_audio_backends"):
                    torchaudio.list_audio_backends = lambda: ["soundfile"]  # type: ignore[attr-defined]

                from speechbrain.inference.speaker import EncoderClassifier
                from speechbrain.utils.fetching import LocalStrategy

                self._savedir.mkdir(parents=True, exist_ok=True)
                use_cuda = (
                    (not FORCE_CPU)
                    and (ECAPA_DEVICE in {"cuda", "auto"})
                    and torch.cuda.is_available()
                )
                self._device = "cuda" if use_cuda else "cpu"
                if self._device == "cpu":
                    torch.set_num_threads(min(2, os.cpu_count() or 2))

                t0 = time.perf_counter()
                local_ready = (
                    (self._savedir / "hyperparams.yaml").exists()
                    and (self._savedir / "embedding_model.ckpt").exists()
                )
                source_arg = str(self._savedir) if local_ready else ECAPA_HF_REPO
                logger.info(
                    "正在載入 SpeechBrain ECAPA-TDNN (%s, local=%s) 至 %s ...",
                    ECAPA_HF_REPO,
                    local_ready,
                    self._device,
                )

                self._classifier = EncoderClassifier.from_hparams(
                    source=source_arg,
                    savedir=str(self._savedir),
                    run_opts={"device": self._device},
                    local_strategy=LocalStrategy.COPY,
                )
                self._classifier.eval()
                self._encoder_name = ECAPA_HF_REPO
                self._loaded = True

                # 暖機 1 秒虛擬語音，提前編譯 CUDA/cuDNN kernel
                dummy = np.zeros(SAMPLE_RATE, dtype=np.float32)
                _ = self._encode_ecapa_unlocked(dummy)
                if use_cuda:
                    torch.cuda.empty_cache()

                elapsed = (time.perf_counter() - t0) * 1000.0
                logger.info(
                    "SpeechBrain ECAPA-TDNN 就緒 (device=%s, warm-up=%.1f ms)",
                    self._device,
                    elapsed,
                )
                return self._encoder_name

            except Exception as exc:
                logger.error(
                    "載入 SpeechBrain ECAPA-TDNN 失敗，降級為離線 192 維聲學特徵編碼器：%s",
                    exc,
                )
                self._classifier = None
                self._device = "cpu"
                self._encoder_name = "offline-mfcc-fallback-192"
                self._loaded = True
                return self._encoder_name

    def _encode_ecapa_unlocked(self, samples: np.ndarray) -> np.ndarray:
        import torch

        wav = np.asarray(samples, dtype=np.float32).reshape(-1)
        if wav.size < 4000:
            wav = np.pad(wav, (0, 4000 - wav.size), mode="constant")

        tensor = torch.from_numpy(wav).unsqueeze(0).to(self._device)
        with torch.inference_mode():
            emb = self._classifier.encode_batch(tensor)
            vec = emb.squeeze().detach().float().cpu().numpy()

        # 保護 2GB VRAM：顯式刪除臨時張量
        del tensor, emb
        return _l2_normalize(vec)

    def _encode_fallback_192(self, samples: np.ndarray) -> np.ndarray:
        """離線測試專用：以對數梅爾濾波組＋一階差分統計建構確定性 192 維 L2 語者向量。"""
        wav = np.asarray(samples, dtype=np.float32).reshape(-1)
        if wav.size < 512:
            wav = np.pad(wav, (0, 512 - wav.size), mode="constant")

        # 64 維頻帶對數能量統計 (mean + std + delta_std = 192 維)
        n_fft = 512
        hop = 160
        win = np.hanning(n_fft).astype(np.float32)
        n_frames = max(1, (wav.size - n_fft) // hop + 1)
        specs = np.empty((n_frames, n_fft // 2 + 1), dtype=np.float32)
        for i in range(n_frames):
            s = i * hop
            seg = wav[s : s + n_fft]
            if seg.size < n_fft:
                seg = np.pad(seg, (0, n_fft - seg.size))
            specs[i] = np.log1p(np.abs(np.fft.rfft(seg * win)) * 5.0)

        # 將 257 個頻率 bin 聚合為 64 個等寬對數頻帶
        bands = np.array_split(specs, 64, axis=1)
        band_feats = np.stack([b.mean(axis=1) for b in bands], axis=1)  # (T, 64)
        mean_v = band_feats.mean(axis=0)
        std_v = band_feats.std(axis=0)
        if n_frames > 1:
            delta_v = np.diff(band_feats, axis=0).std(axis=0)
        else:
            delta_v = np.zeros(64, dtype=np.float32)

        vec = np.concatenate([mean_v, std_v, delta_v], axis=0).astype(np.float32)
        assert vec.shape == (EMBEDDING_DIM,)
        return _l2_normalize(vec)

    def encode(self, samples: np.ndarray, *, clear_cuda_cache: bool = False) -> np.ndarray:
        """抽取 L2 正規化 192 維目標說話者聲紋向量。"""
        if not self._loaded:
            self.load()

        with self._lock:
            if self._classifier is not None:
                vec = self._encode_ecapa_unlocked(samples)
                if clear_cuda_cache and self._device == "cuda":
                    import torch

                    torch.cuda.empty_cache()
                return vec
            return self._encode_fallback_192(samples)

    @staticmethod
    def cosine_similarity(emb_a: np.ndarray, emb_b: np.ndarray) -> float:
        """計算兩組 L2 正規化聲紋向量之餘弦相似度 [-1.0, 1.0]。"""
        a = _l2_normalize(emb_a)
        b = _l2_normalize(emb_b)
        if a.shape != b.shape:
            return 0.0
        return float(np.clip(np.dot(a, b), -1.0, 1.0))

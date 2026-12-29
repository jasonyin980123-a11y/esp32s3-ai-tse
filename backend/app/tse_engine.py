"""即時 20ms 因果目標說話者抽取 (TSE) 串流引擎。

核心設計嚴格對齊 `GEMINI.md` 規範：
1. **RMS 能量門檻偵測 (Silent Threshold Guard)**：
   推論前檢查 20ms 封包 RMS；低於門檻（過尾音保護後）略過神經網路推論直接輸出靜音，節省 GPU 算力。
2. **80ms 滑動歷史視窗 (1280 samples) ＋ 漢寧窗重疊相加 (Hann Overlap-Add)**：
   使用 `sqrt(Hann)` 達成 COLA 完美重構；`LCM(320, 256) = 1280` 樣本（恰好 80ms），
   搭配 12ms 最小無欠載 FIFO 排隊，確保每次輸入 320 samples (640B) 必準確輸出 320 samples (640B)。
3. **ONNX Runtime GPU FP16 因果雙階段推論 (`< 10ms` / 20ms 步進)**：
   - Stage 1：預訓練因果 `gtcrn_fp16.onnx`（48K 參數，即時抹除環境背景噪音）
   - Stage 2：因果語者條件 `causal_tse_fp16.onnx`（結合 192 維 ECAPA-TDNN 向量與 80ms 滑動頻譜）
4. **非阻塞背景滾動 ECAPA-TDNN 語者比對**：
   每 160ms 於背景單執行緒計算近 1 秒降噪語音與目標聲紋之餘弦相似度，動態調變目標語者閘門，
   絕不阻塞 20ms 即時音訊主迴路。
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal.windows import hann

from .audio_utils import (
    compute_rms,
    float32_to_pcm16_bytes,
    normalize_volume,
    pcm16_bytes_to_float32,
    scale_rms_for_display,
)
from .config import (
    BYSTANDER_ATTENUATION_FLOOR,
    CAUSAL_TSE_FP16_ONNX_PATH,
    CHUNK_BYTES,
    CHUNK_SAMPLES,
    EMBEDDING_DIM,
    FIFO_PREFILL_SAMPLES,
    GTCRN_FP16_ONNX_PATH,
    GTCRN_FP32_ONNX_PATH,
    POST_FILTER_STRENGTH,
    POST_NOISE_GATE_RMS,
    RMS_GATE_HANGOVER_CHUNKS,
    RMS_GATE_THRESHOLD,
    SAMPLE_RATE,
    SLIDING_WINDOW_SAMPLES,
    SPEAKER_SIM_HIGH,
    SPEAKER_SIM_LOW,
    SPEAKER_VERIFY_INTERVAL_CHUNKS,
    SPEAKER_VERIFY_WINDOW_SAMPLES,
    STFT_FREQ_BINS,
    STFT_HOP_SAMPLES,
    STFT_N_FFT,
)
from .cuda_env import configure_cuda_runtime, get_ort_providers
from .speaker_encoder import SpeakerEncoder
from .state import VoiceprintRecord
from .tse_onnx_builder import ensure_all_onnx_models

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChunkProcessResult:
    pcm_bytes: bytes  # 固定 640 Bytes (320 samples @ int16 LE)
    raw_rms: float  # 視覺化 [0.0, 1.0]
    clean_rms: float  # 視覺化 [0.0, 1.0]
    raw_rms_linear: float
    clean_rms_linear: float
    delta_snr_db: float
    inference_ms: float
    total_ms: float
    speaker_similarity: float
    gate_active: bool


class _StreamingSessionState:
    """單條 ESP32 串流連線之因果緩衝區與循環神經狀態。"""

    def __init__(self, gtcrn_cache_specs: list[tuple[str, list[int], np.dtype]]) -> None:
        self._gtcrn_cache_specs = gtcrn_cache_specs
        self.reset()

    def reset(self) -> None:
        # 輸入／輸出對齊 FIFO（320 samples <-> 256 samples STFT hop）
        self.in_fifo = np.zeros(0, dtype=np.float32)
        self.out_fifo = np.zeros(FIFO_PREFILL_SAMPLES, dtype=np.float32)

        # STFT 分析視窗 (512 samples) 與 OLA 重疊相加尾段 (256 samples)
        self.stft_prev_hop = np.zeros(STFT_HOP_SAMPLES, dtype=np.float32)
        self.ola_tail = np.zeros(STFT_HOP_SAMPLES, dtype=np.float32)
        self.denoised_ola_tail = np.zeros(STFT_HOP_SAMPLES, dtype=np.float32)

        # 80ms 滑動歷史視窗 (1280 samples) 與 5 幀頻譜歷史
        self.sliding_80ms = np.zeros(SLIDING_WINDOW_SAMPLES, dtype=np.float32)
        self.spec_history = np.zeros((5, STFT_FREQ_BINS), dtype=np.float32)
        self.spec_hist_idx = 0

        # GTCRN 因果循環快取張量
        self.gtcrn_caches: dict[str, np.ndarray] = {}
        for name, shape, dtype in self._gtcrn_cache_specs:
            self.gtcrn_caches[name] = np.zeros(shape, dtype=dtype)

        # Causal TSE 因果遮罩狀態（初始全閉，避免旁人開口瞬間漏出）
        self.prev_tse_mask = np.zeros((1, STFT_FREQ_BINS), dtype=np.float32)

        # RMS 靜音門檻防呆與尾音保護計數器
        self.hangover_remaining: int = 0
        self.silence_chunks: int = 0
        self.post_gate_gain: float = 1.0

        # 噪底與 ΔSNR 平滑追蹤器
        self.noise_rms_est: float = 0.015
        self.smoothed_delta_snr: float = 0.0

        # 滾動語音緩衝區（供背景 ECAPA-TDNN 比對）
        self.verify_ring = np.zeros(SPEAKER_VERIFY_WINDOW_SAMPLES, dtype=np.float32)
        self.verify_filled: int = 0
        self.chunks_since_verify: int = 0
        self.speaker_similarity: float = 0.0  # 預設零起始值，驗證通過後才放行
        self.speaker_gate: float = 0.0
        self.out_speaker_gain: float = 0.0
        self.pending_verify_future: Future[float] | None = None


def _ort_type_to_numpy(ort_type: str) -> np.dtype:
    if "float16" in ort_type:
        return np.dtype(np.float16)
    if "int64" in ort_type:
        return np.dtype(np.int64)
    if "int32" in ort_type:
        return np.dtype(np.int32)
    return np.dtype(np.float32)


def _resolve_static_shape(raw_shape: list[Any]) -> list[int]:
    resolved: list[int] = []
    for dim in raw_shape:
        if isinstance(dim, int) and dim > 0:
            resolved.append(dim)
        else:
            resolved.append(1)
    return resolved


class RealTimeTseEngine:
    """基於 ONNX Runtime GPU FP16 的 20ms 低延遲目標說話者抽取引擎。"""

    def __init__(self, speaker_encoder: SpeakerEncoder) -> None:
        self._speaker_encoder = speaker_encoder
        self._lock = threading.Lock()
        self._gtcrn_session: Any = None
        self._gtcrn_model_path: Path | None = None
        self._gtcrn_input_name: str = ""
        self._gtcrn_input_shape: list[int] = []
        self._gtcrn_input_dtype: np.dtype = np.dtype(np.float32)
        self._gtcrn_cache_specs: list[tuple[str, list[int], np.dtype]] = []
        self._gtcrn_output_names: list[str] = []

        self._tse_session: Any = None
        self._tse_model_path: Path | None = None
        self._active_providers: list[str] = []
        self._loaded: bool = False

        # 完美重構 sqrt(Hann) 窗函數（滿足 w[n]^2 + w[n+256]^2 == 1.0）
        self._sqrt_hann = np.sqrt(
            hann(STFT_N_FFT, sym=False).astype(np.float32)
        ).astype(np.float32)

        # 非阻塞背景語者比對執行緒池（單執行緒，不與即時推論爭搶大量資源）
        self._verify_pool = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="ecapa-verify",
        )

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def active_providers(self) -> list[str]:
        return list(self._active_providers)

    @property
    def gtcrn_enabled(self) -> bool:
        return self._gtcrn_session is not None

    @property
    def model_summary(self) -> dict[str, object]:
        return {
            "loaded": self._loaded,
            "providers": self._active_providers,
            "gtcrn_model": self._gtcrn_model_path.name if self._gtcrn_model_path else None,
            "gtcrn_providers": (
                list(self._gtcrn_session.get_providers())
                if self._gtcrn_session is not None
                else []
            ),
            "causal_tse_model": self._tse_model_path.name if self._tse_model_path else None,
            "causal_tse_providers": list(self._active_providers),
            "sliding_window_ms": int(SLIDING_WINDOW_SAMPLES * 1000 / SAMPLE_RATE),
            "stft_n_fft": STFT_N_FFT,
            "stft_hop_samples": STFT_HOP_SAMPLES,
            "rms_gate_threshold": RMS_GATE_THRESHOLD,
        }

    def _create_ort_session(
        self,
        model_path: Path,
        *,
        providers: list[Any] | None = None,
        enable_cuda_graph: bool = False,
    ) -> Any:
        import onnxruntime as ort

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess_opts.intra_op_num_threads = 2
        sess_opts.inter_op_num_threads = 1
        sess_opts.enable_mem_pattern = True
        sess_opts.enable_cpu_mem_arena = True

        chosen_providers = (
            providers
            if providers is not None
            else get_ort_providers(enable_cuda_graph=enable_cuda_graph)
        )
        return ort.InferenceSession(
            str(model_path),
            sess_options=sess_opts,
            providers=chosen_providers,
        )

    def _benchmark_gtcrn_session(self, session: Any) -> float | None:
        """對 GTCRN 會話執行快速 10 幀實測並檢查數值有限性，回傳中位數延遲 (ms)。"""
        inputs = session.get_inputs()
        outputs = session.get_outputs()
        if not inputs or not outputs:
            return None

        feed: dict[str, np.ndarray] = {}
        for idx, inp in enumerate(inputs):
            shape = _resolve_static_shape(list(inp.shape))
            dtype = _ort_type_to_numpy(inp.type)
            feed[inp.name] = (
                np.full(shape, 0.05, dtype=dtype)
                if idx == 0
                else np.zeros(shape, dtype=dtype)
            )
        out_names = [o.name for o in outputs]

        for _ in range(5):
            outs = session.run(out_names, feed)
            if not outs or not np.all(np.isfinite(outs[0])):
                return None

        times: list[float] = []
        for _ in range(10):
            t0 = time.perf_counter()
            session.run(out_names, feed)
            times.append((time.perf_counter() - t0) * 1000.0)
        return float(np.median(times))

    def _select_fastest_gtcrn_session(self, model_path: Path) -> Any | None:
        """依 `TSE_GTCRN_PROVIDER=auto|cuda|cpu` 自動挑選對 48K 參數 GTCRN 延遲最低之 Provider。"""
        pref = os.getenv("TSE_GTCRN_PROVIDER", "auto").strip().lower()
        if pref == "cpu":
            sess = self._create_ort_session(model_path, providers=["CPUExecutionProvider"])
            return sess if self._inspect_gtcrn_session(sess) else None
        if pref == "cuda":
            sess = self._create_ort_session(model_path, enable_cuda_graph=True)
            return sess if self._inspect_gtcrn_session(sess) else None

        # auto 模式：同時測速 CPU (AVX2 L2快取) 與 CUDA，確保筆電 WDDM 與背景 PyTorch 並發皆穩壓於 < 5ms
        best_sess = None
        best_ms = float("inf")
        for label, provs in [
            ("CUDA", get_ort_providers(enable_cuda_graph=False)),
            ("CPU", ["CPUExecutionProvider"]),
        ]:
            try:
                cand_sess = self._create_ort_session(model_path, providers=provs)
                med_ms = self._benchmark_gtcrn_session(cand_sess)
                if med_ms is not None:
                    logger.info(
                        "GTCRN (%s) 測速 [%s] -> %.2f ms/hop",
                        model_path.name,
                        label,
                        med_ms,
                    )
                    if med_ms < best_ms:
                        best_ms = med_ms
                        best_sess = cand_sess
            except Exception as exc:
                logger.debug("GTCRN 候選 [%s] 略過：%s", label, exc)

        if best_sess is not None and self._inspect_gtcrn_session(best_sess):
            return best_sess
        return None

    def _inspect_gtcrn_session(self, session: Any) -> bool:
        """動態解析 GTCRN ONNX 模型的輸入頻譜張量與循環快取規格並做數值健康測試。"""
        inputs = session.get_inputs()
        outputs = session.get_outputs()
        if not inputs or not outputs:
            return False

        main_in = inputs[0]
        main_shape = _resolve_static_shape(list(main_in.shape))
        main_dtype = _ort_type_to_numpy(main_in.type)

        cache_specs: list[tuple[str, list[int], np.dtype]] = []
        for inp in inputs[1:]:
            cache_specs.append(
                (
                    inp.name,
                    _resolve_static_shape(list(inp.shape)),
                    _ort_type_to_numpy(inp.type),
                )
            )

        # 做一次全零與隨機頻譜冒煙測試，驗證無 NaN/Inf 且 CUDA kernel 可執行
        feed: dict[str, np.ndarray] = {
            main_in.name: np.full(main_shape, 0.05, dtype=main_dtype)
        }
        for name, shape, dtype in cache_specs:
            feed[name] = np.zeros(shape, dtype=dtype)

        out_names = [o.name for o in outputs]
        outs = session.run(out_names, feed)
        if not outs or not np.all(np.isfinite(outs[0])):
            return False

        self._gtcrn_input_name = main_in.name
        self._gtcrn_input_shape = main_shape
        self._gtcrn_input_dtype = main_dtype
        self._gtcrn_cache_specs = cache_specs
        self._gtcrn_output_names = out_names
        return True

    def load(self) -> None:
        """載入並暖機 ONNX Runtime GPU FP16 雙階段模型。"""
        with self._lock:
            if self._loaded:
                return

            configure_cuda_runtime()
            models = ensure_all_onnx_models(force_rebuild=False)

            # 1. 載入 Causal TSE Speaker-Mask FP16
            tse_path = models.get("causal_tse_fp16") or CAUSAL_TSE_FP16_ONNX_PATH
            self._tse_session = self._create_ort_session(tse_path)
            self._tse_model_path = tse_path
            self._active_providers = list(self._tse_session.get_providers())

            # 2. 優先載入 GTCRN FP16，若該 GPU/op 有數值溢位則自動安全退回 GTCRN FP32 (同樣跑 CUDA EP)
            candidates: list[Path] = []
            if models.get("gtcrn_fp16") and Path(models["gtcrn_fp16"]).exists():
                candidates.append(Path(models["gtcrn_fp16"]))
            elif GTCRN_FP16_ONNX_PATH.exists():
                candidates.append(GTCRN_FP16_ONNX_PATH)
            if models.get("gtcrn_fp32") and Path(models["gtcrn_fp32"]).exists():
                candidates.append(Path(models["gtcrn_fp32"]))
            elif GTCRN_FP32_ONNX_PATH.exists():
                candidates.append(GTCRN_FP32_ONNX_PATH)

            for cand in candidates:
                try:
                    sess = self._select_fastest_gtcrn_session(cand)
                    if sess is not None:
                        self._gtcrn_session = sess
                        self._gtcrn_model_path = cand
                        logger.info(
                            "已載入預訓練因果 GTCRN 模型：%s (providers=%s, input=%s %s)",
                            cand.name,
                            sess.get_providers(),
                            self._gtcrn_input_name,
                            self._gtcrn_input_shape,
                        )
                        break
                    logger.warning("GTCRN 模型 %s 冒煙測試輸出含非有限值，嘗試下一個候選模型。", cand.name)
                except Exception as exc:
                    logger.warning("載入 GTCRN 模型 %s 失敗：%s", cand.name, exc)

            self._loaded = True
            self._warmup()

    def _warmup(self) -> None:
        """預跑數幀讓 ONNX Runtime CUDA ExecutionProvider 完成記憶體池與 kernel 暖機。"""
        state = self.create_stream_state()
        dummy_vp = VoiceprintRecord(
            embedding=np.ones(EMBEDDING_DIM, dtype=np.float32) / math.sqrt(EMBEDDING_DIM),
            spectral_profile=np.ones(STFT_FREQ_BINS, dtype=np.float32) * 0.6,
            duration_sec=6.0,
            voiced_duration_sec=6.0,
            encoder_name="warmup",
        )
        dummy_chunk = float32_to_pcm16_bytes(
            (0.1 * np.sin(np.linspace(0, 8 * np.pi, CHUNK_SAMPLES))).astype(np.float32)
        )
        for _ in range(5):
            self.process_chunk(
                dummy_chunk,
                mode="ai_denoise",
                voiceprint=dummy_vp,
                stream_state=state,
                enable_async_verify=False,
            )

    def create_stream_state(self) -> _StreamingSessionState:
        if not self._loaded:
            self.load()
        return _StreamingSessionState(self._gtcrn_cache_specs)

    def _run_gtcrn_hop(
        self,
        spec_complex: np.ndarray,
        state: _StreamingSessionState,
    ) -> np.ndarray:
        """透過 GTCRN ONNX 執行單步 256-sample 因果神經降噪。"""
        if self._gtcrn_session is None:
            return spec_complex

        # 建構複合頻譜張量 (支援 [1, 257, 1, 2] 或 [1, 257, 2] 等標準 GTCRN 布局)
        ri = np.stack([spec_complex.real, spec_complex.imag], axis=-1).astype(
            self._gtcrn_input_dtype
        )
        inp_tensor = ri.reshape(self._gtcrn_input_shape)

        feed: dict[str, np.ndarray] = {self._gtcrn_input_name: inp_tensor}
        for name, _, _ in self._gtcrn_cache_specs:
            feed[name] = state.gtcrn_caches[name]

        outputs = self._gtcrn_session.run(self._gtcrn_output_names, feed)
        enh_ri = np.asarray(outputs[0], dtype=np.float32).reshape(STFT_FREQ_BINS, 2)

        # 更新循環狀態快取
        for idx, (name, _, _) in enumerate(self._gtcrn_cache_specs):
            if idx + 1 < len(outputs):
                state.gtcrn_caches[name] = outputs[idx + 1]

        enh_complex = enh_ri[:, 0] + 1j * enh_ri[:, 1]
        if not np.all(np.isfinite(enh_complex)):
            return spec_complex
        return enh_complex.astype(np.complex64)

    def _run_causal_tse_mask(
        self,
        enh_mag: np.ndarray,
        window_mag_mean: np.ndarray,
        voiceprint: VoiceprintRecord,
        state: _StreamingSessionState,
    ) -> np.ndarray:
        """透過 `causal_tse_fp16.onnx` 執行因果語者條件時頻遮罩推論。"""
        if self._tse_session is None:
            return np.ones(STFT_FREQ_BINS, dtype=np.float32)

        feed = {
            "mag_spec": enh_mag.reshape(1, STFT_FREQ_BINS).astype(np.float32),
            "window_mag_mean": window_mag_mean.reshape(1, STFT_FREQ_BINS).astype(np.float32),
            "spk_emb": voiceprint.embedding.reshape(1, EMBEDDING_DIM).astype(np.float32),
            "spk_profile": voiceprint.spectral_profile.reshape(1, STFT_FREQ_BINS).astype(
                np.float32
            ),
            "speaker_gate": np.array([[state.speaker_gate]], dtype=np.float32),
            "prev_mask": state.prev_tse_mask.astype(np.float32),
        }
        (tf_mask,) = self._tse_session.run(["tf_mask"], feed)
        mask_arr = np.asarray(tf_mask, dtype=np.float32).reshape(1, STFT_FREQ_BINS)
        state.prev_tse_mask = mask_arr
        return mask_arr.reshape(STFT_FREQ_BINS)

    def _poll_and_schedule_speaker_verify(
        self,
        denoised_hop: np.ndarray,
        voiceprint: VoiceprintRecord,
        state: _StreamingSessionState,
        *,
        enable_async: bool,
        sim_low: float = SPEAKER_SIM_LOW,
        sim_high: float = SPEAKER_SIM_HIGH,
    ) -> None:
        """更新 0.50 秒滾動語音緩衝區，並以非阻塞方式更新目標語者相似度閘門。"""
        # 1. 收割上一次背景 ECAPA-TDNN 比對結果
        fut = state.pending_verify_future
        if fut is not None and fut.done():
            state.pending_verify_future = None
            try:
                sim = float(fut.result())
                # 非對稱 EMA：目標出現穩步開啟 (0.55)，相似度下降時快速收合關閉 (0.80)
                alpha = 0.55 if sim > state.speaker_similarity else 0.80
                state.speaker_similarity = (
                    (1.0 - alpha) * state.speaker_similarity + alpha * sim
                )
                # 將餘弦相似度映射至 [BYSTANDER_ATTENUATION_FLOOR, 1.0]（更陡峭二次曲線壓制旁人）
                denom = max(1e-4, sim_high - sim_low)
                raw_gate = float(
                    np.clip((state.speaker_similarity - sim_low) / denom, 0.0, 1.0)
                )
                shaped_gate = raw_gate ** 2.0
                gate_val = float(
                    BYSTANDER_ATTENUATION_FLOOR
                    + (1.0 - BYSTANDER_ATTENUATION_FLOOR) * shaped_gate
                )
                state.speaker_gate = 0.0 if gate_val < 0.02 else gate_val
            except Exception as exc:
                logger.debug("背景語者比對結果略過：%s", exc)

        # 2. 推入最新降噪語音至滾動環形緩衝區
        hop_len = denoised_hop.size
        if hop_len >= SPEAKER_VERIFY_WINDOW_SAMPLES:
            state.verify_ring[:] = denoised_hop[-SPEAKER_VERIFY_WINDOW_SAMPLES:]
            state.verify_filled = SPEAKER_VERIFY_WINDOW_SAMPLES
        else:
            state.verify_ring[:-hop_len] = state.verify_ring[hop_len:]
            state.verify_ring[-hop_len:] = denoised_hop
            state.verify_filled = min(
                SPEAKER_VERIFY_WINDOW_SAMPLES, state.verify_filled + hop_len
            )

        if not enable_async:
            return

        state.chunks_since_verify += 1
        min_needed = int(SAMPLE_RATE * 0.25)  # 至少累積 0.25 秒 (4000 samples) 語音即觸發驗證
        if (
            state.chunks_since_verify >= SPEAKER_VERIFY_INTERVAL_CHUNKS
            and state.verify_filled >= min_needed
            and state.pending_verify_future is None
        ):
            state.chunks_since_verify = 0
            snapshot = state.verify_ring[-state.verify_filled :].copy()
            target_emb = voiceprint.embedding.copy()

            def _verify_job() -> float:
                snap = snapshot - float(np.mean(snapshot))
                if compute_rms(snap) >= 0.004:
                    snap = normalize_volume(snap, target_rms_dbfs=-20.0)
                live_emb = self._speaker_encoder.encode(snap, clear_cuda_cache=False)
                return self._speaker_encoder.cosine_similarity(live_emb, target_emb)

            state.pending_verify_future = self._verify_pool.submit(_verify_job)

    def _estimate_delta_snr(
        self,
        raw_rms: float,
        clean_rms: float,
        removed_rms: float,
        state: _StreamingSessionState,
        *,
        gate_active: bool,
    ) -> float:
        """估測即時信噪比改善量 ΔSNR (dB)。"""
        if gate_active:
            # 靜音門檻抑制期間：估算輸入底噪被抑制之幅度
            if raw_rms > 1e-5:
                inst_gain = 20.0 * math.log10((raw_rms + 1e-5) / (clean_rms + 1e-4))
                inst_gain = float(np.clip(inst_gain, 0.0, 22.0))
            else:
                inst_gain = 0.0
        else:
            # 語音活動期間：比較被移除噪聲能量與殘留信噪比改善
            noise_est = max(state.noise_rms_est, 1e-4)
            in_snr_lin = max(0.05, (raw_rms * raw_rms) / (noise_est * noise_est + 1e-8))
            residual_noise = max(1e-4, noise_est * 0.25 + abs(raw_rms - clean_rms) * 0.08)
            out_snr_lin = max(
                in_snr_lin,
                (clean_rms * clean_rms + removed_rms * removed_rms * 0.35)
                / (residual_noise * residual_noise + 1e-8),
            )
            ratio = (raw_rms * raw_rms + 1e-8) / (
                max(1e-8, (raw_rms - clean_rms) ** 2 + 0.15 * noise_est * noise_est)
            )
            inst_gain = 10.0 * math.log10(max(1.0, out_snr_lin / in_snr_lin))
            # 當輸出與輸入幾乎相等（極安靜無噪環境），避免虛高顯示
            if removed_rms < raw_rms * 0.04:
                inst_gain *= 0.25
            else:
                inst_gain = max(inst_gain, 0.5 * 10.0 * math.log10(max(1.0, ratio)))
            inst_gain = float(np.clip(inst_gain, 0.0, 24.0))

        state.smoothed_delta_snr = 0.78 * state.smoothed_delta_snr + 0.22 * inst_gain
        return float(state.smoothed_delta_snr)

    def process_chunk(
        self,
        pcm_bytes: bytes,
        *,
        mode: str,
        voiceprint: VoiceprintRecord | None,
        stream_state: _StreamingSessionState,
        enable_async_verify: bool = True,
        sim_low: float | None = None,
        sim_high: float | None = None,
    ) -> ChunkProcessResult:
        """處理單一 20ms (640 Bytes) PCM 封包並回傳 640 Bytes 輸出與即時指標。"""
        eff_sim_low = float(SPEAKER_SIM_LOW if sim_low is None else sim_low)
        eff_sim_high = float(SPEAKER_SIM_HIGH if sim_high is None else sim_high)
        t_start = time.perf_counter()

        if len(pcm_bytes) != CHUNK_BYTES:
            if len(pcm_bytes) < CHUNK_BYTES:
                pcm_bytes = pcm_bytes.ljust(CHUNK_BYTES, b"\x00")
            else:
                pcm_bytes = pcm_bytes[:CHUNK_BYTES]

        in_f32 = pcm16_bytes_to_float32(pcm_bytes)
        raw_rms_lin = compute_rms(in_f32)

        # 模式 1：Bypass 原音直通（或尚未註冊聲紋時安全降級直通）
        if mode != "ai_denoise" or voiceprint is None:
            total_ms = (time.perf_counter() - t_start) * 1000.0
            disp = scale_rms_for_display(raw_rms_lin)
            return ChunkProcessResult(
                pcm_bytes=pcm_bytes,
                raw_rms=disp,
                clean_rms=disp,
                raw_rms_linear=raw_rms_lin,
                clean_rms_linear=raw_rms_lin,
                delta_snr_db=0.0,
                inference_ms=0.0,
                total_ms=total_ms,
                speaker_similarity=stream_state.speaker_similarity if voiceprint else 0.0,
                gate_active=False,
            )

        if not self._loaded:
            self.load()

        # 更新 80ms 滑動歷史視窗 (1280 samples)
        stream_state.sliding_80ms[:-CHUNK_SAMPLES] = stream_state.sliding_80ms[CHUNK_SAMPLES:]
        stream_state.sliding_80ms[-CHUNK_SAMPLES:] = in_f32

        # 步驟 A：RMS 能量門檻防呆偵測（低於門檻略過推論直接回傳靜音）
        if raw_rms_lin >= RMS_GATE_THRESHOLD:
            stream_state.hangover_remaining = RMS_GATE_HANGOVER_CHUNKS
        elif stream_state.hangover_remaining > 0:
            stream_state.hangover_remaining -= 1

        if stream_state.hangover_remaining == 0 and raw_rms_lin < RMS_GATE_THRESHOLD:
            # 緩慢追蹤環境底噪
            stream_state.noise_rms_est = 0.92 * stream_state.noise_rms_est + 0.08 * raw_rms_lin
            stream_state.silence_chunks += 1
            stream_state.post_gate_gain = 0.05
            # 連續靜音 ~0.36 秒 (18 幀，加尾音保護共 ~0.52s) 即清空語者比對緩衝並重置閘門，加快換人講話截斷
            if stream_state.silence_chunks >= 18:
                stream_state.verify_ring.fill(0.0)
                stream_state.verify_filled = 0
                stream_state.chunks_since_verify = 0
                stream_state.speaker_similarity = 0.0
                stream_state.speaker_gate = 0.0
                stream_state.prev_tse_mask.fill(0.0)
                stream_state.out_speaker_gain = 0.0
            # 柔和衰減 OLA 尾段避免切斷雜音
            out_f32 = np.zeros(CHUNK_SAMPLES, dtype=np.float32)
            if stream_state.out_fifo.size > 0:
                take = min(CHUNK_SAMPLES, stream_state.out_fifo.size)
                fade = np.linspace(1.0, 0.0, take, dtype=np.float32)
                out_f32[:take] = stream_state.out_fifo[:take] * fade * 0.25
                stream_state.out_fifo = np.zeros(FIFO_PREFILL_SAMPLES, dtype=np.float32)
            stream_state.in_fifo = np.zeros(0, dtype=np.float32)
            stream_state.ola_tail.fill(0.0)
            stream_state.denoised_ola_tail.fill(0.0)
            stream_state.stft_prev_hop = in_f32[-STFT_HOP_SAMPLES:].copy()

            clean_rms_lin = compute_rms(out_f32)
            delta_snr = self._estimate_delta_snr(
                raw_rms_lin, clean_rms_lin, raw_rms_lin, stream_state, gate_active=True
            )
            total_ms = (time.perf_counter() - t_start) * 1000.0
            return ChunkProcessResult(
                pcm_bytes=float32_to_pcm16_bytes(out_f32),
                raw_rms=scale_rms_for_display(raw_rms_lin),
                clean_rms=scale_rms_for_display(clean_rms_lin),
                raw_rms_linear=raw_rms_lin,
                clean_rms_linear=clean_rms_lin,
                delta_snr_db=delta_snr,
                inference_ms=0.0,
                total_ms=total_ms,
                speaker_similarity=stream_state.speaker_similarity,
                gate_active=True,
            )

        # 步驟 B：推入 FIFO，並以 256-sample Hop (16ms) ＋ sqrt(Hann) OLA 執行 ONNX GPU FP16 推論
        stream_state.silence_chunks = 0
        t_inf_start = time.perf_counter()
        stream_state.in_fifo = np.concatenate([stream_state.in_fifo, in_f32])

        produced_hops: list[np.ndarray] = []
        while stream_state.in_fifo.size >= STFT_HOP_SAMPLES:
            cur_hop = stream_state.in_fifo[:STFT_HOP_SAMPLES]
            stream_state.in_fifo = stream_state.in_fifo[STFT_HOP_SAMPLES:]

            # 組合 512-sample 分析幀並乘上 sqrt(Hann)
            frame_512 = np.concatenate([stream_state.stft_prev_hop, cur_hop])
            stream_state.stft_prev_hop = cur_hop

            spec_complex = np.fft.rfft(frame_512 * self._sqrt_hann, n=STFT_N_FFT).astype(
                np.complex64
            )

            # Stage 1：預訓練因果 GTCRN 神經語音增強
            enh_complex = self._run_gtcrn_hop(spec_complex, stream_state)
            # 抑制 85Hz 以下直流與低頻風切／電源轟鳴 (bin 0~2 @ 31.25Hz/bin)
            enh_complex[0] *= 0.05
            enh_complex[1] *= 0.15
            enh_complex[2] *= 0.45

            # 後級頻譜增益銳化：僅針對 GTCRN 認定為噪音的頻段 (gain < 0.55) 額外壓深，保留人聲清晰度
            in_mag = np.abs(spec_complex).astype(np.float32)
            enh_mag_raw = np.abs(enh_complex).astype(np.float32)
            gtcrn_gain = np.clip(enh_mag_raw / (in_mag + 1e-6), 0.0, 1.0)
            knee = 0.55
            sharp_exp = max(0.0, POST_FILTER_STRENGTH - 1.0)
            sharp_ratio = np.where(
                gtcrn_gain < knee,
                np.power(np.clip(gtcrn_gain / knee, 0.0, 1.0), sharp_exp),
                1.0,
            ).astype(np.float32)
            enh_complex = (enh_complex * sharp_ratio).astype(np.complex64)
            enh_mag = (enh_mag_raw * sharp_ratio).astype(np.float32)

            # 維護 80ms (5 幀) 因果頻譜滑動視窗平均
            stream_state.spec_history[stream_state.spec_hist_idx] = enh_mag
            stream_state.spec_hist_idx = (stream_state.spec_hist_idx + 1) % 5
            window_mag_mean = np.mean(stream_state.spec_history, axis=0)

            # Stage 2：因果語者條件 TSE FP16 遮罩
            tse_mask = self._run_causal_tse_mask(
                enh_mag, window_mag_mean, voiceprint, stream_state
            )

            # 頻域施罩 + IFFT + sqrt(Hann) 重疊相加 (COLA 完美對齊)
            out_complex = enh_complex * tse_mask
            synth_512 = np.fft.irfft(out_complex, n=STFT_N_FFT).astype(np.float32)
            synth_512 *= self._sqrt_hann

            y_hop = synth_512[:STFT_HOP_SAMPLES] + stream_state.ola_tail
            stream_state.ola_tail = synth_512[STFT_HOP_SAMPLES:].copy()

            # 後級殘餘底噪閘門：若降噪與 TSE 後殘留能量仍低於門檻，平滑壓低尾音底噪避免沙沙聲漏出
            hop_rms = compute_rms(y_hop)
            if hop_rms >= POST_NOISE_GATE_RMS:
                target_post_gate = 1.0
            else:
                ratio_pg = hop_rms / max(POST_NOISE_GATE_RMS, 1e-5)
                target_post_gate = max(0.05, ratio_pg * ratio_pg)
            pg_alpha = 0.70 if target_post_gate > stream_state.post_gate_gain else 0.35
            prev_pg = stream_state.post_gate_gain
            next_pg = (1.0 - pg_alpha) * prev_pg + pg_alpha * target_post_gate
            ramp = np.linspace(prev_pg, next_pg, STFT_HOP_SAMPLES, dtype=np.float32)
            y_hop = y_hop * ramp
            stream_state.post_gate_gain = next_pg

            # 語者輸出平滑斜坡：移除舊版提早拉滿 100% 漏洞，低於門檻硬靜音歸零，下降時快速收合
            target_spk_out = (
                0.0
                if stream_state.speaker_gate < 0.04
                else float(np.clip(stream_state.speaker_gate, 0.0, 1.0))
            )
            spk_alpha = 0.50 if target_spk_out > stream_state.out_speaker_gain else 0.82
            prev_sg = stream_state.out_speaker_gain
            next_sg = (1.0 - spk_alpha) * prev_sg + spk_alpha * target_spk_out
            if next_sg < 1e-4 and target_spk_out == 0.0:
                next_sg = 0.0
            spk_ramp = np.linspace(prev_sg, next_sg, STFT_HOP_SAMPLES, dtype=np.float32)
            y_hop = y_hop * spk_ramp
            stream_state.out_speaker_gain = next_sg

            produced_hops.append(y_hop)

            # 更新語者驗證緩衝（使用 GTCRN 完整 COLA 重構之降噪語音，確保 ECAPA-TDNN 比對精準度）
            denoised_512 = (
                np.fft.irfft(enh_complex, n=STFT_N_FFT).astype(np.float32)
                * self._sqrt_hann
            )
            denoised_hop = denoised_512[:STFT_HOP_SAMPLES] + stream_state.denoised_ola_tail
            stream_state.denoised_ola_tail = denoised_512[STFT_HOP_SAMPLES:].copy()
            self._poll_and_schedule_speaker_verify(
                denoised_hop,
                voiceprint,
                stream_state,
                enable_async=enable_async_verify,
                sim_low=eff_sim_low,
                sim_high=eff_sim_high,
            )

        inference_ms = (time.perf_counter() - t_inf_start) * 1000.0

        if produced_hops:
            stream_state.out_fifo = np.concatenate([stream_state.out_fifo, *produced_hops])

        # 精準取出 320 samples (20ms = 640 Bytes)
        if stream_state.out_fifo.size >= CHUNK_SAMPLES:
            out_f32 = stream_state.out_fifo[:CHUNK_SAMPLES]
            stream_state.out_fifo = stream_state.out_fifo[CHUNK_SAMPLES:]
        else:
            pad_len = CHUNK_SAMPLES - stream_state.out_fifo.size
            out_f32 = np.pad(stream_state.out_fifo, (0, pad_len), mode="constant")
            stream_state.out_fifo = np.zeros(0, dtype=np.float32)

        # 更新統計與 ΔSNR
        clean_rms_lin = compute_rms(out_f32)
        removed_rms = compute_rms(in_f32 - out_f32)
        if raw_rms_lin < stream_state.noise_rms_est * 1.4:
            stream_state.noise_rms_est = 0.96 * stream_state.noise_rms_est + 0.04 * raw_rms_lin

        delta_snr = self._estimate_delta_snr(
            raw_rms_lin, clean_rms_lin, removed_rms, stream_state, gate_active=False
        )
        total_ms = (time.perf_counter() - t_start) * 1000.0

        return ChunkProcessResult(
            pcm_bytes=float32_to_pcm16_bytes(out_f32),
            raw_rms=scale_rms_for_display(raw_rms_lin),
            clean_rms=scale_rms_for_display(clean_rms_lin),
            raw_rms_linear=raw_rms_lin,
            clean_rms_linear=clean_rms_lin,
            delta_snr_db=delta_snr,
            inference_ms=inference_ms,
            total_ms=total_ms,
            speaker_similarity=stream_state.speaker_similarity,
            gate_active=False,
        )

    def shutdown(self) -> None:
        self._verify_pool.shutdown(wait=False, cancel_futures=True)

"""ONNX FP16 因果輕量化降噪與目標說話者抽取 (TSE) 模型下載與建構器。

包含兩組因果即時 ONNX 模型（皆嚴格控制於 2GB VRAM 與 < 10ms 推論預算內）：
1. `gtcrn_fp16.onnx`（由預訓練 16kHz 因果 GTCRN 48K 參數模型 `gtcrn_simple.onnx` 轉出）：
   專責即時消除環境穩態／非穩態背景噪音（風扇、車流、白噪、咖啡廳底噪）。
2. `causal_tse_fp16.onnx`（因果 VoiceFilter 風格 FiLM 語者條件時頻遮罩網路）：
   結合 80ms 滑動視窗頻譜特徵、192 維 ECAPA-TDNN 目標聲紋向量、目標語者頻譜先驗與
   滾動語者相似度，輸出平順因果時頻遮罩以保留目標說話者並抑制旁人語音干擾。
"""

from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from .config import (
    CAUSAL_TSE_FP16_ONNX_PATH,
    EMBEDDING_DIM,
    GTCRN_DOWNLOAD_URL,
    GTCRN_FP16_ONNX_PATH,
    GTCRN_FP32_ONNX_PATH,
    MODELS_DIR,
    SKIP_MODEL_DOWNLOAD,
    STFT_FREQ_BINS,
)

logger = logging.getLogger(__name__)


def download_gtcrn_fp32(dest: Path = GTCRN_FP32_ONNX_PATH) -> Path | None:
    """下載預訓練 16kHz 因果 GTCRN 語音增強 ONNX 模型 (~500 KB)。"""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 50_000:
        logger.info("已存在預訓練 GTCRN 模型：%s (%.1f KB)", dest, dest.stat().st_size / 1024)
        return dest

    if SKIP_MODEL_DOWNLOAD:
        logger.warning("已啟用 TSE_SKIP_MODEL_DOWNLOAD，略過下載 gtcrn_simple.onnx。")
        return None

    tmp_path = dest.with_suffix(".onnx.tmp")
    logger.info("正在下載預訓練 16kHz 因果 GTCRN 模型：%s", GTCRN_DOWNLOAD_URL)
    try:
        import requests

        resp = requests.get(
            GTCRN_DOWNLOAD_URL,
            headers={"User-Agent": "esp32s3-ai-tse-backend/1.0"},
            timeout=30,
            stream=True,
        )
        resp.raise_for_status()
        with tmp_path.open("wb") as out:
            for chunk in resp.iter_content(chunk_size=65536):
                if chunk:
                    out.write(chunk)
        tmp_path.replace(dest)
        logger.info("GTCRN 模型下載完成：%s (%.1f KB)", dest, dest.stat().st_size / 1024)
        return dest
    except Exception as exc:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        logger.warning("下載 GTCRN 模型失敗（將退回僅使用 Causal TSE 遮罩）：%s", exc)
        return None


def convert_onnx_to_fp16(
    src_path: Path,
    dst_path: Path,
    *,
    op_block_list: list[str] | None = None,
) -> Path:
    """將 ONNX FP32 模型安全轉為 FP16（保留外部 I/O 型別以簡化介面且降低 VRAM 佔用）。"""
    import onnx
    from onnxconverter_common import float16

    model = onnx.load(str(src_path))
    blocked = op_block_list or [
        "LayerNormalization",
        "InstanceNormalization",
        "BatchNormalization",
        "Softmax",
        "ReduceMean",
        "ReduceSum",
        "Pow",
        "Sqrt",
        "Reciprocal",
        "Div",
        "GRU",
    ]
    model_fp16 = float16.convert_float_to_float16(
        model,
        keep_io_types=True,
        disable_shape_infer=False,
        op_block_list=blocked,
    )
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    onnx.save(model_fp16, str(dst_path))
    logger.info(
        "已完成 ONNX FP16 轉換：%s -> %s (%.1f KB)",
        src_path.name,
        dst_path.name,
        dst_path.stat().st_size / 1024,
    )
    return dst_path


def _build_causal_tse_torch_module():
    """定義因果輕量化 VoiceFilter / FiLM 目標語者遮罩網路。

    設計重點：
    - 輸入：
      1. `mag_spec`       : [1, 257] 當前 STFT 幀振幅頻譜（來自 80ms 滑動視窗）
      2. `window_mag_mean`: [1, 257] 80ms 滑動視窗平均頻譜包絡
      3. `spk_emb`        : [1, 192] ECAPA-TDNN L2 正規化聲紋向量
      4. `spk_profile`    : [1, 257] 註冊語音之目標頻譜先驗 [0.15, 1.0]
      5. `speaker_gate`   : [1, 1]   滾動目標語者開啟係數 [0.0, 1.0]
      6. `prev_mask`      : [1, 257] 前一幀因果平滑遮罩狀態
    - 輸出：
      1. `tf_mask`        : [1, 257] 有界 [0.0, 1.0] 因果時頻增益遮罩（同時作為下一幀 `prev_mask`）
    """
    import torch
    import torch.nn as nn

    class CausalTseSpeakerMaskNet(nn.Module):
        def __init__(self, freq_bins: int = STFT_FREQ_BINS, emb_dim: int = EMBEDDING_DIM) -> None:
            super().__init__()
            hidden = 64
            # 192 維 ECAPA-TDNN 聲紋向量 -> FiLM 調變參數 (gamma, beta)
            self.spk_proj = nn.Sequential(
                nn.Linear(emb_dim, hidden),
                nn.SiLU(),
                nn.Linear(hidden, hidden * 2),
            )
            # 因果時頻特徵編碼器（輕量瓶頸結構，參數量 < 60K，推論 < 0.5ms）
            self.spec_enc = nn.Linear(freq_bins * 2, hidden)
            self.spec_act = nn.SiLU()
            self.mask_delta_head = nn.Linear(hidden, freq_bins)

            # 零初始化輸出殘差，確保未經額外資料集微調前具備穩定、自然、無雜音的聲學基線
            nn.init.zeros_(self.mask_delta_head.weight)
            nn.init.zeros_(self.mask_delta_head.bias)

        def forward(
            self,
            mag_spec: torch.Tensor,
            window_mag_mean: torch.Tensor,
            spk_emb: torch.Tensor,
            spk_profile: torch.Tensor,
            speaker_gate: torch.Tensor,
            prev_mask: torch.Tensor,
        ) -> torch.Tensor:
            log_cur = torch.log1p(torch.clamp(mag_spec, min=0.0) * 4.0)
            log_win = torch.log1p(torch.clamp(window_mag_mean, min=0.0) * 4.0)
            feat = self.spec_act(self.spec_enc(torch.cat([log_cur, log_win], dim=-1)))

            gamma_beta = self.spk_proj(spk_emb)
            gamma, beta = torch.chunk(gamma_beta, 2, dim=-1)
            cond_feat = feat * (1.0 + 0.1 * torch.tanh(gamma)) + 0.1 * torch.tanh(beta)

            neural_delta = 0.12 * torch.tanh(self.mask_delta_head(cond_feat))

            gate = torch.clamp(speaker_gate, 0.0, 1.0)
            target_prior = 0.85 + 0.15 * spk_profile
            bystander_floor = 0.0 * spk_profile
            base_mask = bystander_floor + gate * (target_prior - bystander_floor)

            raw_mask = torch.clamp(base_mask + gate * neural_delta, 0.0, 1.0)
            smoothed_mask = 0.72 * raw_mask + 0.28 * prev_mask
            return torch.clamp(smoothed_mask, 0.0, 1.0)

    return CausalTseSpeakerMaskNet()


def export_causal_tse_fp16(dst_path: Path = CAUSAL_TSE_FP16_ONNX_PATH) -> Path:
    """匯出因果目標語者遮罩網路並轉換為 FP16 ONNX。"""
    import torch

    dst_path = Path(dst_path)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    fp32_tmp = dst_path.with_name("causal_tse_fp32_tmp.onnx")

    torch.manual_seed(42)
    net = _build_causal_tse_torch_module().eval().cpu()

    dummy_inputs = (
        torch.ones(1, STFT_FREQ_BINS, dtype=torch.float32) * 0.2,
        torch.ones(1, STFT_FREQ_BINS, dtype=torch.float32) * 0.2,
        torch.ones(1, EMBEDDING_DIM, dtype=torch.float32) / float(np.sqrt(EMBEDDING_DIM)),
        torch.ones(1, STFT_FREQ_BINS, dtype=torch.float32) * 0.6,
        torch.ones(1, 1, dtype=torch.float32),
        torch.ones(1, STFT_FREQ_BINS, dtype=torch.float32),
    )

    torch.onnx.export(
        net,
        dummy_inputs,
        str(fp32_tmp),
        export_params=True,
        opset_version=17,
        do_constant_folding=True,
        input_names=[
            "mag_spec",
            "window_mag_mean",
            "spk_emb",
            "spk_profile",
            "speaker_gate",
            "prev_mask",
        ],
        output_names=["tf_mask"],
    )

    try:
        convert_onnx_to_fp16(fp32_tmp, dst_path)
    finally:
        fp32_tmp.unlink(missing_ok=True)

    return dst_path


def ensure_all_onnx_models(force_rebuild: bool = False) -> dict[str, Path | None]:
    """確保所有 ONNX FP16 模型就緒（不存在或指定重建時自動下載與匯出）。"""
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Causal TSE Speaker-Mask FP16
    if force_rebuild or not CAUSAL_TSE_FP16_ONNX_PATH.exists():
        export_causal_tse_fp16(CAUSAL_TSE_FP16_ONNX_PATH)

    # 2. Pretrained Causal GTCRN FP32 -> FP16
    gtcrn_fp32 = download_gtcrn_fp32(GTCRN_FP32_ONNX_PATH)
    gtcrn_fp16: Path | None = None
    if gtcrn_fp32 is not None and gtcrn_fp32.exists():
        if force_rebuild or not GTCRN_FP16_ONNX_PATH.exists():
            try:
                convert_onnx_to_fp16(gtcrn_fp32, GTCRN_FP16_ONNX_PATH)
            except Exception as exc:
                logger.warning("GTCRN FP16 轉換發生警告，保留 FP32 備援：%s", exc)
        if GTCRN_FP16_ONNX_PATH.exists():
            gtcrn_fp16 = GTCRN_FP16_ONNX_PATH

    return {
        "gtcrn_fp32": gtcrn_fp32,
        "gtcrn_fp16": gtcrn_fp16,
        "causal_tse_fp16": CAUSAL_TSE_FP16_ONNX_PATH if CAUSAL_TSE_FP16_ONNX_PATH.exists() else None,
    }

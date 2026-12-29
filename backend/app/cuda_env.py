"""Windows CUDA 12 / cuDNN 9 動態連結庫預載器與 2GB VRAM 安全檢測模組。

關鍵順序（避免 cuDNN 9.1 vs 9.29 跨版 ABI 衝突）：
1. 優先匯入 `torch` 載入其內建自洽之 CUDA 12.1 / cuDNN 9.1 動態庫 (`torch/lib`)。
2. 將 `torch/lib` 置於 DLL 搜尋路徑首位，再將 `nvidia/*/bin`（不含重複之 `cudnn` 目錄）附加於後供 ONNX Runtime GPU 補齊 `cudart`/`cufft`/`nvrtc` 等相依庫。
3. 如此 PyTorch 與 ONNX Runtime `CUDAExecutionProvider` 可於 NVIDIA GeForce MX350 (Pascal `sm_61`) 上零衝突共存。
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import FORCE_CPU, GPU_VRAM_LIMIT_BYTES

logger = logging.getLogger(__name__)

_DLL_HANDLES: list[Any] = []
_INITIALIZED: bool = False


@dataclass(frozen=True)
class ComputeEnvironmentInfo:
    torch_cuda_available: bool
    gpu_name: str
    gpu_vram_total_mb: float
    gpu_compute_capability: str
    ort_providers: list[str]
    ort_using_cuda: bool
    dll_directories_added: list[str]


def _collect_cuda_dll_dirs(*, torch_has_cudnn: bool) -> list[Path]:
    """收集 CUDA DLL 目錄：`torch/lib` 置首，其後附加不衝突之 `nvidia/*/bin`。"""
    torch_dirs: list[Path] = []
    nvidia_dirs: list[Path] = []
    seen: set[str] = set()

    for entry in list(sys.path):
        if not entry:
            continue
        base = Path(entry)
        if not base.is_dir():
            continue

        # 1. PyTorch bundled CUDA 12.1 / cuDNN 9.1 DLLs (highest priority)
        torch_lib = base / "torch" / "lib"
        if torch_lib.is_dir():
            key = str(torch_lib.resolve()).lower()
            if key not in seen:
                seen.add(key)
                torch_dirs.append(torch_lib)

        # 2. Supplementary nvidia-*-cu12 DLLs (e.g. cudart, cufft, nvrtc)
        nvidia_root = base / "nvidia"
        if nvidia_root.is_dir():
            for pkg_dir in sorted(nvidia_root.iterdir()):
                # 當 torch/lib 已提供 cuDNN 9.x 時略過外部 nvidia/cudnn，避免跨小版符號衝突 (WinError 127)
                if torch_has_cudnn and pkg_dir.name.lower() == "cudnn":
                    continue
                for sub in ("bin", "lib"):
                    dll_dir = pkg_dir / sub
                    if dll_dir.is_dir():
                        key = str(dll_dir.resolve()).lower()
                        if key not in seen:
                            seen.add(key)
                            nvidia_dirs.append(dll_dir)

    return torch_dirs + nvidia_dirs


def configure_cuda_runtime() -> list[str]:
    """確保 PyTorch CUDA 與 ONNX Runtime GPU DLL 載入順序一致且零衝突。"""
    global _INITIALIZED
    added: list[str] = []

    # 1. 先匯入 torch，確保其自洽的 torch\lib\cudnn*_9.dll 與 cublas64_12.dll 優先就位
    torch_has_cudnn = False
    try:
        import torch

        torch_lib = Path(torch.__file__).resolve().parent / "lib"
        if (torch_lib / "cudnn64_9.dll").exists():
            torch_has_cudnn = True
    except Exception as exc:
        logger.debug("預先匯入 torch 時略過: %s", exc)

    if os.name == "nt":
        dll_dirs = _collect_cuda_dll_dirs(torch_has_cudnn=torch_has_cudnn)
        current_path = os.environ.get("PATH", "")
        path_parts = current_path.split(os.pathsep) if current_path else []
        lower_existing = {p.lower() for p in path_parts}

        prepend_dirs: list[str] = []
        for d in dll_dirs:
            d_str = str(d.resolve())
            added.append(d_str)
            if hasattr(os, "add_dll_directory"):
                try:
                    handle = os.add_dll_directory(d_str)
                    _DLL_HANDLES.append(handle)
                except OSError:
                    pass
            if d_str.lower() not in lower_existing:
                prepend_dirs.append(d_str)
                lower_existing.add(d_str.lower())

        if prepend_dirs:
            os.environ["PATH"] = os.pathsep.join(prepend_dirs + path_parts)

    if not _INITIALIZED:
        _INITIALIZED = True
        try:
            import onnxruntime as ort

            if hasattr(ort, "preload_dlls") and not torch_has_cudnn:
                try:
                    ort.preload_dlls(directory="")
                except Exception as exc:
                    logger.debug("onnxruntime.preload_dlls('') 略過: %s", exc)
        except ImportError:
            pass

    return added


def get_ort_providers(*, enable_cuda_graph: bool = False) -> list[tuple[str, dict[str, Any]] | str]:
    """回傳受 2GB VRAM 上限保護之 ONNX Runtime Execution Providers 設定。"""
    configure_cuda_runtime()
    if FORCE_CPU:
        return ["CPUExecutionProvider"]

    try:
        import onnxruntime as ort

        avail = ort.get_available_providers()
    except ImportError:
        return ["CPUExecutionProvider"]

    if "CUDAExecutionProvider" in avail:
        cuda_options: dict[str, Any] = {
            "device_id": 0,
            "arena_extend_strategy": "kSameAsRequested",
            "gpu_mem_limit": GPU_VRAM_LIMIT_BYTES,
            "cudnn_conv_algo_search": "HEURISTIC",
            "do_copy_in_default_stream": True,
        }
        if enable_cuda_graph:
            cuda_options["enable_cuda_graph"] = True
        return [("CUDAExecutionProvider", cuda_options), "CPUExecutionProvider"]

    return ["CPUExecutionProvider"]


def inspect_compute_environment() -> ComputeEnvironmentInfo:
    """回報目前筆電 GPU、PyTorch CUDA 與 ONNX Runtime Provider 實況。"""
    dll_dirs = configure_cuda_runtime()

    torch_cuda = False
    gpu_name = "CPU Only"
    vram_mb = 0.0
    compute_cap = "N/A"

    try:
        import torch

        if not FORCE_CPU and torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            torch_cuda = True
            gpu_name = props.name
            vram_mb = round(props.total_memory / (1024 * 1024), 1)
            compute_cap = f"{props.major}.{props.minor}"
    except Exception as exc:
        logger.warning("檢測 PyTorch CUDA 時發生例外: %s", exc)

    ort_providers: list[str] = []
    try:
        import onnxruntime as ort

        ort_providers = list(ort.get_available_providers())
    except Exception as exc:
        logger.warning("檢測 ONNX Runtime Provider 時發生例外: %s", exc)

    return ComputeEnvironmentInfo(
        torch_cuda_available=torch_cuda,
        gpu_name=gpu_name,
        gpu_vram_total_mb=vram_mb,
        gpu_compute_capability=compute_cap,
        ort_providers=ort_providers,
        ort_using_cuda=(not FORCE_CPU and "CUDAExecutionProvider" in ort_providers),
        dll_directories_added=dll_dirs,
    )


def get_gpu_vram_usage_mb() -> dict[str, float]:
    """回報目前 PyTorch CUDA 配置之 VRAM 使用量 (MB)。"""
    try:
        import torch

        if not FORCE_CPU and torch.cuda.is_available():
            return {
                "allocated_mb": round(torch.cuda.memory_allocated(0) / (1024 * 1024), 2),
                "reserved_mb": round(torch.cuda.memory_reserved(0) / (1024 * 1024), 2),
                "max_allocated_mb": round(
                    torch.cuda.max_memory_allocated(0) / (1024 * 1024), 2
                ),
            }
    except Exception:
        pass
    return {"allocated_mb": 0.0, "reserved_mb": 0.0, "max_allocated_mb": 0.0}

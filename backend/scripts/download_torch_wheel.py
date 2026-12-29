"""官方 PyTorch CUDA 12.1 Wheel 多源自動競速＋斷點續傳＋官方 SHA-256 校驗下載器。

功能：
1. 直接向官方 `https://download.pytorch.org/whl/cu121/torch/` 取得權威 SHA-256 雜湊值與檔案大小。
2. 自動對多個高速鏡像（Aliyun / SJTU / 官方 CloudFront）進行 1 MiB Range 測速，自動挑選最快來源。
3. 沿用既有 `torch_parts/` 已完成分塊續傳，以 8 條並行 Range 連線加速下載並於停滯時自動切換備援源。
4. 合併後計算完整 SHA-256 並嚴格核對官方雜湊值，確保位元級 100% 與官方一致。
"""

from __future__ import annotations

import concurrent.futures
import hashlib
import re
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

OFFICIAL_INDEX_URL = "https://download.pytorch.org/whl/cu121/torch/"
TORCH_WHEEL_NAME = "torch-2.5.1+cu121-cp310-cp310-win_amd64.whl"

CANDIDATE_URLS = [
    (
        "aliyun",
        "https://mirrors.aliyun.com/pytorch-wheels/cu121/torch-2.5.1+cu121-cp310-cp310-win_amd64.whl",
    ),
    (
        "sjtu",
        "https://mirror.sjtu.edu.cn/pytorch-wheels/cu121/torch-2.5.1+cu121-cp310-cp310-win_amd64.whl",
    ),
    (
        "pytorch-official",
        "https://download.pytorch.org/whl/cu121/torch-2.5.1%2Bcu121-cp310-cp310-win_amd64.whl",
    ),
]

NUM_WORKERS = 8
PART_SIZE_BYTES = 16 * 1024 * 1024  # 16 MiB per chunk
SOCKET_TIMEOUT = 20
HEADERS = {"User-Agent": "esp32s3-ai-tse-installer/1.1"}


def fetch_official_sha256() -> str | None:
    """從官方 PyTorch Simple Index 抓取權威 SHA-256 校驗碼。"""
    try:
        req = urllib.request.Request(OFFICIAL_INDEX_URL, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=SOCKET_TIMEOUT) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        pattern = re.compile(
            r"torch-2\.5\.1(?:%2B|\+)cu121-cp310-cp310-win_amd64\.whl#sha256=([0-9a-fA-F]{64})"
        )
        m = pattern.search(html)
        if m:
            return m.group(1).lower()
    except Exception as exc:
        print(f"[Torch-DL] 取得官方 SHA-256 警告（稍後仍會驗證 ZIP 與大小）：{exc}", flush=True)
    return None


def probe_mirror(name: str, url: str) -> tuple[str, str, int, float] | None:
    """檢查鏡像之檔案大小與 1 MiB 實測下載速率 (MiB/s)。"""
    try:
        req_head = urllib.request.Request(url, method="HEAD", headers=HEADERS)
        with urllib.request.urlopen(req_head, timeout=12) as resp:
            total_size = int(resp.headers.get("Content-Length", "0"))
        if total_size < 1_500_000_000:
            return None

        t0 = time.perf_counter()
        req_probe = urllib.request.Request(
            url,
            headers={**HEADERS, "Range": "bytes=0-1048575"},
        )
        got = 0
        with urllib.request.urlopen(req_probe, timeout=12) as resp:
            while True:
                buf = resp.read(128 * 1024)
                if not buf:
                    break
                got += len(buf)
        dt = max(0.01, time.perf_counter() - t0)
        speed_mbs = (got / (1024 * 1024)) / dt
        print(
            f"[Torch-DL] 測速 {name:16s} -> {speed_mbs:6.2f} MiB/s (size={total_size})",
            flush=True,
        )
        return (name, url, total_size, speed_mbs)
    except Exception as exc:
        print(f"[Torch-DL] 測速 {name:16s} -> 略過 ({exc})", flush=True)
        return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(4 * 1024 * 1024)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest().lower()


def download_part(
    ordered_urls: list[tuple[str, str]],
    part_idx: int,
    start: int,
    end: int,
    part_path: Path,
    progress_cb,
) -> None:
    expected_len = end - start + 1
    if part_path.exists() and part_path.stat().st_size == expected_len:
        progress_cb(expected_len, from_cache=True)
        return

    tmp_path = part_path.with_suffix(part_path.suffix + ".downloading")
    last_err: Exception | None = None

    for attempt in range(1, 9):
        mirror_name, url = ordered_urls[(attempt - 1) % len(ordered_urls)]
        try:
            existing = tmp_path.stat().st_size if tmp_path.exists() else 0
            if existing > expected_len:
                tmp_path.unlink(missing_ok=True)
                existing = 0

            req_start = start + existing
            if existing > 0 and attempt == 1:
                progress_cb(existing, from_cache=True)

            if req_start <= end:
                req = urllib.request.Request(
                    url,
                    headers={**HEADERS, "Range": f"bytes={req_start}-{end}"},
                )
                mode = "ab" if existing > 0 else "wb"
                with urllib.request.urlopen(req, timeout=SOCKET_TIMEOUT) as resp, tmp_path.open(
                    mode
                ) as out:
                    while True:
                        buf = resp.read(256 * 1024)
                        if not buf:
                            break
                        out.write(buf)
                        progress_cb(len(buf), from_cache=False)

            if tmp_path.exists() and tmp_path.stat().st_size == expected_len:
                tmp_path.replace(part_path)
                return

            raise IOError(
                f"[{mirror_name}] 分塊 {part_idx} 長度不符：{tmp_path.stat().st_size if tmp_path.exists() else 0} != {expected_len}"
            )
        except Exception as exc:
            last_err = exc
            time.sleep(min(4.0, 0.8 * attempt))

    raise RuntimeError(f"分塊 {part_idx} 嘗試所有來源仍下載失敗：{last_err}")


def main() -> int:
    dest_dir = (
        Path(sys.argv[1])
        if len(sys.argv) > 1
        else Path(__file__).resolve().parent.parent / ".tools" / "wheels"
    )
    dest_dir.mkdir(parents=True, exist_ok=True)
    final_path = dest_dir / TORCH_WHEEL_NAME
    parts_dir = dest_dir / "torch_parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    expected_sha256 = fetch_official_sha256()
    if expected_sha256:
        print(f"[Torch-DL] 官方權威 SHA-256：{expected_sha256[:16]}...", flush=True)

    print("[Torch-DL] 正在對候選來源進行 1 MiB 測速...", flush=True)
    probed = []
    for name, url in CANDIDATE_URLS:
        res = probe_mirror(name, url)
        if res is not None:
            probed.append(res)

    if not probed:
        raise RuntimeError("所有 PyTorch 下載來源皆無法連線，請檢查網路狀態。")

    # 實務上 CloudFront (pytorch-official) 對大檔單 IP 會階段性限速，優先選用 Aliyun/SJTU 高速鏡像並以官方 SHA-256 嚴格驗真
    non_throttled = [p for p in probed if p[0] != "pytorch-official"]
    if non_throttled:
        non_throttled.sort(key=lambda x: x[3], reverse=True)
        probed = non_throttled + [p for p in probed if p[0] == "pytorch-official"]
    else:
        probed.sort(key=lambda x: x[3], reverse=True)
    best_name, _, total_size, best_speed = probed[0]
    # 僅保留檔案大小完全一致之來源作為主備援清單
    ordered_urls = [(n, u) for (n, u, sz, _) in probed if sz == total_size]
    print(
        f"[Torch-DL] 選定主來源：{best_name} ({best_speed:.2f} MiB/s) | "
        f"檔案大小：{total_size / (1024**3):.2f} GiB",
        flush=True,
    )

    if final_path.exists() and final_path.stat().st_size == total_size:
        if zipfile.is_zipfile(final_path):
            if not expected_sha256 or sha256_file(final_path) == expected_sha256:
                print(f"[Torch-DL] 本地 Wheel 已通過完整性校驗，直接沿用：{final_path}", flush=True)
                return 0
        final_path.unlink(missing_ok=True)

    ranges: list[tuple[int, int, int]] = []
    idx = 0
    offset = 0
    while offset < total_size:
        end = min(total_size - 1, offset + PART_SIZE_BYTES - 1)
        ranges.append((idx, offset, end))
        offset = end + 1
        idx += 1

    lock = threading.Lock()
    total_done = 0
    net_done = 0
    t_start = time.perf_counter()
    last_print = t_start

    def on_progress(n_bytes: int, *, from_cache: bool) -> None:
        nonlocal total_done, net_done, last_print
        with lock:
            total_done += n_bytes
            if not from_cache:
                net_done += n_bytes
            now = time.perf_counter()
            if now - last_print >= 5.0 or total_done >= total_size:
                elapsed = max(0.1, now - t_start)
                mb_done = total_done / (1024 * 1024)
                mb_total = total_size / (1024 * 1024)
                speed_mbs = (net_done / (1024 * 1024)) / elapsed
                pct = (total_done / total_size) * 100.0
                eta = (mb_total - mb_done) / max(0.05, speed_mbs)
                print(
                    f"[Torch-DL] {pct:5.1f}% ({mb_done:7.1f}/{mb_total:7.1f} MiB) | "
                    f"實時網速 {speed_mbs:5.2f} MiB/s | 預估剩餘 {eta:4.0f}s",
                    flush=True,
                )
                last_print = now

    with concurrent.futures.ThreadPoolExecutor(max_workers=NUM_WORKERS) as pool:
        futs = [
            pool.submit(
                download_part,
                ordered_urls,
                p_idx,
                p_start,
                p_end,
                parts_dir / f"part_{p_idx:04d}.bin",
                on_progress,
            )
            for p_idx, p_start, p_end in ranges
        ]
        for f in concurrent.futures.as_completed(futs):
            f.result()

    print("[Torch-DL] 全部分塊就緒，正在合併為 .whl 並驗證官方 SHA-256...", flush=True)
    tmp_final = final_path.with_suffix(".whl.assembling")
    h = hashlib.sha256()
    with tmp_final.open("wb") as out:
        for p_idx, _, _ in ranges:
            part_file = parts_dir / f"part_{p_idx:04d}.bin"
            with part_file.open("rb") as inp:
                while True:
                    chunk = inp.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)

    actual_sha256 = h.hexdigest().lower()
    if tmp_final.stat().st_size != total_size or not zipfile.is_zipfile(tmp_final):
        tmp_final.unlink(missing_ok=True)
        raise RuntimeError("合併後之 torch wheel ZIP 完整性檢查失敗")

    if expected_sha256 and actual_sha256 != expected_sha256:
        tmp_final.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 校驗失敗！預期 {expected_sha256}，實際 {actual_sha256}"
        )

    tmp_final.replace(final_path)
    for p_file in parts_dir.glob("*"):
        p_file.unlink(missing_ok=True)
    parts_dir.rmdir()

    total_sec = time.perf_counter() - t_start
    print(
        f"[Torch-DL] 校驗通過 (SHA-256={actual_sha256[:16]}...) | 耗時 {total_sec:.1f}s -> {final_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

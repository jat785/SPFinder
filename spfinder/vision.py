import os
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .assets import installed
from .storage import awaiting_count, config, db, put


def encode(cfg, report):
    n = awaiting_count()
    if not n:
        return
    if not installed(cfg.model_file):
        raise RuntimeError("缺少有效视觉模型，请在设置中下载")
    report(f"准备提取 {n} 张图片的视觉特征")
    # The short-lived worker owns the inference session and CUDA context.
    temp = str(Path(cfg.cache_dir) / "temp")
    args = ["--worker"] if getattr(sys, "frozen", False) else ["-m", "spfinder.vision"]
    result = subprocess.run(
        [sys.executable, *args, cfg.device, str(cfg.minutes)],
        env={
            **os.environ,
            "TMPDIR": temp,
            "TEMP": temp,
            "TMP": temp,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "CUDA_CACHE_PATH": str(Path(cfg.cache_dir) / "cuda"),
        },
        check=False,
        timeout=cfg.minutes * 60 + 30,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise RuntimeError("视觉模型运行失败 " + result.stderr[-600:])
    report("特征已保存，正在进行个人排序")


def create_session(device):
    model = config().model_file
    if not installed(model):
        raise RuntimeError("请在设置中安装有效的视觉模型")
    import onnxruntime as ort

    opts = ort.SessionOptions()
    threads = os.environ.get("SPF_CPU_THREADS")
    if threads is not None:
        if not threads.isdecimal() or int(threads) < 1:
            raise ValueError("SPF_CPU_THREADS 必须是正整数")
        opts.intra_op_num_threads = int(threads)
    else:
        opts.intra_op_num_threads = min(4, os.cpu_count() or 1)
    gpu = device != "cpu"
    if gpu:
        if "CUDAExecutionProvider" not in ort.get_available_providers():
            raise RuntimeError("尚未安装 GPU 推理组件，请选择 CPU 或按说明安装 GPU 版")
        ort.preload_dlls(directory="")
    provider = "CUDAExecutionProvider" if gpu else "CPUExecutionProvider"
    session = ort.InferenceSession(str(model), sess_options=opts, providers=[provider])
    if provider not in session.get_providers():
        raise RuntimeError("无法启动指定推理设备 " + provider)
    return session


def read_pixels(filename):
    with Image.open(filename) as raw:
        im = ImageOps.exif_transpose(raw).convert("RGB")
        return np.asarray(
            im.resize((224, 224), Image.Resampling.BILINEAR), dtype=np.float32
        )


def embed(session, images):
    pixels = np.stack(images).transpose(0, 3, 1, 2) / 127.5 - 1
    vec = session.run(["pooler_output"], {"pixel_values": pixels})[0]
    vec /= np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-8)
    if not np.isfinite(vec).all():
        raise RuntimeError("无效图像向量")
    return [v.astype("<f4").tobytes() for v in vec]


def worker(device, minutes):
    end = time.monotonic() + minutes * 60
    gpu = device != "cpu"
    preview = config().preview_dir
    session = create_session(device)
    done = 0
    while time.monotonic() < end:
        with db() as c:
            batch = c.execute(
                "SELECT id,thumb,status,original FROM pictures WHERE vector IS NULL AND status IN ('seed','pool') ORDER BY id LIMIT ?",
                (16 if gpu else 6,),
            ).fetchall()
        if not batch:
            break
        valid = []
        images = []
        for row in batch:
            try:
                filename = (
                    row["original"]
                    if row["status"] == "seed"
                    else preview / row["thumb"]
                )
                images.append(read_pixels(filename))
                valid.append(row)
            except (OSError, ValueError, Image.DecompressionBombError):
                with db() as c:
                    c.execute(
                        "UPDATE pictures SET status='broken' WHERE id=?", (row["id"],)
                    )
        if not valid:
            continue
        vec = embed(session, images)
        with db() as c:
            c.executemany(
                "UPDATE pictures SET vector=? WHERE id=?",
                [(v, r["id"]) for v, r in zip(vec, valid)],
            )
        for row in valid:
            if row["status"] == "seed":
                (preview / row["thumb"]).unlink(missing_ok=True)
        done += len(valid)
        put("progress", f"已提取视觉特征 · {done} 张")


if __name__ == "__main__":
    if sys.argv[1] not in ("cpu", "cuda"):
        raise SystemExit("仅支持 CPU 和 GPU (CUDA)")
    if sys.platform == "linux":
        import ctypes
        import signal

        ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
    worker(sys.argv[1], int(sys.argv[2]))

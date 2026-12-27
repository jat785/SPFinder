"""Frozen PixAI weights, batch encoding and safe publication of feature records."""

import base64
import hashlib
import io
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from . import personal, storage

RUNTIME = storage.LOCAL / "runtime/bin/python"
CHECKS = {
    "config.json": "f8a19b38661c37dc5fd519f2137be70f6f897972021b4ebc17b7d35a0e27b9dd",
    "tagger_pipeline.py": "3431279fdfff234f62664999fc1fe6bb20f1e8756f7435d0e165ebd4456f7fcd",
    "model.safetensors": "f29e475205cbcbc25b52a075840c7809d6215be15f45375113ba09c49bf90292",
}
device_lock = threading.Lock()


@lru_cache(maxsize=8)
def checked(path, stamp):
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest() == CHECKS[path.name]


def installed():
    try:
        return RUNTIME.is_file() and all(
            not p.is_symlink() and checked(p, (p.stat().st_ctime_ns, p.stat().st_size))
            for p in (personal.MODEL_DIR / k for k in CHECKS)
        )
    except OSError:
        return False


def jpeg(img):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=89)
    return buf.getvalue()


def source(row, preview):
    if row["id"] < 0:
        return row["image"]
    name = row["thumb"]
    if name and Path(name).name == name and name.endswith(".jpg"):
        p = preview / name
        if p.is_file() and not p.is_symlink():
            return p.read_bytes()
    for filename in (
        row["exported"],
        row["original"] if row["site"] == "本地" else None,
    ):
        if filename and Path(filename).is_absolute() and Path(filename).is_file():
            with Image.open(filename) as im:
                if im.width * im.height > 80_000_000:
                    raise ValueError("图片尺寸过大")
                img = ImageOps.exif_transpose(im).convert("RGB")
                img.thumbnail((1000, 1000))
                return jpeg(img)
    raise FileNotFoundError()


def worker_env():
    cache = storage.DATA / "engine"
    cache.mkdir(parents=True, exist_ok=True, mode=0o700)
    return {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_HOME": str(cache / "hf"),
        "TORCH_HOME": str(cache / "torch"),
        "XDG_CACHE_HOME": str(cache),
        "CUDA_CACHE_PATH": str(cache / "nv"),
    }


@contextmanager
def encoder(device):
    if not installed():
        raise RuntimeError("PixAI 本地模型或运行环境缺失，请检查 .local-v2")
    env = worker_env()
    with device_lock, (storage.DATA / "engine/pixai.log").open("wb") as err:
        proc = subprocess.Popen(
            [
                str(RUNTIME),
                "-u",
                str(Path(__file__).with_name("pix_worker.py")),
                device,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=err,
            env=env,
        )
        try:
            ready = proc.stdout.readline().strip()
            if not ready.startswith(b"READY "):
                raise RuntimeError("PixAI 加载失败，请检查本地运行日志")

            def apply(data):
                proc.stdin.write(base64.b64encode(data) + b"\n")
                proc.stdin.flush()
                raw = proc.stdout.readline()
                if not raw:
                    raise RuntimeError("PixAI 进程中断，请检查运行日志")
                result = np.frombuffer(base64.b64decode(raw), dtype="<f4")
                return result[: personal.DIM], result[personal.DIM :]

            yield apply
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()


def pending(c, kind):
    if kind == "manual":
        return c.execute(
            "SELECT -id AS id,'manual' status FROM manual WHERE vector IS NULL AND error IS NULL ORDER BY changed"
        ).fetchall()
    allowed = {
        "bootstrap": "('kept','feedback','rejected','seed','pool','pending')",
        "collect": "('seed','pool')",
        "decided": "('kept','feedback','rejected')",
    }[kind]
    return c.execute(
        "SELECT id,thumb,exported,original,site,status FROM pictures "
        f"WHERE vector IS NULL AND status IN {allowed} "
        "AND id NOT IN (SELECT item FROM missing_picture) ORDER BY status='pool',id"
    ).fetchall()


def encode(cfg, report, kind="collect", stop=None):
    end = time.monotonic() + cfg.minutes * 60
    with storage.db() as c:
        batch = pending(c, kind)
    if not batch:
        return
    report(f"PixAI · 准备分析 {len(batch)} 张")
    done = missed = 0
    with encoder(cfg.device) as extract:
        for row in batch:
            if time.monotonic() > end or (stop and stop.is_set()):
                break
            key = row["id"]
            # Read only the current manual image. Large imports must not load all JPEGs.
            if key < 0:
                with storage.db() as c:
                    row = c.execute(
                        "SELECT -id AS id, image, 'manual' AS status FROM manual "
                        "WHERE id=? AND vector IS NULL AND error IS NULL",
                        (-key,),
                    ).fetchone()
                if not row:
                    continue
            elif row["status"] not in ("pool", "seed"):
                with storage.db() as c:
                    if not c.execute(
                        "SELECT 1 FROM pictures WHERE id=? AND vector IS NULL "
                        "AND status NOT IN ('deleted','skipped')",
                        (key,),
                    ).fetchone():
                        continue
            try:
                data = source(row, cfg.preview_dir)
                with Image.open(io.BytesIO(data)) as check:
                    check.verify()
            except (OSError, ValueError, Image.DecompressionBombError):
                with storage.db() as c:
                    if key < 0:
                        c.execute(
                            "UPDATE manual SET error='图片无法读取' WHERE id=?", (-key,)
                        )
                    elif row["status"] == "pool":
                        c.execute(
                            "UPDATE pictures SET status='broken' WHERE id=? AND status='pool'",
                            (key,),
                        )
                    else:
                        c.execute(
                            "INSERT OR IGNORE INTO missing_picture VALUES(?)", (key,)
                        )
                missed += 1
                continue
            vec, probs = extract(data)
            with storage.db() as c:
                done += int(personal.save_features(c, key, vec, probs))
            if done % 25 == 0 or done == 1:
                report(f"PixAI · 已分析 {done} 张，缺少素材 {missed} 张")
                if kind == "bootstrap" and (done == 1 or done % 250 == 0):
                    personal.refit()
    personal.refit()
    report(f"PixAI · 新增 {done} 张，缺少素材 {missed} 张")


if __name__ == "__main__":
    assert storage.V2
    storage.init()
    cfg = storage.config()
    encode(cfg, lambda m: print(m, flush=True), "bootstrap")
    storage.put("progress", "个人模型已训练 · 可以生成推荐")

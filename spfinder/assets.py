"""Local model validation, explicit installation and cache relocation."""

import hashlib
import logging
import os
import shutil
import stat
import tempfile
from contextlib import ExitStack
from functools import lru_cache
from pathlib import Path

from . import storage
from .sources import request

URL = (
    "https://huggingface.co/onnx-community/siglip2-base-patch16-224-ONNX/"
    "resolve/dedd1e35000301332db9d8d769b3c0f9d5af72ad/onnx/vision_model.onnx"
)
SHA256 = "c0573e3f4140c3a7c4e9cc5912bd6b26a033b46a6a8e8af26cbea262b163bcad"
SIZE = 371807752
CHUNK = 1024 * 1024
CONFLICT = "目标目录里的 vision.onnx 未通过校验，请移走该文件或更换目录，不会覆盖。"


class ModelError(ValueError):
    """Safe model validation messages for the local UI."""


def matches_digest(path, expected):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == expected


@lru_cache(maxsize=8)
def _verified_weight(path, stamp, expected):
    return matches_digest(path, expected)


def verified(path, size, expected):
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size != size:
            return False
        # Rapid same-size writes can have identical Windows timestamps.
        # Only cache large weights. Always read metadata and tokenizer files.
        if size < 16 * CHUNK:
            return matches_digest(path, expected)
        stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
        return _verified_weight(path, stamp, expected)
    except OSError:
        return False


def installed(path):
    return verified(path, SIZE, SHA256)


def install(path, chunks, progress, *, size=None, expected=None):
    size = SIZE if size is None else size
    expected = SHA256 if expected is None else expected
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".model-", suffix=".part", delete_on_close=False
    ) as f:
        digest = hashlib.sha256()
        received = 0
        for chunk in chunks:
            received += len(chunk)
            if received > size:
                raise ModelError("模型文件过大，安装已取消")
            f.write(chunk)
            digest.update(chunk)
            progress(received)
        if received != size or digest.hexdigest() != expected:
            raise ModelError("模型不完整或 SHA-256 校验失败，请重试")
        f.flush()
        os.fsync(f.fileno())
        # Publish only verified bytes, without replacing a concurrently created file.
        f.close()
        os.link(f.name, path)


def needs_install(path):
    if installed(path):
        return False
    if os.path.lexists(path):
        raise ModelError(CONFLICT)
    return True


def download(cfg, progress):
    if not needs_install(cfg.model_file):
        return
    with request(URL, proxy=cfg.proxy, stream=True, timeout=(10, 45)) as response:
        response.raise_for_status()
        install(cfg.model_file, response.iter_content(CHUNK), progress)


def reuse_model(source, target):
    if not needs_install(target):
        return
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if installed(source):
        with source.open("rb") as f:
            install(target, iter(lambda: f.read(CHUNK), b""), lambda n: None)


def copy_previews(conn, source, target, rollback):
    """Only copy previews referenced by this library. Never merge unrelated files."""
    if source.is_symlink() or target.is_symlink():
        raise ValueError("预览目录不能是符号链接")
    copied = []
    for (name,) in conn.execute(
        "SELECT DISTINCT thumb FROM pictures WHERE thumb IS NOT NULL"
    ):
        if Path(name).name != name or not name.endswith(".jpg"):
            raise ValueError("预览文件名无效")
        src, dst = source / name, target / name
        if src.is_symlink() or dst.is_symlink():
            raise ValueError("预览文件不能是符号链接")
        if not src.is_file():
            if dst.exists():
                raise ValueError(f"目标缓存存在冲突文件：{name}，请选择空目录")
            continue
        if dst.exists():
            if (
                not dst.is_file()
                or dst.stat().st_size != src.stat().st_size
                or dst.read_bytes() != src.read_bytes()
            ):
                raise ValueError(f"目标缓存存在冲突文件：{name}，请选择空目录")
        else:
            with (
                tempfile.NamedTemporaryFile(dir=target, delete_on_close=False) as tmp,
                src.open("rb") as f,
            ):
                shutil.copyfileobj(f, tmp)
                tmp.close()
                os.link(tmp.name, dst)
                rollback.callback(dst.unlink, missing_ok=True)
        copied.append(src)
    return copied


def apply_config(cfg):
    cfg.validate_paths()
    old = storage.config()
    storage.prepare_cache(cfg)
    moved = []
    with ExitStack() as rollback:
        if old.preview_dir.exists() and not old.preview_dir.samefile(cfg.preview_dir):
            with storage.db() as c:
                moved = copy_previews(c, old.preview_dir, cfg.preview_dir, rollback)
        if not storage.V2:
            reuse_model(old.model_file, cfg.model_file)
        storage.save_config(cfg)
        rollback.pop_all()
    for src in moved:
        try:
            src.unlink()
        except OSError:
            logging.getLogger(__name__).warning("已切换缓存，但未能清理旧预览：%s", src)

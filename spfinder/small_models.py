"""Download only the selected official model. Inference never fetches files."""

import argparse
import os
import shutil
import stat
import threading
from pathlib import Path

import requests

from . import assets, sources, storage
from .small_weights import FILES, REVISIONS

_lock = threading.Lock()
_download = {"active": False, "model": "", "received": 0, "total": 0, "error": ""}


def directory(model):
    return storage.MODELS / f"qwen3-vl-2b-{model}"


def installed(model):
    root = directory(model)
    return not root.is_symlink() and all(
        assets.verified(root / name, size, sha)
        for name, (size, sha) in FILES[model].items()
    )


def present(model):
    # Polling should not hash gigabytes of unused weights. Validate before enabling and loading.
    root = directory(model)
    try:
        if root.is_symlink():
            return False
        for name, (size, _) in FILES[model].items():
            info = (root / name).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                return False
        return True
    except OSError:
        return False


def status():
    return {**_download, "present": [model for model in FILES if present(model)]}


def install(model, proxy=None, source=None, report=lambda n: None):
    root = directory(model)
    if root.is_symlink():
        raise assets.ModelError("模型目录不能是符号链接")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    base = f"https://huggingface.co/Qwen/Qwen3-VL-2B-{model.title()}/resolve/{REVISIONS[model]}"
    received = 0
    for name, (size, sha) in FILES[model].items():
        target = root / name
        if not assets.verified(target, size, sha):
            if os.path.lexists(target):
                raise assets.ModelError(f"{name} 校验失败，请先移走冲突文件")
            if shutil.disk_usage(root).free < size:
                raise assets.ModelError("可用磁盘空间不足，请清理空间后重试")

            def progress(n, offset=received):
                report(offset + n)

            if source is None:
                with sources.request(
                    f"{base}/{name}", proxy=proxy, stream=True, timeout=(15, 120)
                ) as response:
                    response.raise_for_status()
                    assets.install(
                        target,
                        response.iter_content(assets.CHUNK),
                        progress,
                        size=size,
                        expected=sha,
                    )
            else:
                with (source / name).open("rb") as stream:
                    assets.install(
                        target,
                        iter(lambda: stream.read(assets.CHUNK), b""),
                        progress,
                        size=size,
                        expected=sha,
                    )
        received += size
        report(received)


def _run(model, proxy):
    try:
        install(model, proxy=proxy, report=lambda n: _download.update(received=n))
    except requests.RequestException as exc:
        _download["error"] = sources.network_error(exc)
    except assets.ModelError as exc:
        _download["error"] = str(exc)
    except OSError:
        _download["error"] = "模型安装失败，请检查磁盘空间、目录权限及网络后重试"
    finally:
        _download["active"] = False
        _lock.release()


def start(model, proxy):
    if not _lock.acquire(blocking=False):
        return False
    try:
        _download.update(
            active=True,
            model=model,
            received=0,
            total=sum(size for size, _ in FILES[model].values()),
            error="",
        )
        threading.Thread(target=_run, args=(model, proxy), daemon=False).start()
        return True
    except BaseException:
        _download["active"] = False
        _lock.release()
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=FILES)
    parser.add_argument("--from-dir", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    if not storage.V2:
        parser.error("请先安装个人版")
    install(args.model, source=args.from_dir)
    print("已安装，请到「设置」选择备注分析模型并保存。")

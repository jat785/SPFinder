"""Explicitly install the pinned PixAI revision. No model code executes here."""

import argparse
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

import requests

from . import personal, pixai

REVISION = "9fe10addf9326e292da8a85a98ea74cd91b41771"
BASE = f"https://huggingface.co/pixai-labs/pixai-tagger-v1.0/resolve/{REVISION}"


def matches(path, expected):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def install(source=None):
    destination = personal.MODEL_DIR
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as temp:
        updates = []
        for name, expected in pixai.CHECKS.items():
            target = destination / name
            if matches(target, expected):
                continue
            if target.exists() or target.is_symlink():
                raise RuntimeError(f"{target} 已存在但校验未通过，请先检查该文件")
            path = Path(temp) / name
            if source is not None:
                shutil.copyfile(source / name, path)
            else:
                print(f"正在从 Hugging Face 下载 {name}", flush=True)
                with requests.get(
                    f"{BASE}/{name}", stream=True, timeout=(15, 120)
                ) as response:
                    response.raise_for_status()
                    with path.open("xb") as out:
                        for chunk in response.iter_content(1024 * 1024):
                            out.write(chunk)
            if not matches(path, expected):
                raise RuntimeError(f"{name} 的 SHA-256 不匹配，已取消安装")
            updates.append((path, target))
        for path, target in updates:
            os.link(path, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-dir", type=Path, help="使用已下载的固定版本文件")
    args = parser.parse_args()
    os.umask(0o077)
    install(args.from_dir)


if __name__ == "__main__":
    main()

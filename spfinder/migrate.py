"""Explicit, one-time import from the pre-XDG Linux layout, with the service stopped."""

import os
import sqlite3
import tempfile
from contextlib import ExitStack, closing

from . import assets, storage


def migrate():
    old = storage.ROOT / "var"
    source = old / "index.db"
    target = storage.DATA / "index.db"
    if storage.MODE != "user" or not source.is_file() or source.is_symlink():
        raise ValueError("只能在普通用户模式从旧版 var/index.db 导入")
    if os.path.lexists(target) or os.path.lexists(storage.CONFIG):
        raise ValueError("已有用户数据库或配置，拒绝覆盖")
    storage.DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    cfg = storage.Config()
    storage.prepare_cache(cfg)
    with (
        ExitStack() as rollback,
        tempfile.NamedTemporaryFile(dir=storage.DATA, delete_on_close=False) as tmp,
    ):
        tmp.close()
        with (
            closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
            closing(sqlite3.connect(tmp.name)) as dst,
        ):
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("旧数据库未通过完整性检查")
            assets.copy_previews(dst, old / "previews", cfg.preview_dir, rollback)
        assets.reuse_model(storage.ROOT / "models/vision.onnx", cfg.model_file)
        private = old / "pixiv_refresh_token"
        # Relocate the private file without reading it or duplicating its contents.
        move_private = private.is_file() and not private.is_symlink()
        if move_private:
            dest = storage.DATA / private.name
            os.link(private, dest)
            rollback.callback(dest.unlink, missing_ok=True)
        os.link(tmp.name, target)
        rollback.pop_all()
    storage.init()
    if move_private:
        private.unlink()


if __name__ == "__main__":
    os.umask(0o077)
    migrate()
    print("已导入旧版数据，旧数据库、预览和模型保留供回滚。")

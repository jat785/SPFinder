"""Explicit one-time copy of the frozen local library, without writing legacy files."""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from . import storage


def migrate():
    if storage.MODE != "personal":
        raise RuntimeError("请在独立的本地新版环境中迁移")
    target = storage.DATA
    if target.exists():
        raise RuntimeError("新版目录已存在，不会覆盖")
    os.umask(0o077)
    src = storage.xdg("XDG_DATA_HOME", ".local/share")
    src_cfg = storage.xdg("XDG_CONFIG_HOME", ".config") / "config.json"
    cfg = storage.Config.from_saved(json.loads(src_cfg.read_text()))
    old = cfg.preview_dir
    cfg.device = "cuda"
    cfg.cache_dir = str(storage.CACHE)
    cfg.model_dir = str(storage.MODELS)
    wal = src / "index.db-wal"
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("请先关闭旧版并完成 WAL 写回")
    target.mkdir(mode=0o700, parents=True)
    storage.prepare_cache(cfg)
    with (
        closing(
            sqlite3.connect(
                (src / "index.db").as_uri() + "?immutable=1&mode=ro", uri=True
            )
        ) as db,
        storage.db() as c,
    ):
        db.backup(c)
        if c.execute("SELECT count(*) FROM export_queue").fetchone()[0]:
            raise RuntimeError("旧版仍有导出任务")
        c.execute("UPDATE pictures SET vector=NULL")
        c.execute("DELETE FROM meta WHERE k IN ('progress','awaiting_encoder','retry')")
        for r in c.execute(
            "SELECT thumb,status FROM pictures WHERE status NOT IN ('deleted','skipped')"
        ):
            name = r["thumb"]
            if not name or Path(name).name != name or not name.endswith(".jpg"):
                continue
            for folder in (old, storage.ROOT / "var/previews"):
                file = folder / name
                if file.is_file() and not file.is_symlink():
                    shutil.copyfile(file, cfg.preview_dir / name)
                    break
    token = src / "pixiv_refresh_token"
    if token.is_file():
        storage.write_private(target / token.name, token.read_text())
    storage.save_config(cfg)
    storage.init()


if __name__ == "__main__":
    migrate()

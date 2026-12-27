import json
import logging
import os
import sqlite3
import stat
import sys
import tempfile
from collections import Counter
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]


def xdg(variable, fallback):
    path = Path(os.environ.get(variable, ""))
    return (path if path.is_absolute() else Path.home() / fallback) / "SPFinder"


INSTALL_DIR = (
    Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT
)

LOCAL = ROOT / ".local-v2"
V2 = (
    os.environ.get(
        "SPF_V2",
        "0"
        if os.environ.get("SPF_DATA")
        or getattr(sys, "frozen", False)
        or not LOCAL.exists()
        else "1",
    )
    == "1"
)

if os.environ.get("SPF_DATA"):
    MODE = "isolated"
    DATA = (ROOT / os.environ["SPF_DATA"]).resolve()
    if not DATA.is_relative_to(ROOT) or DATA == ROOT:
        raise RuntimeError("隔离测试数据必须放在项目子目录中")
    CONFIG = DATA / "config.json"
    MODELS, CACHE = DATA / "models", DATA / "cache"
elif V2:
    MODE = "personal"
    DATA = LOCAL / "data"
    CONFIG = DATA / "config.json"
    MODELS, CACHE = LOCAL / "models", DATA / "cache"
elif (INSTALL_DIR / "portable.flag").is_file() or os.name == "nt":
    if (INSTALL_DIR / "portable.flag").is_file():
        MODE = "portable"
        base = INSTALL_DIR / "userdata"
    else:
        MODE = "user"
        base = xdg("LOCALAPPDATA", "AppData/Local")
    DATA = base / "data"
    CONFIG = base / "config/config.json"
    MODELS, CACHE = base / "models", base / "cache"
else:
    MODE = "user"
    DATA = xdg("XDG_DATA_HOME", ".local/share")
    CONFIG = xdg("XDG_CONFIG_HOME", ".config") / "config.json"
    MODELS = DATA / "models"
    CACHE = xdg("XDG_CACHE_HOME", ".cache")


SITES = {
    "Danbooru": "danbooru.donmai.us",
    "Yande.re": "yande.re",
    "Konachan": "konachan.net",
    "Pixiv": "www.pixiv.net",
}


class Config(BaseModel):
    favorites: list[str] = []
    incoming: str = ""
    output: str = Field(default_factory=lambda: str(DATA / "exports"))
    model_dir: str = Field(default_factory=lambda: str(MODELS))
    cache_dir: str = Field(default_factory=lambda: str(CACHE))
    sites: list[Literal["Danbooru", "Yande.re", "Konachan", "Pixiv"]] = [
        "Danbooru",
        "Yande.re",
    ]
    network: Literal["proxy", "direct"] = "direct"
    proxy_url: str = Field("", max_length=512)
    general: bool = True
    count: int = Field(50, ge=1, le=300)
    budget: int = Field(300, ge=1, le=20000)
    cache_mb: int = Field(2048, ge=32, le=20000)
    daily: bool = False
    at: str = Field("03:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    device: Literal["cpu", "cuda"] = "cpu"
    note_model: Literal["off", "instruct", "thinking", "qwen4"] = "off"
    minutes: int = Field(45, ge=1, le=480)

    @classmethod
    def from_saved(cls, data):
        # Old settings and queued exports may still refer to the inactive mode.
        if data.get("device") == "switch":
            data = {**data, "device": "cpu"}
        return cls(**data)

    @property
    def proxy(self):
        if self.network == "direct":
            return None
        self.validate_network()
        return self.proxy_url

    @property
    def preview_dir(self):
        return Path(self.cache_dir) / "previews"

    @property
    def model_file(self):
        return Path(self.model_dir) / "vision.onnx"

    @property
    def input_dirs(self):
        return self.favorites + ([self.incoming] if self.incoming else [])

    def validate_network(self):
        if self.network == "direct" and not self.proxy_url:
            return
        try:
            url = urlsplit(self.proxy_url)
            valid = (
                url.scheme in ("http", "https")
                and url.hostname
                and url.port
                and url.username is None
                and not url.query
                and not url.fragment
                and url.path in ("", "/")
                and not any(c.isspace() for c in self.proxy_url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("请填写有效的 HTTP(S) 代理地址和端口，不要包含账号密码")

    def validate_paths(self):
        self.validate_network()
        paths = {}
        for label, value in [
            ("模型", self.model_dir),
            ("缓存", self.cache_dir),
            ("导出", self.output),
        ]:
            path = Path(value)
            if not path.is_absolute():
                raise ValueError(f"{label}目录必须是绝对路径")
            path = path.resolve()
            if path.parent == path or (path.exists() and not path.is_dir()):
                raise ValueError(f"请选择有效的{label}目录")
            for other, checked in paths.items():
                if path.is_relative_to(checked) or checked.is_relative_to(path):
                    raise ValueError(f"{label}目录与{other}目录不能相同或相互嵌套")
            paths[label] = path
        inputs = []
        for directory in self.input_dirs:
            p = Path(directory).resolve()
            if not Path(directory).is_absolute() or not p.is_dir():
                raise ValueError(f"找不到有效的输入目录 {directory}")
            inputs.append(p)
            for label, path in paths.items():
                if path.is_relative_to(p) or p.is_relative_to(path):
                    raise ValueError(f"{label}目录与输入目录不能相同或相互嵌套")
        if self.incoming:
            q = inputs.pop()
            if any(q.is_relative_to(p) or p.is_relative_to(q) for p in inputs):
                raise ValueError("本地候选与旧收藏需要分开存放")
        elif not self.sites:
            raise ValueError("请至少选一个图站或填写本地候选目录")


@contextmanager
def db():
    with closing(sqlite3.connect(DATA / "index.db", timeout=30)) as conn, conn:
        conn.row_factory = sqlite3.Row
        yield conn


def kept_tags(c):
    return Counter(
        tag
        for (tags,) in c.execute("SELECT tags FROM pictures WHERE status='kept'")
        for tag in (tags or "").split()
    )


def awaiting_count():
    with db() as c:
        return c.execute(
            "SELECT count(*) FROM pictures WHERE vector IS NULL AND status IN ('seed','pool')"
        ).fetchone()[0]


def init():
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    with db() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, val TEXT);
        CREATE TABLE IF NOT EXISTS pictures (
          id INTEGER PRIMARY KEY, src TEXT UNIQUE, site TEXT, artist TEXT DEFAULT '',
          tags TEXT DEFAULT '', rating TEXT DEFAULT '', original TEXT, digest TEXT, thumb TEXT,
          fp TEXT, vector BLOB, status TEXT, stars INTEGER DEFAULT 0, day TEXT,
          reason TEXT, score REAL, modified REAL DEFAULT 0, exported TEXT, error TEXT,
          created INTEGER DEFAULT (unixepoch()));
        CREATE INDEX IF NOT EXISTS waiting ON pictures(id) WHERE vector IS NULL AND status IN ('seed','pool');
        CREATE INDEX IF NOT EXISTS digest ON pictures(digest);
        CREATE INDEX IF NOT EXISTS fp ON pictures(fp);
        CREATE INDEX IF NOT EXISTS state ON pictures(status,day);
        CREATE TABLE IF NOT EXISTS export_queue (
            job INTEGER PRIMARY KEY AUTOINCREMENT, picture INTEGER UNIQUE NOT NULL,
            settings TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS scans(path TEXT PRIMARY KEY, stamp TEXT);
        """)

        if V2:
            from .personal import schema

            schema(c)
    _read_config.cache_clear()
    legacy = get("config")
    if legacy is not None:
        if not CONFIG.exists():
            save_config(Config.from_saved(legacy))
        with db() as c:
            c.execute("DELETE FROM meta WHERE k='config'")
    try:
        prepare_cache(config())
    except (OSError, ValueError):
        # Keep settings accessible if a custom cache volume went offline.
        logging.getLogger(__name__).warning("缓存目录不可用，请检查挂载或修改设置")


def get(key, default=None):
    with db() as c:
        row = c.execute("SELECT val FROM meta WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(key, value):
    with db() as c:
        c.execute(
            "REPLACE INTO meta VALUES(?,?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )


@lru_cache(maxsize=1)
def _read_config(path):
    try:
        return Config.from_saved(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return Config()


def config():
    return _read_config(CONFIG).model_copy(deep=True)


def prepare_cache(cfg):
    cache = Path(cfg.cache_dir)
    if not cache.is_absolute():
        raise ValueError("缓存目录必须是绝对路径")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (cfg.preview_dir, cache / "temp"):
        if folder.is_symlink():
            raise ValueError(f"缓存子目录不能是符号链接：{folder}")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)


def save_config(cfg):
    # Keep portable defaults relative to the installation after a move.
    values = cfg.model_dump()
    if MODE == "portable":
        defaults = Config()
        for key in ("model_dir", "cache_dir", "output"):
            if values[key] == getattr(defaults, key):
                del values[key]
    write_private(CONFIG, json.dumps(values, ensure_ascii=False, indent=2))
    _read_config.cache_clear()


def write_private(path: Path, text: str) -> Path:
    """Publish complete settings or credentials, never a partial write."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        tmp = Path(folder) / path.name
        with os.fdopen(
            os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
            "w",
            encoding="utf-8",
        ) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    return path


def valid_refresh_token(token) -> bool:
    return (
        isinstance(token, str)
        and len(token.strip()) >= 20
        and not any(char.isspace() for char in token.strip())
    )


def save_refresh_token(token: str, target: Path | None = None) -> Path:
    if not valid_refresh_token(token):
        raise ValueError("invalid refresh token")
    path = target or DATA / "pixiv_refresh_token"
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode):
            raise OSError("authorization file is not a regular file")
    return write_private(path, token.strip())

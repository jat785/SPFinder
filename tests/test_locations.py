import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from spfinder import app, assets, migrate, storage


class TestLocations(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        for key, value in {
            "ROOT": base,
            "DATA": base / "data",
            "CACHE": base / "cache",
            "CONFIG": base / "config/config.json",
            "MODELS": base / "models",
            "MODE": "user",
        }.items():
            stack.enter_context(patch.object(storage, key, value))
        self.content = b"synthetic-model"
        stack.enter_context(patch.object(assets, "SIZE", len(self.content)))
        stack.enter_context(
            patch.object(assets, "SHA256", hashlib.sha256(self.content).hexdigest())
        )
        self.request = stack.enter_context(patch.object(assets, "request"))
        self.stream = self.request.return_value.__enter__.return_value.iter_content
        self.stream.return_value = [self.content]
        stack.enter_context(
            patch.dict(app.download_state, active=False, error="", received=0)
        )
        storage._read_config.cache_clear()
        self.addCleanup(storage._read_config.cache_clear)

    def wait_download(self):
        self.assertTrue(app.lock.acquire(timeout=4))
        app.lock.release()

    def test_deployment_and_ordinary_save_are_offline(self):
        storage.init()
        self.assertFalse(app.state()["configured"])
        self.assertFalse(app.state()["model"])
        cfg = storage.Config(daily=True)
        app.configure(cfg)
        self.assertTrue(storage.CONFIG.is_file())
        if os.name != "nt":
            self.assertEqual(storage.CONFIG.stat().st_mode & 0o777, 0o600)
        self.assertIsNone(storage.get("config"))
        self.assertFalse(app.start(cfg, True))
        with self.assertRaises(HTTPException):
            app.manual()
        self.request.assert_not_called()
        self.assertFalse(cfg.model_file.exists())

    def test_explicit_download_progress_proxy_and_lock(self):
        storage.init()
        cfg = storage.Config(
            model_dir=str(self.base / "custom"),
            network="proxy",
            proxy_url="http://proxy.invalid:8080",
        )
        pause, resume = threading.Event(), threading.Event()

        def stream():
            yield self.content[:3]
            pause.set()
            resume.wait(3)
            yield self.content[3:]

        self.stream.return_value = stream()
        try:
            self.assertTrue(app.configure(cfg, download=True)["downloading"])
            self.assertTrue(pause.wait(3))
            self.assertEqual(app.state()["download"]["received"], 3)
            self.assertFalse(cfg.model_file.exists())
            with self.assertRaises(HTTPException):
                app.configure(cfg, download=True)
        finally:
            resume.set()
            self.wait_download()
        self.assertTrue(app.state()["model"])
        self.assertFalse(app.state()["busy"])
        self.assertEqual(cfg.model_file.read_bytes(), self.content)
        self.assertEqual(self.request.call_args.kwargs["proxy"], cfg.proxy_url)
        self.assertFalse(app.configure(cfg, download=True)["downloading"])
        self.request.assert_called_once()

    def test_corrupt_interrupted_and_retry(self):
        storage.init()
        cfg = storage.Config(network="direct")
        for data in (b"x", b"x" * assets.SIZE, b"x" * (assets.SIZE + 1)):
            self.stream.return_value = [data]
            app.configure(cfg, download=True)
            self.wait_download()
            self.assertTrue(app.state()["download"]["error"])
            self.assertFalse(any(cfg.model_file.parent.iterdir()))
        self.request.side_effect = OSError("sensitive remote URL")
        app.configure(cfg, download=True)
        self.wait_download()
        self.assertNotIn("sensitive", app.state()["download"]["error"])
        self.request.side_effect = None
        self.stream.return_value = [self.content]
        app.configure(cfg, download=True)
        self.wait_download()
        self.assertIsNone(self.request.call_args.kwargs["proxy"])
        self.assertFalse(app.state()["download"]["error"])
        self.assertTrue(assets.installed(cfg.model_file))
        cfg.model_file.write_bytes(b"y" * assets.SIZE)
        self.assertFalse(assets.installed(cfg.model_file))
        with self.assertRaises(HTTPException):
            app.configure(cfg, download=True)
        self.assertEqual(cfg.model_file.read_bytes(), b"y" * assets.SIZE)

    def test_switch_directories_and_restart(self):
        storage.init()
        old = storage.config()
        app.configure(old)
        old.model_file.write_bytes(self.content)
        with storage.db() as c:
            c.execute(
                "INSERT INTO pictures(src,status,thumb,day) VALUES('p','pending','a.jpg','2026-12-16')"
            )
        (old.preview_dir / "a.jpg").write_bytes(b"preview")
        (old.preview_dir / "other.jpg").write_bytes(b"unrelated")
        cfg = storage.Config(
            model_dir=str(self.base / "models2"), cache_dir=str(self.base / "cache2")
        )
        storage.prepare_cache(cfg)
        dest = cfg.preview_dir / "a.jpg"
        dest.write_bytes(b"existing")
        with self.assertRaises(HTTPException):
            app.configure(cfg)
        self.assertEqual(storage.config(), old)
        self.assertEqual(dest.read_bytes(), b"existing")
        dest.unlink()
        app.configure(cfg)
        storage.init()
        self.assertEqual(storage.config(), cfg)
        self.assertEqual(app.preview_path("a.jpg").read_bytes(), b"preview")
        self.assertTrue(app.items()[0]["available"])
        self.assertTrue((old.preview_dir / "other.jpg").exists())
        self.assertFalse((old.preview_dir / "a.jpg").exists())
        self.assertTrue(assets.installed(old.model_file))
        self.assertTrue(assets.installed(cfg.model_file))
        self.request.assert_not_called()

    def test_invalid_paths_and_symlinks(self):
        storage.init()
        cfg = storage.config()
        for bad in (
            {"model_dir": "relative"},
            {"cache_dir": cfg.output},
            {"model_dir": cfg.cache_dir + "/models"},
            {"favorites": [cfg.cache_dir]},
        ):
            with self.assertRaises(HTTPException):
                app.configure(storage.Config(**bad))
        path = self.base / "other"
        path.mkdir()
        try:
            (path / "previews").symlink_to(cfg.preview_dir, target_is_directory=True)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("Windows account cannot create symbolic links")
            raise
        with self.assertRaises(HTTPException):
            app.configure(storage.Config(cache_dir=str(path)))
        cfg.model_file.parent.mkdir()
        link = self.base / "existing"
        link.write_bytes(self.content)
        cfg.model_file.symlink_to(link)
        self.assertFalse(assets.installed(cfg.model_file))
        with self.assertRaises(HTTPException):
            app.configure(cfg, download=True)
        self.request.assert_not_called()

    def test_legacy_import_no_overwrite(self):
        old = self.base / "var"
        (old / "previews").mkdir(parents=True)
        (old / "previews/a.jpg").write_bytes(b"preview")
        (old / "previews/b.jpg").write_bytes(b"other")
        with closing(sqlite3.connect(old / "index.db")) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY,val TEXT)")
            c.execute(
                "INSERT INTO meta VALUES('config',?)",
                (json.dumps({"count": 17, "device": "switch"}),),
            )
            c.execute(
                "CREATE TABLE pictures(id INTEGER PRIMARY KEY,src TEXT,thumb TEXT,stars INTEGER,vector BLOB,status TEXT,digest TEXT,fp TEXT,day TEXT)"
            )
            c.execute(
                "INSERT INTO pictures(src,thumb,stars,status) VALUES('f','a.jpg',4,'feedback')"
            )
            c.commit()
            migrate.migrate()
            self.assertEqual(c.execute("SELECT count(*) FROM meta").fetchone()[0], 1)
        with storage.db() as c:
            self.assertEqual(c.execute("SELECT stars FROM pictures").fetchone()[0], 4)
        self.assertIsNone(storage.get("config"))
        self.assertEqual(storage.config().count, 17)
        self.assertEqual(storage.config().device, "cpu")
        self.assertEqual(
            [p.name for p in storage.config().preview_dir.iterdir()], ["a.jpg"]
        )
        with self.assertRaises(ValueError):
            migrate.migrate()
        self.request.assert_not_called()

    def test_user_modes_and_moving_portable_tree(self):
        root = self.base / "app"
        (root / "spfinder").mkdir(parents=True)
        shutil.copy(storage.__file__, root / "spfinder/storage.py")
        env = dict(
            os.environ,
            HOME=str(self.base),
            LOCALAPPDATA=str(self.base / "local"),
            SPF_DATA="",
            XDG_CONFIG_HOME="relative",
            XDG_DATA_HOME=str(self.base / "data-home"),
            XDG_CACHE_HOME="",
        )

        def launch():
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-c",
                        """from spfinder import storage as s
import json
s.init()
cfg = s.config()
if not s.CONFIG.exists():
    cfg.count = 14
    s.save_config(cfg)
print(json.dumps([s.MODE,str(s.CONFIG),str(s.DATA),cfg.model_dir,cfg.cache_dir,cfg.output,cfg.count]))
""",
                    ],
                    cwd=root,
                    env=env,
                    text=True,
                )
            )

        user = launch()
        self.assertEqual(user[0], "user")
        if os.name == "nt":
            base = self.base / "local/SPFinder"
            self.assertEqual(
                user[1:5],
                [
                    str(base / p)
                    for p in ["config/config.json", "data", "models", "cache"]
                ],
            )
        else:
            self.assertEqual(user[1], str(self.base / ".config/SPFinder/config.json"))
            self.assertEqual(user[2], str(self.base / "data-home/SPFinder"))
            self.assertEqual(user[4], str(self.base / ".cache/SPFinder"))
        (root / "portable.flag").touch()
        self.assertEqual(launch()[0], "portable")
        root = root.rename(self.base / "moved")
        portable = launch()
        self.assertEqual(portable[-1], 14)
        self.assertTrue(
            all(Path(path).is_relative_to(root / "userdata") for path in portable[1:-1])
        )
        env["SPF_DATA"] = "sandbox"
        self.assertEqual(launch()[0], "isolated")

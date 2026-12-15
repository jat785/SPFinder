"""Check a fresh source or onedir launcher without opening a browser or downloading."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

root = Path(__file__).resolve().parents[1]
args = (
    [str(Path(sys.argv[1]).resolve())]
    if len(sys.argv) > 1
    else [sys.executable, str(root / "launcher.py")]
)
base = Path(args[0]).parent / "_internal" if len(args) == 1 else root
if len(args) == 1:
    # Pixiv constructs a client lazily, so merely starting the server misses this.
    assert (base / "cloudscraper/user_agent/browsers.json").is_file()
    assert (base.parent / "README-Windows.txt").is_file()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]


def read(route):
    with opener.open(f"http://127.0.0.1:{port}/{route}", timeout=3) as r:
        return r.read()


with tempfile.TemporaryDirectory(dir=base, prefix="smoke-") as d:
    env = {**os.environ, "SPF_PORT": str(port), "SPF_NO_BROWSER": "1", "SPF_DATA": d}
    proc = subprocess.Popen(args, cwd=root, env=env)
    try:
        for _ in range(180):
            if proc.poll() is not None:
                raise SystemExit(f"Launcher exited: {proc.returncode}")
            try:
                state = json.loads(read("api/state"))
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise SystemExit("Server did not start")
        assert state["storage"]["mode"] == "isolated"
        assert Path(state["storage"]["data"]).samefile(d)
        assert not state["model"] and not state["configured"] and not state["counts"]
        assert not state["config"]["proxy_url"] and not state["config"]["daily"]
        for path in (
            "",
            "app.js",
            "settings.js",
            "pixiv.md",
            "style.css",
            "pixiv-auth-1.png",
            "pixiv-auth-2.png",
            "pixiv-auth-3.png",
        ):
            assert read(path) == (root / "web" / (path or "index.html")).read_bytes()
        assert not json.loads(read("api/pixiv/status"))["ready"]
        assert json.loads(read("api/pixiv/auth"))["status"] == "idle"
        print("Fresh launcher and UI assets OK")
    finally:
        proc.terminate()
        proc.wait(timeout=15)

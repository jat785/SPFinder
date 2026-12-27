"""Check a fresh source or onedir launcher in isolation; model download is opt-in."""

import argparse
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
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("executable", nargs="?", type=Path)
parser.add_argument("--download-test-model", action="store_true")
options = parser.parse_args()
if options.executable:
    args = [str(options.executable.resolve())]
    base = options.executable.resolve().parent / "_internal"
    # Pixiv constructs a client lazily, so merely starting the server misses this.
    assert (base / "cloudscraper/user_agent/browsers.json").is_file()
    assert (base.parent / "README-Windows.txt").is_file()
    if os.name == "nt":
        assert (base / "LICENSE").is_file()
        assert (base / "THIRD_PARTY_NOTICES.txt").is_file()
        for pattern in (
            "*.py",
            "*.onnx",
            "tests",
            "_multiarray_tests*",
            "onnxruntime.dll",
        ):
            assert not list(base.rglob(pattern)), pattern
else:
    args = [sys.executable, str(root / "launcher.py")]
    base = root
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]


def read(route):
    with opener.open(f"http://127.0.0.1:{port}/{route}", timeout=3) as r:
        return r.read()


def post(route, body):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/{route}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-SPFinder": "1"},
    )
    with opener.open(request, timeout=15) as response:
        return json.load(response)


def wait_until(done, timeout):
    deadline = time.monotonic() + timeout
    while True:
        current = json.loads(read("api/state"))
        if done(current):
            return current
        if time.monotonic() >= deadline:
            raise TimeoutError(
                (current["progress"], current["download"], current["counts"])
            )
        time.sleep(0.5)


def check_inference(directory):
    from PIL import Image

    incoming = directory / "incoming"
    incoming.mkdir()
    for ext, color in (("png", "red"), ("webp", "green"), ("avif", "blue")):
        Image.new("RGB", (400, 450), color).save(incoming / f"sample.{ext}")

    cfg = {"sites": [], "incoming": str(incoming), "count": 3, "device": "cpu"}
    result = post("config?download=true", cfg)
    assert result["downloading"]
    ready = wait_until(lambda s: not s["busy"], 300)
    assert ready["model"] and not ready["counts"], ready["download"]
    post("run", {})
    done = wait_until(lambda s: not s["busy"], 90)
    assert done["encoded"] == done["counts"].get("pending") == 3, done["progress"]
    items = json.loads(read("api/items"))
    assert len(items) == 3 and all(item["available"] for item in items)
    ids = [items[0]["id"]]
    result = post("review", {"action": "kept", "ids": ids})
    assert result["queued"] == ids
    wait_until(lambda s: s["counts"].get("kept") == 1, 15)
    (exported,) = (directory / "exports").iterdir()
    assert (
        exported.read_bytes() == (incoming / ("sample" + exported.suffix)).read_bytes()
    )
    result = post("review", {"action": "undo", "ids": ids})
    assert not result["errors"] and len(json.loads(read("api/items"))) == 3
    print(
        "Model download, CPU inference, PNG/WebP/AVIF, recommendations, export and undo OK"
    )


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
        storage = state["storage"]
        if storage["mode"] != "isolated" or not Path(storage["data"]).samefile(d):
            raise SystemExit("Refusing to test outside the temporary data directory")
        assert not state["model"] and not state["configured"] and not state["counts"]
        assert not state["config"]["proxy_url"] and not state["config"]["daily"]
        for path in (
            "",
            "app.js",
            "gallery.js",
            "personal.js",
            "training.js",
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
        if options.download_test_model:
            check_inference(Path(d))
    finally:
        proc.terminate()
        proc.wait(timeout=15)

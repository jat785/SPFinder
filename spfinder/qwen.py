"""Qwen4 uses an authenticated loopback endpoint. Never start or stop a user's service."""

import atexit
import base64
import json
import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

import requests

from . import storage

ROOT = (
    Path(os.environ.get("SPF_QWEN_HOME", Path.home() / "AI/Qwen4"))
    .expanduser()
    .resolve()
)
BINARY = ROOT / "build-qsa94/build/seppia"
MODEL = ROOT / "models/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
KEYFILE = ROOT / "secrets/api-key"
VISION = ROOT / "models/mmproj-BF16.gguf"
DEFAULT_PORT = 8003
IDLE_SECONDS = 10 * 60
BATCH_LIMIT = 40 * 60
mutex = threading.Lock()
_lifecycle = threading.Lock()
activity = "按需启动"


class Unavailable(RuntimeError):
    pass


def post(port, key, route, body=None, timeout=120):
    with requests.Session() as client:
        client.trust_env = False
        response = client.request(
            "GET" if body is None else "POST",
            f"http://127.0.0.1:{port}/v1/{route}",
            headers={"Authorization": "Bearer " + key},
            json=body,
            timeout=(2, timeout),
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise Unavailable(f"千问四响应异常（{response.status_code}）")
        return response.json()


def configured():
    if local_running():
        return KEYFILE.is_file() and bool(KEYFILE.stat().st_size)
    return (
        all(
            p.is_file()
            for p in (
                BINARY,
                MODEL,
                VISION,
                MODEL.with_name(MODEL.name.replace("00001-", "00002-")),
            )
        )
        and (ROOT / "models/DFlash2").is_dir()
    )


def local_running():
    try:
        with socket.create_connection(("127.0.0.1", DEFAULT_PORT), timeout=0.3):
            return True
    except OSError:
        return False


def call(access, images, prompt, fields):
    content = [
        {
            "type": "image_url",
            "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(b).decode()
            },
        }
        for b in images
    ]
    content.append({"type": "text", "text": prompt})
    schema = {
        "type": "object",
        "properties": {k: {"type": "string"} for k in fields},
        "required": list(fields),
        "additionalProperties": False,
    }
    result = post(
        *access,
        "chat/completions",
        {
            "model": "qwen4-35b-a3b",
            "messages": [{"role": "user", "content": content}],
            "temperature": 0,
            "reasoning_effort": "high",
            "thinking_budget_tokens": 768,
            "max_tokens": 1152,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "preferences",
                    "strict": True,
                    "schema": schema,
                },
            },
        },
    )
    choice = result["choices"][0]
    if choice["finish_reason"] == "length":
        raise Unavailable("回复过长")
    obj = json.loads(choice["message"]["content"])
    if set(obj) != set(fields) or not all(isinstance(v, str) for v in obj.values()):
        raise Unavailable("输出格式不正确")
    return obj


def _vision_ready(access):
    return post(*access, "stats", timeout=5).get("has_vision")


class _OwnedServer:
    """Only SPFinder's private child has cleanup callbacks and a lifetime timer."""

    def __init__(self, stop):
        with ExitStack() as stack:
            self.access, self.proc = stack.enter_context(temporary(stop))
            self.resources = stack.pop_all()
        self.timer = None

    def healthy(self):
        if self.proc.poll() is not None:
            return False
        try:
            return _vision_ready(self.access)
        except (requests.RequestException, Unavailable, ValueError, AttributeError):
            return False

    def schedule(self, seconds):
        # Timer.cancel() alone cannot invalidate a callback already waiting for the lock.
        if self.timer:
            self.timer.cancel()

        def expire():
            with _lifecycle:
                if _owned is self and self.timer is timer:
                    _release()

        timer = threading.Timer(seconds, expire)
        timer.daemon = True
        self.timer = timer
        timer.start()

    def close(self):
        if self.timer:
            self.timer.cancel()
        self.resources.close()


_owned = None


def _release():
    """Caller holds _lifecycle. Never signal an externally managed service."""
    global _owned, activity
    current, _owned = _owned, None
    try:
        if current is not None:
            current.close()
    finally:
        activity = "按需启动"


def shutdown():
    with _lifecycle:
        _release()


atexit.register(shutdown)


def _acquire(stop):
    global _owned, activity
    if stop.is_set():
        raise Unavailable("任务已停止")
    if local_running():
        # A user may have started their own server during our idle period.
        if _owned is not None:
            _release()
        access = (DEFAULT_PORT, KEYFILE.read_text().strip())
        if not _vision_ready(access):
            raise Unavailable("本机服务未启用视觉模块")
        activity = "使用本机服务"
        return access, None
    if _owned is not None and not _owned.healthy():
        _release()
    if _owned is None:
        activity = "正在加载千问四"
        try:
            _owned = _OwnedServer(stop)
        except BaseException:
            activity = "按需启动"
            raise
    # Limit a stuck batch, not the lifetime of a healthy, repeatedly used server.
    _owned.schedule(BATCH_LIMIT)
    activity = "本机分析中"
    return _owned.access, _owned


@contextmanager
def session(stop):
    global activity
    if storage.MODE == "isolated" and not os.getenv("SPF_TEST_QWEN"):
        raise Unavailable("测试环境未启用千问四")
    with mutex:
        with _lifecycle:
            access, owner = _acquire(stop)
        try:
            yield access
        finally:
            with _lifecycle:
                if owner is None:
                    activity = "按需启动"
                elif _owned is owner:
                    if stop.is_set() or owner.proc.poll() is not None:
                        _release()
                    else:
                        owner.schedule(IDLE_SECONDS)
                        activity = "本机待机 · 空闲 10 分钟后释放"


@contextmanager
def temporary(stop):
    if not all(p.is_file() for p in (BINARY, MODEL, VISION)):
        raise Unavailable("未找到本机千问四")
    folder = storage.DATA / "engine"
    folder.mkdir(mode=0o700, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=folder) as temp,
        (folder / "qwen.log").open("wb") as log,
    ):
        key = secrets.token_hex(32)
        path = storage.write_private(Path(temp) / "auth.key", key)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        args = [
            str(BINARY),
            "serve",
            str(MODEL),
            "--drafter",
            "dflash2",
            "--drafter-path",
            str(ROOT / "models/DFlash2"),
            "--quant",
            "kv=seal2,draft=int4",
            "--embed-host",
            "--vram-budget",
            "auto",
            "--ctx",
            "65536",
            "--kv-grow",
            "on",
            "--kv-disk",
            "off",
            "--vision",
            str(VISION),
            "--temperature",
            "0",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--api-key-file",
            str(path),
            "--cors-origin",
            "off",
        ]
        env = {
            **os.environ,
            "HOME": temp,
            "XDG_CACHE_HOME": str(folder / "cache"),
            "XDG_CONFIG_HOME": temp,
            "XDG_DATA_HOME": temp,
        }
        proc = subprocess.Popen(
            args,
            cwd=temp,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 230
            while (
                not stop.wait(0.5)
                and proc.poll() is None
                and time.monotonic() < deadline
            ):
                try:
                    if post(port, key, "stats", timeout=3).get("has_vision"):
                        break
                except (requests.RequestException, Unavailable, ValueError):
                    continue
            else:
                raise Unavailable("启动失败，请检查显存和本地模型")
            yield (port, key), proc
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

"""One local image-and-text engine per batch, selected explicitly by the user."""

import base64
import json
import select
import subprocess
import time
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from . import pixai, qwen, small_models, storage


def validate(model):
    if model == "off":
        return
    if model == "qwen4":
        if not qwen.configured():
            raise ValueError(
                "未检测到千问四。请先配置 Seppia 视觉服务，或选择 2B 模型或仅保存备注"
            )
    elif not small_models.installed(model):
        if small_models.present(model):
            raise ValueError("所选模型校验失败，请移走损坏的模型目录后重新下载")
        raise ValueError("请先下载所选的 2B 模型，校验完成后再保存")


def parse(text, fields):
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text[3:-3].removeprefix("json").strip()
    obj = json.loads(text)
    if not isinstance(obj, dict) or obj.keys() != set(fields):
        raise ValueError("模型输出字段不正确")
    for key in fields:
        if key.startswith("image_") and str(obj[key]) in ("-1", "0", "1"):
            obj[key] = str(obj[key])
        if not isinstance(obj[key], str):
            raise TypeError("模型输出格式不正确")
    return obj


@contextmanager
def session(cfg, stop):
    model = cfg.note_model
    if stop.is_set() or storage.config().note_model != model:
        raise InterruptedError("分析已取消")
    if model == "off":
        raise ValueError("未启用图文分析")
    if model == "qwen4":
        with qwen.session(stop) as access:
            yield partial(qwen.call, access)
        return
    validate(model)
    env = pixai.worker_env()
    args = [
        str(pixai.RUNTIME),
        "-u",
        str(Path(__file__).with_name("small_worker.py")),
        str(small_models.directory(model)),
        model,
        cfg.device,
    ]
    with (
        (storage.DATA / "engine/notes.log").open("wb") as err,
        subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, env=env
        ) as proc,
    ):

        def read():
            deadline = time.monotonic() + 600
            while not stop.is_set() and storage.config().note_model == model:
                if time.monotonic() > deadline:
                    raise TimeoutError("图文分析超时")
                if select.select([proc.stdout], [], [], 0.5)[0]:
                    line = proc.stdout.readline()
                    if not line:
                        raise ChildProcessError("图文分析进程已退出")
                    return line
            raise InterruptedError("分析已取消")

        def ask(images, prompt, fields):
            if "like_tags" in fields:
                prompt += (
                    "\n严格使用这个 JSON 结构，空字符串代表未提及，标签不能重复。"
                    + json.dumps(dict.fromkeys(fields, ""))
                )
            data = {
                "images": [base64.b64encode(b).decode("ascii") for b in images],
                "prompt": prompt
                + "\n只输出一个 JSON 对象，键依次为 "
                + ", ".join(fields)
                + "。所有值必须是字符串。不要输出解释或 Markdown。",
            }
            proc.stdin.write(json.dumps(data).encode() + b"\n")
            proc.stdin.flush()
            return parse(json.loads(read()), fields)

        try:
            if not read().startswith(b"READY "):
                raise RuntimeError("图文模型加载失败")
            yield ask
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()

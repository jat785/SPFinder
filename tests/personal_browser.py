"""Offline browser test in an ephemeral library. Only the two neural nets are stubbed."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SERVER = """
from contextlib import contextmanager
from datetime import date
import os, uvicorn, hashlib
import numpy as np
from spfinder import app, note_models, small_models, personal, pixai, storage

assert storage.V2 and storage.MODE == 'isolated'
personal.tags=lambda: ['head_tilt','backlighting']
pixai.installed=lambda: True
storage.init()
cfg=storage.config()
cfg.sites=["Danbooru"]
cfg.daily=False
storage.save_config(cfg)
@contextmanager
def encoder(device):
    yield lambda img:(np.ones(1024), np.zeros(len(personal.tags())))
pixai.encoder=encoder
@contextmanager
def analyze(cfg, stop):
    assert cfg.note_model == "thinking"
    yield lambda *args:dict(like="侧光",avoid="过亮",like_tags="",avoid_tags="")
note_models.session=analyze
small_models.FILES["thinking"]={"test.json":(2,hashlib.sha256(b"{}").hexdigest())}
@contextmanager
def offline(url, **options):
    from unittest.mock import Mock
    assert "Qwen3-VL-2B-Thinking" in url
    yield Mock(iter_content=lambda _: [b"{}"])
small_models.sources.request=offline
with storage.db() as c:
    for n in range(1,4):
        name=f"{n}.jpg"
        (cfg.preview_dir/name).write_bytes((storage.DATA/name).read_bytes())
        c.execute("INSERT INTO pictures(id,site,day,status,thumb,fp) VALUES(?,'本地',?,'pending',?,?)",(n,date.today().isoformat(),name,str(n)))
        personal.save_features(c,n,np.eye(1,1024,n),np.zeros(len(personal.tags())))
uvicorn.run(app.app,host="127.0.0.1",port=int(os.environ['SPF_PORT']),access_log=False)
"""


def run(base, url):
    session = requests.Session()
    session.trust_env = False
    for _ in range(120):
        try:
            state = session.get(url + "/api/state", timeout=8).json()
            assert state["storage"]["data"] == str(base)
            break
        except requests.ConnectionError:
            time.sleep(0.1)
    else:
        raise RuntimeError("Temporary service unavailable")
    with sync_playwright() as browser:
        chromium = browser.chromium.launch(args=["--disable-gpu"])
        page = chromium.new_page(viewport={"width": 1320, "height": 850})
        page.set_default_timeout(6500)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on(
            "response",
            lambda response: (
                errors.append((response.status, response.url))
                if response.status >= 400
                else None
            ),
        )

        def shot(name, selector):
            if os.getenv("SPF_UI_SHOTS"):
                page.screenshot(path=ROOT / ".tmp" / (name + ".png"))
            assert page.locator(selector).evaluate(
                "e=>e.scrollWidth<=e.clientWidth+1"
            ), name

        page.goto(url)
        loc = page.locator
        expect(loc("#gallery article img")).to_have_count(3)
        page.click("#gallery article img")
        expect(loc("#noteGuide")).to_contain_text("仅保存备注")
        page.fill("#preferenceNote", "喜欢侧光，不喜欢过亮的天空。")
        for key in ("k", "s", "d", "4", "Delete", "ArrowLeft"):
            page.keyboard.press(key)
        expect(loc("#caption")).to_contain_text("1 / 3")
        expect(loc("#viewActions .stars .on")).to_have_count(0)
        page.fill("#preferenceNote", "喜欢侧光，不喜欢过亮的天空。")
        page.click("#viewNext")
        expect(loc("#preferenceNote")).to_have_value("")
        page.fill("#preferenceNote", "这条随后删除")
        page.click("#viewPrev")
        expect(loc("#preferenceNote")).to_have_value("喜欢侧光，不喜欢过亮的天空。")
        expect(loc("#noteStatus")).to_have_text("草稿已存")
        expect(loc("#viewer")).to_be_visible()
        shot("preview", "#viewer")
        page.reload()
        page.click("#gallery article img")
        expect(loc("#preferenceNote")).to_have_value("喜欢侧光，不喜欢过亮的天空。")
        page.click('#viewActions [data-star="4"]')
        expect(loc("#viewActions .stars .on")).to_have_count(4)
        page.click("#viewActions [data-action=feedback]")
        expect(loc("#preferenceNote")).to_have_value("这条随后删除")
        page.set_viewport_size({"width": 390, "height": 844})
        shot("mobile-preview", "#viewer")
        page.click("#viewActions [data-action=deleted]")
        expect(loc("#preferenceNote")).to_have_value("")
        page.fill("#preferenceNote", "第三张备注")
        page.click("#viewActions [data-action=rejected]")
        expect(loc("#viewer")).not_to_be_visible()
        page.click("#settings")
        choices = loc("[name=note_model]")
        expect(choices).to_have_value("off")
        expect(loc("#getNoteModel")).to_be_hidden()
        choices.select_option("qwen4")
        expect(loc("#noteModelHelp")).to_contain_text("Seppia")
        expect(loc("#getNoteModel")).to_be_hidden()
        choices.select_option("instruct")
        expect(loc("#getNoteModel")).to_contain_text("4.27 GB")
        shot("small-model", "#analysisSettings")
        choices.select_option("thinking")
        page.click("#getNoteModel")
        expect(loc("#noteModelStatus")).to_contain_text("保存启用")
        assert session.get(url + "/api/state").json()["config"]["note_model"] == "off"
        page.click('#prefs [value="save"]')
        expect(loc("#prefs")).not_to_be_visible()
        page.click("#trainingTab")
        expect(loc("#firstTraining")).to_be_visible()
        shot("mobile-train", "body")
        page.set_input_files("#trainInput", [base / "4.jpg", base / "5.jpg"])
        page.click('#trainStars [data-score="4"]')
        page.fill("#trainNote", "第一张")
        page.click("#trainNext")
        expect(loc("#trainNote")).to_have_value("")
        page.click('#trainStars [data-score="5"]')
        page.fill("#trainNote", "第二张")
        shot("mobile-trainer", "#trainer")
        page.set_viewport_size({"width": 1320, "height": 850})
        page.click("#trainBack")
        expect(loc("#trainNote")).to_have_value("第一张")
        shot("desktop-trainer", "#trainer")
        page.click("#submitTraining")
        expect(loc("#trainGrid .sample")).to_have_count(2)
        shot("training", "body")
        # A refresh should retain no-store thumbnails while learning progresses.
        thumbnail = loc("#trainGrid img").first.element_handle()
        page.evaluate("() => render()")
        assert thumbnail.evaluate(
            "img => img === document.querySelector('#trainGrid img')"
        )

        page.click("#trainGrid .sample")
        page.fill("#trainNote", "修改备注")
        page.click('#trainStars [data-score="3"]')
        page.click("#submitTraining")
        expect(loc(".sample").first).to_contain_text("修改备注")
        page.click("#trainGrid .sample")
        page.click("#removeTraining")
        page.click("#removeTraining")
        expect(loc("#trainGrid .sample")).to_have_count(1)
        page.click('nav [data-tab="profile"]')
        expect(loc("#memoryRows .memoryRow")).to_have_count(3)
        expect(loc("#memoryRows")).not_to_contain_text("这条随后删除")
        expect(loc("#memoryRows")).to_contain_text("喜欢侧光")
        expect(loc("#memoryRows")).to_contain_text("第三张备注")
        expect(loc("#memoryRows .plusCue")).to_have_count(3, timeout=11000)
        expect(loc("#fitSummary")).to_contain_text("已学习 3 张")
        shot("personal", "body")
        page.click(".fixNote")
        page.fill("#correctText", "修正后的备注")
        page.click("#saveCorrection")
        expect(loc("#memoryRows")).to_contain_text("修正后的备注")
        page.click(".fixNote")
        page.fill("#correctText", "")
        page.click("#saveCorrection")
        expect(loc("#memoryRows .memoryRow")).to_have_count(2)
        expect(loc("#fitSummary")).to_contain_text("已学习 3 张")
        page.click("#settings")
        expect(loc("#modelName")).to_contain_text("PixAI")
        expect(loc("#learningPrivacy")).to_be_visible()
        expect(choices).to_have_value("thinking")
        expect(loc("#noteModelStatus")).to_contain_text("已启用")
        page.click("#closePrefs")
        assert not errors, errors
        chromium.close()
        print(
            "OK · preview drafts, actions, batch training, edit, removal and model updates"
        )


if __name__ == "__main__":
    (ROOT / ".tmp").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as folder:
        base = Path(folder)
        for i in range(1, 6):
            img = Image.new("RGB", (540, 720), "#484177")
            draw = ImageDraw.Draw(img)
            draw.ellipse((i * 60, 165, i * 60 + 160, 325), fill="#ffcf72")
            draw.polygon(
                [(0, 610), (260, 420 + i * 20), (540, 580), (540, 720), (0, 720)],
                fill="#c78aae",
            )
            img.save(base / f"{i}.jpg")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen(
            [sys.executable, "-c", SERVER],
            env={
                **os.environ,
                "SPF_DATA": folder,
                "SPF_V2": "1",
                "SPF_PORT": str(port),
                "TMPDIR": folder,
            },
            cwd=ROOT,
        )
        try:
            run(base, f"http://127.0.0.1:{port}")
        finally:
            proc.terminate()
            proc.wait(timeout=10)

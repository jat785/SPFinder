"""Run against an isolated, newly created SPF_DATA instance on port 8766."""

import io
import os
import random
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

url = "http://127.0.0.1:" + os.getenv("SPF_PORT", "8766")
scratch = tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp")
base = Path(scratch.name)
seed = base / "favorites"
source = base / "candidates"
output = base / "output"
seed.mkdir(exist_ok=True, parents=True)
source.mkdir(exist_ok=True, parents=True)
rng = random.Random(754)
for i in range(22):
    im = Image.new(
        "RGB", (400, 450), rng.choice(["#122155", "#568f91", "#872051", "#90bfff"])
    )
    d = ImageDraw.Draw(im)
    for j in range(6):
        x, y = rng.randrange(300), rng.randrange(350)
        draw = rng.choice([d.ellipse, d.rectangle])
        draw((x, y, x + 100, y + 100), fill=rng.randbytes(3).hex().join(("#", "")))
    im.save((seed if i < 2 else source) / f"{i}.png")
(source / "copy.png").write_bytes((seed / "0.png").read_bytes())
with sync_playwright() as playwright:
    edge = os.getenv("SPF_TEST_EDGE")
    browser = playwright.chromium.launch(
        executable_path=edge,
        args=["--enable-gpu", "--use-angle=gl", "--ozone-platform=x11"]
        if edge
        else ["--disable-gpu"],
    )
    viewport = {"width": 1280, "height": 850}
    page = browser.new_page(
        viewport={"width": 1971, "height": 1034} if edge else viewport,
        device_scale_factor=1.25 if edge else 1,
    )
    if edge:
        gpu = browser.new_browser_cdp_session().send("SystemInfo.getInfo")["gpu"]
        print("Edge renderer:", gpu["auxAttributes"].get("glRenderer"))
        assert gpu["featureStatus"]["rasterization"].startswith("enabled"), (
            "GPU rasterization unavailable"
        )

    page.set_default_timeout(12000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def layout(selector):
        return page.locator(selector).evaluate_all(
            "els => els.map(el => el.getBoundingClientRect().toJSON())"
        )

    # Hold the first response so the initial frame is checked even on localhost.
    held = []
    page.route("**/api/state", lambda route: held.append(route), times=1)
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_selector("#task")
    top = layout("header,.heading,#task")
    assert page.is_hidden("#filters") and page.is_hidden("footer")
    held.pop().continue_()
    page.wait_for_selector("#begin")
    assert layout("header,.heading,#task") == top
    assert page.is_hidden("#filter") and page.is_hidden("footer")
    home = "header,.heading,#task,#filters,#empty .scene"
    initial = layout(home)
    assert len(initial) == 5

    def check_theme(name, path=None):
        page.wait_for_selector(f"html[data-theme={name}]")
        assert layout(home) == initial
        pixels = Image.open(io.BytesIO(page.screenshot(path=path)))
        # Corrupt tiles can be anywhere, including outside the sampled margins.
        # Neither palette nor the two SVGs have large solid-black regions.
        assert pixels.convert("L").histogram()[0] < 100, "Black tiles in empty view"
        header = round(initial[0]["bottom"] * page.evaluate("devicePixelRatio"))
        color = pixels.getpixel((5, header + 5))
        assert (color[0] < 128) == (name == "dark")
        assert all(
            pixels.getpixel((5, y)) == color
            for y in range(header + 5, pixels.height, 10)
        )

    first = page.request.get(url + "/api/state").json()
    assert first["storage"]["mode"] == "isolated"
    assert not first["configured"] and not first["model"] and not first["busy"]
    assert (
        page.request.post(url + "/api/run", headers={"X-SPFinder": "1"}).status == 409
    )
    assert page.input_value("#theme input:checked") == "system"
    page.emulate_media(color_scheme="dark")
    check_theme("dark", ".tmp/empty-dark.png")
    mascot = page.locator(".mascot")
    dark_bg = mascot.evaluate("el => getComputedStyle(el).backgroundColor")
    face = mascot.inner_html()
    page.emulate_media(color_scheme="light")
    check_theme("light")
    assert mascot.evaluate("el => getComputedStyle(el).backgroundColor") != dark_bg
    assert mascot.inner_html() == face
    page.check("#theme input[value=dark]")
    check_theme("dark")
    page.reload()
    page.wait_for_selector("#begin")
    assert page.input_value("#theme input:checked") == "dark"
    check_theme("dark")
    page.check("#theme input[value=light]")
    page.emulate_media(color_scheme="dark")
    assert page.evaluate("document.documentElement.dataset.theme==='light'")
    page.check("#theme input[value=system]")
    check_theme("dark")
    page.emulate_media(color_scheme="light")
    check_theme("light", ".tmp/empty.png")
    assert (
        page.evaluate("""async () => {
        let changes = 0;
        const observer = new MutationObserver(records => changes += records.length);
        observer.observe(document.body, {subtree:true, attributes:true, childList:true, characterData:true});
        await poll();
        observer.disconnect();
        return changes;
    }""")
        == 0
    )
    if edge:
        # Trigger full repaints and real pointer events, not just DOM updates.
        for mode in ("dark", "light", "system") * 3:
            button = page.locator(f"#theme input[value={mode}]").bounding_box()
            page.mouse.click(
                button["x"] + button["width"] / 2, button["y"] + button["height"] / 2
            )
            assert page.input_value("#theme input:checked") == mode
            check_theme("dark" if mode == "dark" else "light")
            page.reload()
            page.wait_for_selector("#begin")
            check_theme("dark" if mode == "dark" else "light")
        page.set_viewport_size(viewport)
    page.click("#begin")
    assert page.is_visible("#download")
    assert page.locator(".formActions button").all_text_contents() == [
        "保存",
        "取消",
        "保存并下载模型",
    ]
    assert page.locator("[data-test]").count() == 6
    page.evaluate("""() => {
        window.__authOpened = '';
        window.open = () => ({
            opener: window,
            location: {
                get href(){return window.__authOpened},
                set href(value){window.__authOpened=value}
            },
            close(){window.__authOpened=''}
        });
    }""")
    page.click("#pixiv")
    page.wait_for_selector("#guide img")
    shots = page.locator("#tutorial img")
    assert shots.count() == 3
    assert [shots.nth(i).get_attribute("src") for i in range(3)] == [
        "/pixiv-auth-1.png",
        "/pixiv-auth-2.png",
        "/pixiv-auth-3.png",
    ]
    assert not page.locator("#guide img[src*='pixiv-guide']").count()
    assert not page.locator("#guide a[href*='accounts.pixiv.net/login']").count()
    assert not page.is_checked("#pixiv")
    assert page.is_hidden("#pixivCode")
    assert "未找到" in page.inner_text("#guideStatus")
    assert len(browser.contexts[0].pages) == 1
    assert page.evaluate("""() => {
        const t=document.querySelector('#tutorial');
        const hs=[...t.querySelectorAll('h3')];
        const kids=[...t.children];
        const i1=kids.indexOf(hs.find(e=>e.textContent.startsWith('1')));
        const i2=kids.indexOf(hs.find(e=>e.textContent.startsWith('2')));
        const start=kids.indexOf(document.querySelector('#startAuth'));
        const panel=kids.indexOf(document.querySelector('#authPanel'));
        return i1>=0 && i2>=0 && start>i1 && start<i2 && panel===start+1;
    }""")
    assert page.locator("#tutorial strong").count() > 0
    assert page.locator("#tutorial .hot").count() == 4
    tutorial = page.inner_text("#tutorial")
    assert "看完第1步再点击开始" in tutorial
    assert "3 · 注意" in tutorial
    assert "为什么普通登录页不算授权" not in tutorial
    assert "只想检查网络" not in tutorial
    assert "出错了怎么看" not in tutorial
    for img in shots.all():
        img.evaluate("el=>el.decode()")
    assert shots.first.get_attribute("role") == "button"
    # Clicking a tutorial image opens the large, resizable lightbox.
    shots.first.click()
    page.wait_for_selector("#shotZoom", state="visible")
    assert page.get_attribute("#zoomImg", "src").endswith("/pixiv-auth-1.png")
    assert page.get_attribute("#zoomOpen", "href").endswith("/pixiv-auth-1.png")
    assert page.is_visible("#guide")
    page.click("#zoomImg")
    assert page.locator("#zoomImg.actual").count() == 1
    assert page.inner_text("#zoomToggle") == "适应窗口"
    page.click("#zoomToggle")
    assert page.locator("#zoomImg.actual").count() == 0
    page.keyboard.press("Escape")
    page.wait_for_selector("#shotZoom", state="hidden")
    assert page.is_visible("#guide")
    assert page.is_visible("#prefs")
    shots.first.click()
    page.wait_for_selector("#shotZoom", state="visible")
    page.locator("#zoomBody").click(position={"x": 4, "y": 4})
    page.wait_for_selector("#shotZoom", state="hidden")
    assert page.is_visible("#guide")
    # An old backend without the new route must give an actionable error and
    # keep the local configuration status visible instead of a vague failure.
    page.route(
        "**/api/pixiv/auth/start",
        lambda route: route.fulfill(status=404, json={"detail": "Not Found"}),
        times=1,
    )
    page.click("#startAuth")
    page.wait_for_function(
        "document.querySelector('#guideStatus').textContent.includes('HTTP 404')"
    )
    assert "重新启动 SPFinder 后端" in page.inner_text("#guideStatus")
    assert page.is_hidden("#pixivCode")
    assert page.evaluate("window.__authOpened") == ""
    page.wait_for_function(
        "document.querySelector('#pixivStatus').textContent.includes('未找到')"
    )
    assert "未找到" in page.inner_text("#guideLocal")
    page.unroute("**/api/pixiv/auth/start")
    prefs_box = page.locator("#prefs").bounding_box()

    def click_around_guide():
        before = page.locator("#guide").bounding_box()
        for x, y in [(4, 4), (prefs_box["x"] + 12, prefs_box["y"] + 24)]:
            page.mouse.click(x, y)
            assert page.is_visible("#prefs")
            assert page.locator("#guide").bounding_box() == before

    click_around_guide()
    page.screenshot(path=".tmp/guide.png")
    bar = page.locator("#guideBar").bounding_box()
    page.mouse.move(bar["x"] + 35, bar["y"] + 16)
    page.mouse.down()
    page.mouse.move(bar["x"] + 95, bar["y"] + 50, steps=5)
    page.mouse.up()
    assert page.locator("#guideBar").bounding_box()["x"] > bar["x"] + 50
    click_around_guide()
    page.click("#guideBar button")
    page.wait_for_selector("#guide", state="hidden")
    page.click("#authorize")
    page.wait_for_selector("#guide")
    assert page.is_hidden("#pixivCode")
    assert page.is_visible("#startAuth")
    page.click("#startAuth")
    page.wait_for_selector("#pixivCode", state="visible")
    assert page.is_visible("#guide")
    assert page.is_visible("#authPanel")
    assert page.is_hidden("#startAuth")
    link = page.input_value("#authLink")
    assert page.evaluate("window.__authOpened") == link
    assert "app-api.pixiv.net/web/v1/login?" in link
    assert "code_challenge=" in link and "code_challenge_method=S256" in link
    assert "client=pixiv-android" in link
    assert page.get_attribute("#openAuth", "href") == link
    assert page.get_attribute("#openAuth", "target") == "_blank"
    assert len(browser.contexts[0].pages) == 1
    assert page.is_visible("#prefs")
    assert page.is_visible("#pixivCode")
    assert page.input_value("#authLink") == link
    page.keyboard.press("Escape")
    page.wait_for_selector("#guide", state="hidden")
    code_box = page.locator("#pixivCode").bounding_box()
    auth_box = page.locator("#authorize").bounding_box()
    assert code_box["x"] + code_box["width"] <= auth_box["x"] + 1
    # Re-opening the guide keeps the same pending round and link.
    page.click("#authorize")
    page.wait_for_selector("#guide")
    assert page.is_visible("#authPanel")
    assert page.is_hidden("#startAuth")
    assert page.input_value("#authLink") == link
    page.keyboard.press("Escape")
    page.wait_for_selector("#guide", state="hidden")
    # Empty and malformed input must not be submitted or end this round.
    page.click("#submitPixiv")
    assert "尚未提交" in page.inner_text("#pixivStatus")
    page.fill("#pixivCode", "a b")
    page.click("#submitPixiv")
    page.wait_for_function(
        "document.querySelector('#pixivStatus').textContent.includes('尚未提交')"
    )
    assert page.is_visible("#pixivCode")
    # Cancel clears the round without changing the local configuration.
    page.click("#cancelPixiv")
    page.wait_for_function(
        "document.querySelector('#guideStatus').textContent.includes('已取消')"
    )
    page.wait_for_selector("#pixivCode", state="hidden")
    assert not page.is_checked("#pixiv")
    assert "未找到" in page.text_content("#pixivStatus")
    # Mocked platform rejection and success exercise the visible states.
    page.route(
        "**/api/pixiv/auth/complete",
        lambda route: route.fulfill(
            json={
                "ok": False,
                "status": "failed",
                "category": "invalid_grant",
                "http_status": 400,
                "message": "授权未完成（invalid_grant，HTTP 400）。本次授权未被接受。",
            }
        ),
        times=1,
    )
    page.click("#authorize")
    page.wait_for_selector("#guide")
    page.click("#startAuth")
    page.wait_for_selector("#pixivCode", state="visible")
    assert page.is_visible("#guide")
    page.keyboard.press("Escape")
    page.wait_for_selector("#guide", state="hidden")
    page.fill("#pixivCode", "rejected-code")
    page.click("#submitPixiv")
    page.wait_for_function(
        "document.querySelector('#guideStatus').textContent.includes('invalid_grant')"
    )
    assert page.locator("#guideStatus.issue").count() == 1
    page.wait_for_function(
        "document.querySelector('#pixivStatus').textContent.includes('未找到')"
    )
    page.wait_for_selector("#pixivCode", state="hidden")
    assert not page.is_checked("#pixiv")
    page.route(
        "**/api/pixiv/auth/complete",
        lambda route: route.fulfill(
            json={
                "ok": True,
                "status": "success",
                "message": "授权成功，本机配置已保存。请点击底部「保存」使 Pixiv 生效。",
                "local": {"ready": True, "message": "已找到本机配置。"},
            }
        ),
        times=1,
    )
    page.click("#authorize")
    page.wait_for_selector("#guide")
    page.click("#startAuth")
    page.wait_for_selector("#pixivCode", state="visible")
    assert page.is_visible("#guide")
    page.keyboard.press("Escape")
    page.wait_for_selector("#guide", state="hidden")
    page.fill("#pixivCode", "accepted-code")
    page.click("#submitPixiv")
    page.wait_for_selector("#pixiv:checked")
    assert "授权成功" in page.inner_text("#pixivStatus")
    assert page.locator("#pixivStatus.ok").count() == 1
    assert page.locator("#guideStatus.ok").count() == 1
    assert page.is_hidden("#pixivCode")
    page.uncheck("#pixiv")
    page.unroute("**/api/pixiv/auth/complete")
    page.route(
        "**/api/pixiv/status",
        lambda route: route.fulfill(json={"ready": True, "message": "已找到本机配置"}),
        times=1,
    )
    page.click("#pixiv")
    page.wait_for_selector("#pixiv:checked")
    assert not page.is_visible("#guide")
    page.uncheck("#pixiv")
    for width in (320, 390, 768):
        page.set_viewport_size({"width": width, "height": 710})
        page.click("#authorize")
        page.wait_for_selector("#guide")
        page.click("#startAuth")
        page.wait_for_selector("#pixivCode", state="visible")
        assert page.is_visible("#guide")
        page.keyboard.press("Escape")
        page.wait_for_selector("#guide", state="hidden")
        assert page.evaluate(
            "['.fields','.formActions','#sites'].every(s=>{const e=document.querySelector(s);return e.scrollWidth<=e.clientWidth+1})"
        )
        page.click("#cancelPixiv")
        page.wait_for_selector("#pixivCode", state="hidden")
    page.set_viewport_size(viewport)
    page.fill("[name=count]", "70")
    page.click("#cancel")
    page.click("#settings")
    assert page.input_value("[name=count]") == "50"
    assert "尚未安装" in page.inner_text("#modelStatus")
    page.screenshot(path=".tmp/settings-first.png")
    page.fill("[name=model_dir]", str(base / "new-models"))
    page.fill("[name=cache_dir]", str(base / "new-cache"))
    assert "UTC" not in page.inner_text("#today")
    assert not page.is_checked("[name=daily]")
    assert not page.is_visible("[name=at]")
    assert page.locator("[name=device] option").all_text_contents() == ["CPU", "GPU"]
    assert page.locator("[name=tags]").count() == 0
    assert page.input_value("[name=network]") == "direct"
    page.select_option("[name=network]", "proxy")
    page.fill("[name=proxy_url]", "http://proxy.invalid:7777")
    checks = []

    def mock_probe(route):
        checks.append(route.request.post_data_json)
        route.fulfill(json={"ok": False, "message": "HTTP 429 · 请求过于频繁"})

    page.route("**/api/connection", mock_probe)
    for n, button in enumerate(page.locator("[data-test]").all(), 1):
        button.click()
        page.wait_for_function(
            "n=>document.querySelectorAll('.probe .issue').length===n", arg=n
        )
    assert len(checks) == 6 and all(
        t["network"] == "proxy" and t["proxy_url"] == "http://proxy.invalid:7777"
        for t in checks
    )
    page.select_option("[name=device]", "cuda")
    assert page.is_visible("#deviceHint")
    page.select_option("[name=device]", "cpu")
    page.check("[name=daily]")
    assert page.is_visible("[name=at]")
    page.uncheck("[name=daily]")
    for field, path in [
        ("favorites", seed),
        ("incoming", source),
        ("output", output),
        ("count", 8),
    ]:
        page.fill("[name=" + field + "]", str(path))
    for el in page.locator("input[name=sites]").all():
        el.uncheck()
    page.click("button[value=save]")
    page.wait_for_selector("#prefs", state="hidden")
    page.wait_for_function("state.config.proxy_url==='http://proxy.invalid:7777'")
    assert not page.evaluate("state.model || state.busy")
    assert (base / "new-cache/previews").is_dir()
    assert not list((base / "new-models").iterdir())
    page.click("#settings")
    local_model = Path(os.getenv("SPF_TEST_MODEL", "models/vision.onnx")).resolve()
    assert local_model.is_file(), "Provide SPF_TEST_MODEL for offline browser tests"
    page.fill("[name=model_dir]", str(local_model.parent))
    page.click("#download")
    page.wait_for_selector("#download", state="hidden")
    assert page.evaluate("state.model && !state.download.active")
    page.select_option("[name=network]", "direct")
    assert not page.is_visible("[name=proxy_url]")
    page.click("button[value=save]")
    page.wait_for_selector("#prefs", state="hidden")
    assert not page.evaluate("state.busy")
    page.click("#run")
    page.wait_for_selector("article img", timeout=30000)
    page.wait_for_timeout(300)
    page.screenshot(path=".tmp/gallery.png")
    assert len(list((base / "new-cache/previews").glob("*.jpg"))) == 20
    page.click("#settings")
    page.fill("[name=cache_dir]", str(base / "other-cache"))
    page.click("button[value=save]")
    page.wait_for_selector("#prefs", state="hidden")
    assert not list((base / "new-cache/previews").glob("*.jpg"))
    assert len(list((base / "other-cache/previews").glob("*.jpg"))) == 20
    page.reload()
    page.wait_for_selector("article img")
    assert page.locator("article").count() == 8
    scroll = page.evaluate("window.scrollTo(0,300); window.scrollY")
    assert scroll > 0
    cards = layout("#filters,article")
    for mode in ("dark", "light"):
        page.emulate_media(color_scheme=mode)
        page.wait_for_selector(f"html[data-theme={mode}]")
        assert (
            page.evaluate("scrollY") == scroll and layout("#filters,article") == cards
        )
    page.evaluate("window.scrollTo(0,0)")
    assert page.evaluate("state.config.network==='direct' && !state.config.daily")
    page.click("#selectAll")
    assert page.inner_text("#selectAll") == "取消全选"
    assert page.locator("article input:checked").count() == 8
    page.locator("article input").first.uncheck()
    assert page.inner_text("#selectAll") == "全选本页"
    page.locator("article input").first.check()
    assert page.inner_text("#selectAll") == "取消全选"
    page.click("#selectAll")
    assert page.locator("article input:checked").count() == 0
    assert page.is_hidden("#batch")
    page.locator("article img").first.click()
    page.click("#large")
    assert page.is_visible("#viewer") and page.is_visible("#shortcuts")
    page.mouse.click(5, 400)
    page.wait_for_selector("#viewer", state="hidden")
    page.locator("article img").first.click()
    page.keyboard.press("5")
    page.wait_for_selector("#viewActions .on")
    page.keyboard.press("k")
    page.wait_for_function('document.querySelectorAll("article").length===7')
    page.keyboard.press("Escape")
    page.locator("article .rejected").first.click()
    page.wait_for_function('document.querySelectorAll("article").length===6')
    page.click("#toast button")
    page.wait_for_function('document.querySelectorAll("article").length===7')
    page.locator("article input").nth(1).check()
    page.locator("article input").nth(2).check()
    page.click("#batch .rejected")
    page.wait_for_function('document.querySelectorAll("article").length===5')
    page.locator("article img").first.click()
    page.keyboard.press("s")
    page.wait_for_selector("#viewerHint")
    assert "未评分" in page.inner_text("#viewerHint")
    page.keyboard.press("4")
    page.wait_for_selector("#viewActions [data-star='4'].on")
    page.keyboard.press("s")
    page.wait_for_function('document.querySelectorAll("article").length===4')
    page.keyboard.press("Escape")
    page.locator("article input").first.check()
    page.locator("article input").nth(1).check()
    page.click("#batch .feedback")
    page.wait_for_function(
        'document.querySelector("#toast").innerText.includes("2 张未评分")'
    )
    page.click("#batch .deleted")
    page.wait_for_function('document.querySelectorAll("article").length===2')
    page.click("#toast button")
    page.wait_for_function('document.querySelectorAll("article").length===4')
    page.locator("article .deleted").first.click()
    page.wait_for_function('document.querySelectorAll("article").length===3')
    page.click("[data-tab=profile]")
    page.wait_for_selector("#profile .stat")
    assert "纯养料" in page.inner_text("#profile")
    page.wait_for_selector("#profile .stat:text('保留率') b:text('20%')")
    assert "已保留 1 / 已筛选 5 张" in page.inner_text("#profile")
    assert "评分推荐规则" in page.inner_text(".rules")
    assert "星" not in page.inner_text("#insightText")
    assert "正向样本 4 张" in page.inner_text("#evidence")
    page.wait_for_selector("#toast", state="hidden", timeout=8000)
    page.screenshot(path=".tmp/profile-light.png", full_page=True)
    page.emulate_media(color_scheme="dark")
    page.wait_for_selector("html[data-theme=dark]")
    page.screenshot(path=".tmp/profile-dark.png", full_page=True)
    for width in (320, 390, 768, 820):
        page.set_viewport_size({"width": width, "height": 810})
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.set_viewport_size({"width": 1280, "height": 850})
    page.click("[data-tab=all]")
    page.wait_for_selector("article")
    page.select_option("#filter", "feedback")
    page.wait_for_function('document.querySelectorAll("article").length===1')
    assert page.locator("article .on").count() == 4
    assert page.locator("article [data-star]").count() == 0
    page.click("article img")
    assert page.locator("#viewActions button").all_text_contents() == ["撤销决定"]
    assert not page.is_visible("#shortcuts")
    page.screenshot(path=".tmp/history-preview.png")
    sent = []
    page.on(
        "request",
        lambda req: sent.append(req.url) if req.url.endswith("/api/review") else None,
    )
    for key in ("1", "2", "3", "4", "5", "k", "d", "s", "Delete"):
        page.keyboard.press(key)
    page.mouse.click(4, 4)
    page.wait_for_selector("#viewer", state="hidden")
    assert not sent
    assert page.locator("article .on").count() == 4
    assert page.locator("article .actions button").all_text_contents() == [
        "撤销决定",
        "重新打分",
    ]
    left, right = layout("article .actions button")
    assert abs(left["width"] - right["width"]) < 1 and left["x"] < right["x"]
    page.click("[data-rating=edit]")
    assert page.locator("article .actions button").all_text_contents() == [
        "保存",
        "取消",
    ]
    page.click('[data-rating="2"]')
    page.click("[data-rating=cancel]")
    assert page.locator("article .on").count() == 4
    page.click("[data-rating=edit]")
    page.click('[data-rating="1"]')
    page.click("[data-rating=save]")
    page.wait_for_selector("[data-rating=edit]")
    assert page.locator("article .on").count() == 1
    assert page.request.get(url + "/api/items?status=feedback").json()[0]["stars"] == 1
    page.screenshot(path=".tmp/ratings.png")
    page.select_option("#filter", "deleted")
    page.wait_for_selector("article .stars:text('不参与学习')")
    assert page.locator("article [data-star]").count() == 0
    page.select_option("#filter", "kept")
    page.wait_for_function('document.querySelectorAll("article .on").length===5')
    assert page.locator("article .on").count() == 5
    assert page.locator("article img").count() == 1
    page.click("article img")
    page.click("#viewActions [data-action=undo]")
    page.wait_for_selector("#viewer", state="hidden")
    page.wait_for_selector("article", state="detached")
    page.select_option("#filter", "all")
    page.wait_for_function('document.querySelectorAll("article img").length===8')
    assert page.locator("article .missing").count() == 0
    assert not page.locator("article [data-star]").count()
    page.locator('article:has(.caption :text("待筛选")) img').first.click()
    assert page.is_hidden("#shortcuts")
    assert page.locator("#viewActions button").count() == 0
    page.keyboard.press("1")
    page.keyboard.press("k")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Escape")
    assert len(sent) == 1
    page.click("[data-tab=pending]")
    page.wait_for_function('document.querySelectorAll("article").length===4')
    page.locator("article:has(.on) img").first.click()
    page.keyboard.press("2")
    page.wait_for_function('document.querySelectorAll("#viewActions .on").length===2')
    page.click("#closeView")
    assert len(list(output.glob("*.png"))) == 1
    assert len(list(source.glob("*.png"))) == 21
    assert len(list(seed.glob("*.png"))) == 2
    assert not errors, errors
    print("Browser import, stars, export, undo, multi-select, profile and history OK")
    browser.close()

scratch.cleanup()

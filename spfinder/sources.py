import hashlib
import io
import os
import random
import shutil
import time
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlparse

import requests
from PIL import Image, ImageOps

from . import storage
from .storage import ROOT, SITES, db, kept_tags

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".avif"}
HEADERS = {"User-Agent": "SPFinder/0.1 (personal illustration reader)"}


def proxies(proxy):
    return {"http": proxy, "https": proxy} if proxy else {}


def http_status(code):
    reason = {
        400: "请求格式不被接受",
        401: "需要有效的身份验证",
        403: "站点拒绝访问，可能有权限或访问限制",
        404: "找不到接口或文件",
        405: "接口不支持此请求方式",
        407: "代理要求身份验证，本项目不支持带账号的代理",
        408: "服务器等待请求超时",
        410: "资源已移除",
        429: "请求过于频繁，请稍后重试",
        500: "服务内部错误",
        502: "网关未获得有效响应",
        503: "服务暂时不可用",
        504: "网关等待上游超时",
    }.get(code)
    if not reason:
        reason = (
            "连接成功"
            if 200 <= code < 300
            else "发生重定向"
            if 300 <= code < 400
            else "服务器异常"
            if code >= 500
            else "请求未被接受"
        )
    return f"HTTP {code} · {reason}"


def network_error(exc):
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return http_status(exc.response.status_code)
    if isinstance(exc, requests.exceptions.ProxyError):
        if "Tunnel connection failed: 407" in str(exc):
            return http_status(407)
        return "代理连接失败，请检查代理地址、端口及服务是否已启动"
    if isinstance(exc, requests.exceptions.SSLError):
        return "TLS 验证失败，请检查证书、系统时间和代理"
    if isinstance(exc, requests.Timeout):
        return "联网请求超时，请检查网络或稍后重试"
    if isinstance(exc, requests.exceptions.TooManyRedirects):
        return "重定向次数过多，请检查网络登录页或代理"
    if isinstance(exc, requests.ConnectionError):
        if "NameResolutionError" in str(exc):
            return "域名解析失败，请检查 DNS 和网络"
        return "连接失败，请检查网络、代理和目标站点是否可达"
    if isinstance(exc, requests.RequestException):
        return "网络请求失败，请检查联网设置"
    return f"{type(exc).__name__} {str(exc)[-110:]}"


def request(url, *, proxy, **kwargs):
    for attempt in range(2):
        try:
            # Do not let inherited environment settings bypass the proxy.
            with requests.Session() as session:
                session.trust_env = False
                response = session.get(url, proxies=proxies(proxy), **kwargs)
            if attempt or response.status_code not in (502, 503, 504):
                return response
            response.close()
        except requests.exceptions.ProxyError:
            raise
        except (requests.Timeout, requests.ConnectionError):
            if attempt:
                raise
            if "params" in kwargs and kwargs["params"]["limit"] > 5:
                kwargs["params"] = {**kwargs["params"], "limit": 5}
        time.sleep(2)


def fetch(url, site, limit=80_000_000, *, proxy):
    host = urlparse(url).hostname or ""
    if site == "Pixiv":
        allowed = host.endswith(".pximg.net")
    else:
        domain = "donmai.us" if site == "Danbooru" else SITES[site]
        allowed = host == domain or host.endswith("." + domain)
    if not url.startswith("https://") or not allowed:
        raise ValueError("来源域名不符")
    with request(
        url,
        proxy=proxy,
        headers={**HEADERS, "Referer": f"https://{SITES[site]}/"},
        stream=True,
        timeout=(8, 30),
        allow_redirects=False,
    ) as response:
        response.raise_for_status()
        buf = io.BytesIO()
        for chunk in response.iter_content(131072):
            if buf.tell() + len(chunk) > limit:
                raise ValueError("图片超过大小限制")
            buf.write(chunk)
        return buf.getvalue()


def preview_image(data):
    with Image.open(io.BytesIO(data)) as raw:
        if raw.width * raw.height > 80_000_000:
            raise ValueError("图片尺寸过大")
        im = ImageOps.exif_transpose(raw).convert("RGB")
    im.thumbnail((1000, 1000))
    return im


def fingerprint(im):
    small = im.resize((20, 20)).quantize(colors=16)
    return hashlib.sha256(small.convert("RGB").tobytes()).hexdigest()


def save_image(
    data,
    src,
    site,
    original,
    preview_dir,
    seed=False,
    artist="",
    tags="",
    rating="",
    md5=None,
    reserve=None,
):
    sha = None
    if src is None:
        sha = hashlib.sha256(data).hexdigest()
        src = "local:" + sha
    digest = md5 or (hashlib.md5(data).hexdigest() if site == "本地" else None)
    with db() as c:
        if c.execute(
            "SELECT 1 FROM pictures WHERE digest=? OR src=?", (digest, src)
        ).fetchone():
            if seed:
                c.execute(
                    "UPDATE pictures SET status='seed' WHERE digest=? AND status IN ('pool','pending')",
                    (digest,),
                )
            return 0
    im = preview_image(data)
    fp = fingerprint(im)
    thumb = (sha or hashlib.sha256(data).hexdigest()) + ".jpg"
    with db() as c:
        if c.execute("SELECT 1 FROM pictures WHERE fp=?", (fp,)).fetchone():
            return 0
        if not seed:
            path = preview_dir / thumb
            with path.open("xb") as f:
                im.save(f, format="JPEG", quality=89)
                size = f.tell()
        c.execute(
            """INSERT INTO pictures(src,site,original,digest,fp,thumb,status,artist,tags,rating)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                src,
                site,
                original,
                digest,
                fp,
                thumb,
                "seed" if seed else "pool",
                artist,
                tags,
                rating,
            ),
        )
    if not seed and reserve:
        reserve(size)
    return 1


def scanned(cfg, report, space, reserve):
    total = failures = 0
    for directory in cfg.input_dirs:
        seed = directory in cfg.favorites
        for base, dirs, files in os.walk(directory):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".")
                and (Path(base) / d).resolve() not in (ROOT, cfg.preview_dir)
            ]
            for name in files:
                path = Path(base) / name
                if path.is_symlink() or path.suffix.lower() not in EXTENSIONS:
                    continue
                try:
                    info = path.stat()
                    stamp = f"{info.st_mtime_ns}:{info.st_size}:{seed}"
                    with db() as c:
                        if c.execute(
                            "SELECT 1 FROM scans WHERE path=? AND stamp=?",
                            (str(path), stamp),
                        ).fetchone():
                            continue
                    if not seed and not space():
                        return total, failures
                    if info.st_size > 100_000_000:
                        raise ValueError("文件过大")
                    total += save_image(
                        path.read_bytes(),
                        None,
                        "本地",
                        str(path),
                        cfg.preview_dir,
                        seed,
                        reserve=reserve,
                    )
                    with db() as c:
                        c.execute("REPLACE INTO scans VALUES (?,?)", (str(path), stamp))
                    if total % 20 == 0:
                        report(f"扫描本地图片 · 新增 {total} 张")
                except (OSError, ValueError, Image.DecompressionBombError):
                    failures += 1
    return total, failures


def listing_url(site):
    endpoint = "/posts.json" if site == "Danbooru" else "/post.json"
    return "https://" + SITES[site] + endpoint


def listings(site, tags, page, general, limit, *, proxy):
    if site == "Pixiv":
        yield from pixiv_listings(tags, limit, proxy=proxy)
        return
    dan = site == "Danbooru"
    query = ("rating:g " if dan else "rating:s ") if general else ""
    r = request(
        listing_url(site),
        proxy=proxy,
        headers=HEADERS,
        timeout=15,
        params={"tags": (query + tags).strip(), "page": page, "limit": limit},
    )
    r.raise_for_status()
    for p in r.json():
        if general and p.get("rating") != ("g" if dan else "s"):
            continue
        url = p.get("file_url") or ""
        if (
            not url
            or PurePosixPath(urlparse(url).path).suffix.lower() not in EXTENSIONS
            or p.get("is_deleted")
        ):
            continue
        preview = p.get("large_file_url") if dan else p.get("sample_url")
        if dan and (not preview or preview == url):
            variants = (p.get("media_asset") or {}).get("variants") or []
            preview = next(
                (v.get("url") for v in variants if v.get("type") == "720x720"), None
            )
        fallback = p.get("preview_file_url") or p.get("preview_url")
        if not preview or preview == url:
            preview = fallback
        if not preview:
            continue
        yield {
            "src": site + ":" + str(p["id"]),
            "site": site,
            "original": url,
            "preview": preview,
            "fallback": fallback,
            "artist": p.get("tag_string_artist", ""),
            "tags": p.get("tag_string_general", p.get("tags", "")),
            "rating": p.get("rating", ""),
            "md5": p.get("md5"),
        }


def pixiv_listings(tags, limit, *, proxy):
    token_file = storage.DATA / "pixiv_refresh_token"
    if not token_file.is_file():
        raise RuntimeError("Pixiv 尚未授权，请在设置中点击「授权来源」完成授权")
    token = token_file.read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("Pixiv refresh token 文件为空")
    try:
        from pixivpy3 import AppPixivAPI
    except ImportError as exc:
        raise RuntimeError("缺少 pixivpy3，请重新安装项目依赖") from exc
    api = AppPixivAPI(proxies=proxies(proxy), timeout=(10, 30))
    api.requests.trust_env = False
    try:
        api.auth(refresh_token=token)
        rotated = getattr(api, "refresh_token", None)
        if rotated and rotated != token:
            storage.save_refresh_token(rotated, token_file)
        elif os.name == "posix":
            token_file.chmod(0o600)
        offset = None
        yielded = 0
        while yielded < limit:
            if tags:
                result = api.search_illust(
                    word=tags, search_target="partial_match_for_tags", offset=offset
                )
            else:
                result = api.illust_recommended(content_type="illust", offset=offset)
            illustrations = result.get("illusts", [])
            if not illustrations:
                break
            for p in illustrations:
                if yielded >= limit:
                    break
                image = p.get("image_urls") or {}
                original = (
                    (p.get("meta_single_page") or {}).get("original_image_url")
                    or image.get("large")
                    or image.get("medium")
                )
                preview = image.get("medium") or image.get("square_medium") or original
                if not original or not preview:
                    continue
                yield {
                    "src": "Pixiv:" + str(p["id"]),
                    "site": "Pixiv",
                    "original": original,
                    "preview": preview,
                    "fallback": image.get("square_medium"),
                    "artist": str((p.get("user") or {}).get("name", "")),
                    "tags": " ".join(t.get("name", "") for t in p.get("tags", [])),
                    "rating": str(p.get("x_restrict", 0)),
                    "md5": None,
                }
                yielded += 1
            next_url = result.get("next_url")
            if not next_url:
                break
            offset = (parse_qs(urlparse(next_url).query).get("offset") or [None])[0]
            if offset is None:
                break
    except Exception as exc:
        raise RuntimeError("Pixiv API 请求失败，请检查网络或授权状态") from exc


def collect(cfg, report):
    budget = cfg.cache_mb * 1024**2
    used = 0
    for p in cfg.preview_dir.glob("*.jpg"):
        try:
            used += p.stat().st_size
        except FileNotFoundError:
            pass  # A review can remove its preview during this scan.

    def space():
        return not (used > budget or shutil.disk_usage(cfg.preview_dir).free < 1024**3)

    # Only evict unreviewed reserve images, never pending or retained files.
    threshold = budget * 0.85
    if used >= threshold:
        with db() as c:
            for row in c.execute(
                "SELECT id,thumb FROM pictures WHERE status='pool' AND vector IS NOT NULL ORDER BY created"
            ).fetchall():
                if used < threshold:
                    break
                p = cfg.preview_dir / row["thumb"]
                if p.exists():
                    used -= p.stat().st_size
                    p.unlink()
                c.execute(
                    "UPDATE pictures SET status='expired',vector=NULL WHERE id=?",
                    (row["id"],),
                )

    def reserve(size):
        nonlocal used
        used += size

    local, bad = scanned(cfg, report, space, reserve)
    notes = [f"本地新增 {local}，异常 {bad}"]
    failed_sites = []
    if cfg.sites:
        notes.append("联网方式：使用代理" if cfg.proxy else "联网方式：直连")
        with db() as c:
            liked = kept_tags(c)
        topics = [t for t, _ in liked.most_common(20) if len(t) > 3 and ":" not in t]
    for i, site in enumerate(cfg.sites):
        quota = (cfg.budget + i) // len(cfg.sites)
        added = errors = attempts = 0
        if not quota:
            continue
        failures = 0
        for j in range(4 + quota // 50):
            if attempts >= quota or errors >= 5 or not space():
                break
            tag = random.choice(topics) if topics and j % 3 == 1 else ""
            page = 1 if not j else random.randint(2, 350 if not tag else 10)
            report(f"{site} · 采集预览 {added} / {quota}")
            try:
                for item in listings(
                    site,
                    tag,
                    page,
                    cfg.general,
                    min(100, max(5, quota // 2)),
                    proxy=cfg.proxy,
                ):
                    if attempts >= quota or errors >= 5 or not space():
                        break
                    with db() as c:
                        if c.execute(
                            "SELECT 1 FROM pictures WHERE src=? OR digest=?",
                            (item["src"], item["md5"]),
                        ).fetchone():
                            continue
                    attempts += 1
                    time.sleep(0.5)
                    try:
                        primary = item.pop("preview")
                        fallback = item.pop("fallback")
                        try:
                            data = fetch(primary, site, 12_000_000, proxy=cfg.proxy)
                            with Image.open(io.BytesIO(data)) as check:
                                check.verify()
                        except (ValueError, OSError) as exc:
                            if isinstance(
                                exc, requests.HTTPError
                            ) and exc.response.status_code in (403, 429):
                                raise
                            if not fallback or fallback == primary:
                                raise
                            time.sleep(0.5)
                            data = fetch(fallback, site, 12_000_000, proxy=cfg.proxy)
                        added += save_image(
                            data, preview_dir=cfg.preview_dir, reserve=reserve, **item
                        )
                    except (ValueError, OSError, Image.DecompressionBombError) as exc:
                        if not errors:
                            message = network_error(exc)
                            if site == "Pixiv" and isinstance(
                                exc, (requests.Timeout, requests.ConnectionError)
                            ):
                                hint = (
                                    "请检查 pximg.net 的代理分流和节点"
                                    if cfg.proxy
                                    else "请检查 pximg.net 是否可直连"
                                )
                                message += f"。已取得作品列表，{hint}"
                            notes.append(f"{site} 预览失败 {message}")
                        if isinstance(
                            exc, requests.HTTPError
                        ) and exc.response.status_code in (403, 429):
                            raise
                        errors += 1
                    if attempts % 5 == 0:
                        report(f"{site} · 采集预览 {added} / {quota}")
                time.sleep(1)
            except (ValueError, OSError, KeyError, TypeError, RuntimeError) as e:
                failures += 1
                notes.append(f"{site} 采集失败 {network_error(e)}")
                break
        if not added and (failures or (attempts and errors == attempts)):
            failed_sites.append(site)
        notes.append(f"{site} 新增 {added}，异常 {errors + failures}")
    if not space():
        notes.append("缓存预算或磁盘余量不足，本次提前停止采集")
    return notes, failed_sites


def original_bytes(row, *, proxy):
    local = row["site"] == "本地"
    data = (
        Path(row["original"]).read_bytes()
        if local
        else fetch(row["original"], row["site"], proxy=proxy)
    )
    if row["digest"] and hashlib.md5(data).hexdigest() != row["digest"]:
        raise ValueError("原图校验不一致")
    return data


def export_prefix(row, data):
    return f"SPF-{row['id']}-{hashlib.sha256(data).hexdigest()[:12]}"


def rebuild_preview(row, *, proxy):
    if row["exported"]:
        try:
            data = Path(row["exported"]).read_bytes()
            prefix = export_prefix(row, data)
            if Path(row["exported"]).name.startswith(prefix):
                return preview_image(data)
        except (OSError, ValueError, Image.DecompressionBombError):
            pass  # The user may have moved or replaced the exported file.
    return preview_image(original_bytes(row, proxy=proxy))


def export(row, out, *, cancelled=None, proxy):
    data = original_bytes(row, proxy=proxy)
    with Image.open(io.BytesIO(data)) as im:
        ext = im.format.lower().replace("jpeg", "jpg")
        im.verify()
    if cancelled and cancelled():
        return None
    out.mkdir(parents=True, exist_ok=True)
    prefix = export_prefix(row, data)
    for n in range(100):
        dest = out / (prefix + ("-" + str(n) if n else "") + "." + ext)
        try:
            fh = dest.open("xb")
        except FileExistsError:
            # A restart may happen after the write but before the DB commit.
            if (
                dest.is_file()
                and not dest.is_symlink()
                and dest.stat().st_size == len(data)
                and dest.read_bytes() == data
            ):
                return str(dest)
            continue
        try:
            with fh:
                fh.write(data)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return str(dest)
    raise OSError("导出文件名冲突")

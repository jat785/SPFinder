"""On-demand, credential-free tests of the endpoints used by settings."""

import os
import stat
from importlib.util import find_spec
from typing import Literal

import requests
from pydantic import BaseModel, ConfigDict, Field

from . import assets, sources, storage


def pixiv_status():
    path = storage.DATA / "pixiv_refresh_token"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"ready": False, "message": "未找到本机 Pixiv 授权配置。"}
    except OSError:
        return {"ready": False, "message": "无法检查授权配置，请检查数据目录的权限。"}
    if (
        not stat.S_ISREG(info.st_mode)
        or not info.st_size
        or not os.access(path, os.R_OK)
    ):
        return {"ready": False, "message": "授权配置为空、不可读或不是普通文件。"}
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        return {
            "ready": False,
            "message": "授权配置必须归当前用户所有，且仅自己可读写。",
        }
    if find_spec("pixivpy3") is None:
        return {"ready": False, "message": "缺少 Pixiv 来源组件，请重新安装应用依赖。"}
    return {"ready": True, "message": "已找到本机配置。授权是否有效以实际采集为准。"}


class Probe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: Literal["network", "model", "Danbooru", "Yande.re", "Konachan", "Pixiv"]
    network: Literal["direct", "proxy"]
    proxy_url: str = Field("", max_length=512)


def probe(body: Probe):
    cfg = storage.Config(network=body.network, proxy_url=body.proxy_url)
    try:
        proxy = cfg.proxy
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}
    target = body.target
    headers = dict(sources.HEADERS)
    if target == "network":
        url = "https://huggingface.co/"
    elif target == "model":
        url = assets.URL
        headers["Range"] = "bytes=0-0"
    elif target == "Pixiv":
        url = "https://accounts.pixiv.net/login"
    else:
        url = sources.listing_url(target) + "?limit=1"
    try:
        with requests.Session() as session:
            session.trust_env = False
            session.max_redirects = 4
            with session.get(
                url,
                proxies=sources.proxies(proxy),
                headers=headers,
                stream=True,
                timeout=(5, 8),
                allow_redirects=True,
            ) as response:
                code = response.status_code
                ok = 200 <= code < 300
                message = sources.http_status(code)
                mime = response.headers.get("Content-Type", "").lower()
                if ok and target == "model" and ("html" in mime or "json" in mime):
                    ok, message = (
                        False,
                        f"HTTP {code} · 未返回模型文件，请检查网络登录页或访问限制",
                    )
                elif (
                    ok
                    and target in storage.SITES
                    and target != "Pixiv"
                    and "json" not in mime
                ):
                    ok, message = (
                        False,
                        f"HTTP {code} · 未返回图片列表接口的 JSON，可能需要网页验证",
                    )
                elif ok and target == "Pixiv":
                    message += "（仅登录页，未验证授权）"
                return {"ok": ok, "message": message}
    except requests.RequestException as exc:
        return {"ok": False, "message": sources.network_error(exc)}

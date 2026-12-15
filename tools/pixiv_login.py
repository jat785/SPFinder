"""Authorize this local SPFinder installation with Pixiv using OAuth PKCE.

The Pixiv password is entered only in the browser. The short-lived
authorization code is read without echo and exchanged locally; only the
refresh token is kept, under the project's data directory with mode 0600.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spfinder import pixiv_auth
from spfinder.pixiv_auth import AUTH_ERRORS
from spfinder.storage import (
    DATA,
    config,
    write_private,
)
from spfinder.storage import save_refresh_token as write_refresh_token


def exchange_failure(category: str) -> RuntimeError:
    # Save only a fixed label for --status, never upstream text or input.
    message = AUTH_ERRORS[category]
    try:
        write_private(DATA / "pixiv_login_error", category)
    except OSError:
        pass
    return BrowserError(f"授权未完成（{category}）。{message}")


def configure_network() -> None:
    """Use the same explicit network choice as the local web app."""
    try:
        proxy = config().proxy
    except ValueError as exc:
        raise BrowserError("请先在设置中检查并保存有效的代理地址。") from exc
    if proxy and urlsplit(proxy).scheme != "http":
        raise BrowserError("浏览器向导仅支持直连或 HTTP 代理，请先在设置中调整。")
    for key in (
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
    ):
        if proxy:
            os.environ[key] = proxy
        else:
            os.environ.pop(key, None)
    os.environ["no_proxy"] = "localhost,127.0.0.1,::1" if proxy else "*"
    os.environ["NO_PROXY"] = os.environ["no_proxy"]


def _write_firefox_proxy_profile(profile: Path) -> None:
    """Apply the saved direct or proxy mode only to this disposable profile."""
    proxy = config().proxy
    prefs = {"network.proxy.type": 0}
    if proxy:
        endpoint = urlsplit(proxy)
        prefs["network.proxy.type"] = 1
        for scheme in ("http", "ssl"):
            prefs[f"network.proxy.{scheme}"] = endpoint.hostname
            prefs[f"network.proxy.{scheme}_port"] = endpoint.port
        prefs["network.proxy.no_proxies_on"] = "localhost, 127.0.0.1, ::1"
        prefs["network.proxy.failover_direct"] = False
    (profile / "user.js").write_text(
        "\n".join(
            f"user_pref({json.dumps(key)}, {json.dumps(value)});"
            for key, value in prefs.items()
        )
        + "\n",
        encoding="utf-8",
    )


def _start_proxy_firefox(login_url: str, profile: Path) -> subprocess.Popen:
    firefox = shutil.which("firefox")
    if not firefox:
        raise RuntimeError("找不到 Firefox。请安装 Firefox 后再运行本向导。")
    _write_firefox_proxy_profile(profile)
    return subprocess.Popen(
        [firefox, "--no-remote", "--profile", str(profile), login_url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _stop_browser(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


def _open_edge(login_url: str) -> None:
    """Open a tab in the user's Edge, without managing the existing browser."""
    edge = shutil.which("microsoft-edge") or shutil.which("microsoft-edge-stable")
    if not edge:
        raise BrowserError("找不到 Microsoft Edge。")
    # A running Edge can ignore launch flags. Check the desktop proxy first.
    proxy = config().proxy
    mode = "manual" if proxy else "none"
    settings = [("org.gnome.system.proxy", "mode", repr(mode))]
    if proxy:
        endpoint = urlsplit(proxy)
        for scheme in ("http", "https"):
            schema = f"org.gnome.system.proxy.{scheme}"
            settings.extend(
                [
                    (schema, "host", repr(endpoint.hostname)),
                    (schema, "port", str(endpoint.port)),
                ]
            )
    try:
        for schema, key, expected in settings:
            value = subprocess.check_output(
                ["gsettings", "get", schema, key], text=True, timeout=3
            )
            if value.strip() != expected:
                raise BrowserError("系统代理与已保存的网络设置不一致，未打开 Edge。")
    except (OSError, subprocess.SubprocessError) as exc:
        raise BrowserError("无法检查 GNOME 系统代理，请改用临时 Firefox。") from exc
    print("将使用日常 Edge。请确认 Edge 使用系统代理，且没有扩展覆盖代理设置。")
    process = subprocess.Popen(
        [edge, login_url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        status = process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        return
    if status:
        raise BrowserError("Edge 未能启动，请检查桌面会话。")


class BrowserError(RuntimeError):
    """Browser setup errors with safe, fixed messages."""


@contextmanager
def _login_window(login_url: str, *, edge: bool):
    if edge:
        _open_edge(login_url)
        yield
        return
    temp = Path(config().cache_dir) / "temp"
    temp.mkdir(mode=0o700, parents=True, exist_ok=True)

    print("将按已保存的网络设置打开临时 Firefox 窗口。")
    process = None
    with tempfile.TemporaryDirectory(prefix="pixiv-login-", dir=temp) as profile_dir:
        try:
            process = _start_proxy_firefox(login_url, Path(profile_dir))
            time.sleep(1)
            if process.poll() is not None:
                raise BrowserError("Firefox 未能启动；请检查桌面会话和网络设置。")
            yield
        finally:
            _stop_browser(process)


def authorize(*, edge: bool = False) -> str:
    """Run the user-driven PKCE flow and return its refresh token."""
    configure_network()
    verifier, challenge = pixiv_auth.generate_pkce()
    login_url = pixiv_auth.build_login_url(challenge)
    with _login_window(login_url, edge=edge):
        print("请在 Pixiv 页面登录；密码和验证码只输入该浏览器，不会输入到 SPFinder。")
        print("请只用本轮新授权码。旧窗口的授权码不能在这里使用。")
        while True:
            pasted = getpass.getpass("本轮授权 code（输入不回显，Ctrl+C 取消）: ")
            try:
                code = pixiv_auth.extract_code(pasted)
            except pixiv_auth.InputError:
                print("输入为空或格式不正确，尚未提交。请在此窗口重新输入。")
                continue
            break
        try:
            return pixiv_auth.request_token(code, verifier, config().proxy)
        except pixiv_auth.TokenError as exc:
            raise exchange_failure(exc.category) from None


def report_status() -> int:
    """Report file metadata and a fixed failure label, never credentials."""
    try:
        info = (DATA / "pixiv_refresh_token").lstat()
    except FileNotFoundError:
        print("Pixiv 尚未保存本机授权。")
        diagnostic = DATA / "pixiv_login_error"
        try:
            if (
                stat.S_ISREG(diagnostic.lstat().st_mode)
                and diagnostic.stat().st_size < 64
            ):
                category = diagnostic.read_text(encoding="ascii")
                if category in AUTH_ERRORS:
                    print(f"上次记录的错误（{category}）。{AUTH_ERRORS[category]}")
        except (OSError, UnicodeError):
            pass
        return 1
    except OSError:
        print("无法检查 Pixiv 本机授权文件。")
        return 2
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_mode & 0o077
        or info.st_uid != os.getuid()
    ):
        print("Pixiv 授权文件类型、所有者或权限异常。")
        return 2
    if not info.st_size:
        print("Pixiv 本机授权文件为空。")
        return 1
    print("Pixiv 本机授权文件已保存，尚未联网验证。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SPFinder 本机 Pixiv 授权")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--edge", action="store_true", help="使用日常 Edge 打开授权页，仍需手动完成授权"
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="检查授权状态及错误分类，不读取凭据、不联网",
    )
    args = parser.parse_args(argv)
    if args.status:
        return report_status()
    try:
        token = authorize(edge=args.edge)
        path = write_refresh_token(token, DATA / "pixiv_refresh_token")
    except BrowserError as exc:
        print(str(exc))
        return 1
    except KeyboardInterrupt:
        print("\n已取消授权；未保存新令牌。")
        return 130
    except Exception as exc:  # noqa: BLE001 - never print code/token-bearing upstream errors
        print(f"授权未完成（{type(exc).__name__}）。未记录输入内容。")
        return 1
    try:
        (DATA / "pixiv_login_error").unlink(missing_ok=True)
    except OSError:
        pass
    print(f"Pixiv 本机授权完成，令牌已安全保存在：{path}")
    print("现在回到 SPFinder 设置勾选 Pixiv，点击「保存」，再回首页点「生成推荐」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Pixiv PKCE protocol shared by the settings page and Linux helper."""

from __future__ import annotations

import threading
import time
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import parse_qs, urlencode, urlsplit

import requests

from . import sources, storage

LOGIN_URL = "https://app-api.pixiv.net/web/v1/login"
TOKEN_URL = "https://oauth.secure.pixiv.net/auth/token"
CALLBACK_URI = "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback"
HEADERS = {
    "user-agent": "PixivIOSApp/7.13.3 (iOS 14.6; iPhone13,2)",
    "app-os-version": "14.6",
    "app-os": "ios",
}
SESSION_SECONDS = 30 * 60

AUTH_ERRORS = {
    "invalid_grant": "本次授权未被接受，可能已过期、已使用或与本轮请求不匹配。",
    "invalid_client": "客户端身份验证失败。请暂停重试，检查应用接入配置。",
    "unauthorized_client": "客户端未获准使用这种授权方式。请暂停重试。",
    "invalid_request": "服务端判定请求格式或参数不正确。",
    "unsupported_grant_type": "服务端不支持这种授权方式。",
    "invalid_scope": "服务端不接受应用请求的权限范围。",
    "access_denied": "服务端拒绝了授权请求。",
    "temporarily_unavailable": "服务暂时不可用，请稍后再试。",
    "server_error": "服务端处理授权时发生错误。",
    "rate_limited": "请求过于频繁，请暂停重试。",
    "network_error": "未能取得有效的授权响应，请检查网络与代理。",
    "missing_refresh_token": "响应缺少长期授权信息，无法保存。",
    "unknown_response": "响应缺少令牌，未识别出具体原因。请暂停重试。",
    "http_error": "平台拒绝了授权请求，请稍后重试。",
    "local_config": "无法保存本机授权配置，请检查数据目录的权限和可用空间。",
}

SUCCESS_MESSAGE = (
    "授权成功，本机配置已保存。请勾选 Pixiv 并点击底部「保存」，"
    "回到首页后再点「生成推荐」时才会实际使用。"
)
EXPIRED_MESSAGE = "本轮授权请求已失效，请重新点击「授权来源」获取新链接。"


class InputError(ValueError):
    """Malformed pasted code. Never include the pasted text in the error."""


@dataclass
class Session:
    verifier: str
    login_url: str
    created: float
    status: str = "pending"
    category: str = ""
    http_status: int | None = None
    message: str = ""


_lock = threading.Lock()
_session: Session | None = None


def generate_pkce() -> tuple[str, str]:
    verifier = token_urlsafe(32)
    digest = urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=")
    return verifier, digest.decode("ascii")


def build_login_url(challenge: str) -> str:
    params = {
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "client": "pixiv-android",
    }
    return f"{LOGIN_URL}?{urlencode(params)}"


def extract_code(text: str) -> str:
    """Accept a bare code, a code=... fragment, or a full callback URL."""
    pasted = (text or "").strip()
    if not pasted:
        raise InputError()
    if "=" in pasted:
        query = pasted.partition("?")[2] if "?" in pasted else pasted
        codes = parse_qs(urlsplit(f"?{query}").query).get("code", [])
        code = codes[0].strip() if codes else ""
    else:
        code = pasted
    if not code or any(character.isspace() for character in code):
        raise InputError()
    return code


def _classify_body(body) -> str | None:
    if not isinstance(body, dict):
        return None
    errors = body.get("errors")
    system = errors.get("system") if isinstance(errors, dict) else None
    for field in (body.get("error"), system):
        candidates = (
            (field.get("code"), field.get("message"))
            if isinstance(field, dict)
            else (field,)
        )
        for error in candidates:
            if isinstance(error, str) and error in AUTH_ERRORS:
                return error
    if body.get("status") == 429 or body.get("status_code") == 429:
        return "rate_limited"
    return None


class TokenError(Exception):
    """Only allow fixed error labels, never the raw response or request."""

    def __init__(
        self, category: str, http_status: int | None = None, message: str = ""
    ):
        self.category = category
        self.http_status = http_status
        if not message:
            note = f"（{sources.http_status(http_status)}）" if http_status else ""
            message = f"授权未完成（{category}）。{AUTH_ERRORS[category]}{note}"
        super().__init__(message)


def request_token(code: str, verifier: str, proxy: str | None) -> str:
    try:
        from pixivpy3 import AppPixivAPI
    except ImportError:
        raise TokenError(
            "local_config", message="缺少 Pixiv 来源组件，请重新安装应用依赖。"
        ) from None

    payload = {
        "client_id": AppPixivAPI.client_id,
        "client_secret": AppPixivAPI.client_secret,
        "include_policy": "true",
        "code": code,
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": CALLBACK_URI,
    }
    try:
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                TOKEN_URL,
                data=payload,
                headers=HEADERS,
                proxies=sources.proxies(proxy),
                timeout=10,
            )
    except requests.RequestException as exc:
        raise TokenError(
            "network_error", message=f"网络问题：{sources.network_error(exc)}"
        ) from None

    status_code = response.status_code
    try:
        body = response.json()
    except (ValueError, RecursionError):
        body = None
    if not 200 <= status_code < 300:
        category = _classify_body(body)
        if category is None:
            if status_code == 429:
                category = "rate_limited"
            elif status_code >= 500:
                category = "server_error"
            else:
                category = "http_error"
        raise TokenError(category, status_code)
    if not isinstance(body, dict) or "access_token" not in body:
        raise TokenError(_classify_body(body) or "unknown_response")
    refresh = body.get("refresh_token")
    if not storage.valid_refresh_token(refresh):
        raise TokenError("missing_refresh_token")
    return refresh.strip()


def _exchange(code: str, verifier: str) -> None:
    try:
        proxy = storage.config().proxy
    except (ValueError, OSError):
        raise TokenError(
            "local_config",
            message="本机配置问题：已保存的联网设置无效，请先在设置中检查并保存网络连接。",
        ) from None
    token = request_token(code, verifier, proxy)
    try:
        storage.save_refresh_token(token)
    except (OSError, ValueError):
        raise TokenError(
            "local_config", message="本机配置问题：" + AUTH_ERRORS["local_config"]
        ) from None


def _expired(session: Session, now: float | None = None) -> bool:
    return (
        time.monotonic() if now is None else now
    ) - session.created > SESSION_SECONDS


def _payload(session: Session) -> dict:
    payload = {
        "ok": session.status in {"pending", "success"},
        "status": session.status,
        "message": session.message,
    }
    if session.status == "pending":
        payload["login_url"] = session.login_url
    if session.category:
        payload["category"] = session.category
    if session.http_status is not None:
        payload["http_status"] = session.http_status
    return payload


def _error(status: str, message: str, category: str = "") -> dict:
    return {
        "ok": False,
        "status": status,
        "category": category or status,
        "message": message,
    }


def start(*, force: bool = False) -> dict:
    global _session
    with _lock:
        now = time.monotonic()
        if _session is not None and _session.status == "exchanging":
            return _error("exchanging", "正在验证本次授权，请稍候再试。")
        if (
            _session is not None
            and _session.status == "pending"
            and not _expired(_session, now)
            and not force
        ):
            return {**_payload(_session), "reused": True}
        verifier, challenge = generate_pkce()
        login_url = build_login_url(challenge)
        _session = Session(
            verifier=verifier,
            login_url=login_url,
            created=now,
            message=(
                "等待本轮授权：请在已打开的 Pixiv 授权页完成登录，"
                "然后把 code 粘贴到「授权来源」左边的输入框并提交。"
            ),
        )
        return {**_payload(_session), "reused": False}


def state() -> dict:
    global _session
    with _lock:
        if _session is None:
            return {"ok": True, "status": "idle", "message": ""}
        if _session.status == "pending" and _expired(_session):
            _session = None
            return _error("expired", EXPIRED_MESSAGE)
        return _payload(_session)


def complete(text: str) -> dict:
    global _session
    with _lock:
        if _session is None or (_session.status == "pending" and _expired(_session)):
            _session = None
            return _error("expired", EXPIRED_MESSAGE)
        if _session.status == "exchanging":
            return _error("exchanging", "正在验证本次授权，请勿重复提交。")
        if _session.status == "success":
            return _error(
                "success",
                "本次授权已完成，无需重复提交。如要更换账号，请重新点击「授权来源」。",
                "duplicate",
            )
        if _session.status != "pending":
            return _error(
                _session.status,
                "本轮授权已经结束，不能重复使用上一次提交结果。请重新点击「授权来源」开始新一轮。",
                _session.category or "finished",
            )
        try:
            code = extract_code(text)
        except InputError:
            return _error(
                "pending",
                "输入为空或格式不正确，尚未提交。请粘贴本轮授权 code 或完整回调地址。",
                "input_error",
            )
        current = _session
        verifier = current.verifier
        current.verifier = current.login_url = ""
        current.status = "exchanging"
        current.message = "正在验证授权…"

    # Never hold the session lock during network or disk I/O.
    try:
        _exchange(code, verifier)
    except TokenError as exc:
        result = Session(
            verifier="",
            login_url="",
            created=time.monotonic(),
            status="failed",
            category=exc.category,
            http_status=exc.http_status,
            message=str(exc),
        )
    else:
        result = Session("", "", time.monotonic(), "success", message=SUCCESS_MESSAGE)
    with _lock:
        if _session is not current:
            return _error("expired", "本轮授权状态已变化，请重新点击「授权来源」。")
        _session = result
        return _payload(result)


def cancel() -> dict:
    global _session
    with _lock:
        if _session is not None and _session.status == "exchanging":
            return _error("exchanging", "正在验证本次授权，请稍候再取消。")
        _session = None
        return {
            "ok": True,
            "status": "cancelled",
            "category": "cancelled",
            "message": "已取消本次授权，本机配置未改变。",
        }


def reset() -> None:
    """Clear the in-memory round (tests and local restarts)."""
    global _session
    with _lock:
        _session = None

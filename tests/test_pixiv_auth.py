import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

from spfinder import app, connections, pixiv_auth, storage

REFRESH = "refresh-token-for-tests-only-1234567890"
ACCESS = "access-token-for-tests-only-1234567890"
CODE = "authorization-code-for-tests"
OLD = "existing-refresh-token-1234567890"


def response(status=200, body=None, raw=None):
    result = requests.Response()
    result.status_code = status
    if raw is not None:
        result._content = raw
        result.headers["Content-Type"] = "text/html"
    else:
        result._content = json.dumps(body).encode("utf-8")
        result.headers["Content-Type"] = "application/json"
    return result


class TestPixivAuth(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        self.data = base / "data"
        self.data.mkdir()
        stack.enter_context(patch.object(storage, "DATA", self.data))
        stack.enter_context(patch.object(storage, "CONFIG", base / "config.json"))
        self.cfg = storage.Config(network="direct")
        stack.enter_context(patch.object(storage, "config", return_value=self.cfg))
        pixiv_auth.reset()
        self.addCleanup(pixiv_auth.reset)

    def write_old_token(self):
        path = self.data / "pixiv_refresh_token"
        path.write_text(OLD, encoding="utf-8")
        if os.name == "posix":
            path.chmod(0o600)
        return path

    def mock_session(self, result=None, side_effect=None):
        patcher = patch("requests.Session")
        factory = patcher.start()
        self.addCleanup(patcher.stop)
        session = factory.return_value.__enter__.return_value
        session.post.return_value = result
        session.post.side_effect = side_effect
        return session

    def test_pkce_and_login_url_match_previous_protocol(self):
        verifier, challenge = pixiv_auth.generate_pkce()
        self.assertGreaterEqual(len(verifier), 40)
        self.assertNotIn("=", challenge)
        from base64 import urlsafe_b64encode
        from hashlib import sha256

        expected = (
            urlsafe_b64encode(sha256(verifier.encode("ascii")).digest())
            .rstrip(b"=")
            .decode("ascii")
        )
        self.assertEqual(challenge, expected)
        first, _ = pixiv_auth.generate_pkce()
        second, _ = pixiv_auth.generate_pkce()
        self.assertNotEqual(first, second)
        url = pixiv_auth.build_login_url(challenge)
        parsed = urlsplit(url)
        self.assertEqual(
            (parsed.scheme, parsed.netloc, parsed.path),
            ("https", "app-api.pixiv.net", "/web/v1/login"),
        )
        query = parse_qs(parsed.query)
        self.assertEqual(query["code_challenge"], [challenge])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["client"], ["pixiv-android"])
        self.assertEqual(
            pixiv_auth.TOKEN_URL, "https://oauth.secure.pixiv.net/auth/token"
        )
        self.assertEqual(
            pixiv_auth.CALLBACK_URI,
            "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback",
        )

    def test_extract_code_accepts_forms_without_echoing_input(self):
        self.assertEqual(pixiv_auth.extract_code(CODE), CODE)
        self.assertEqual(pixiv_auth.extract_code(f"code={CODE}&state=x"), CODE)
        callback = (
            "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback"
            f"?state=state-value&code={CODE}"
        )
        self.assertEqual(pixiv_auth.extract_code(callback), CODE)
        self.assertEqual(
            pixiv_auth.extract_code(f"pixiv://account/login?code={CODE}"), CODE
        )
        secret = "not-a-real-code-with-private-detail"
        for value in ("", "   ", "a b", f"code_challenge={secret}"):
            with self.assertRaises(pixiv_auth.InputError) as caught:
                pixiv_auth.extract_code(value)
            self.assertNotIn(secret, str(caught.exception))

    def test_success_saves_private_token_and_blocks_duplicate_submit(self):
        started = pixiv_auth.start()
        self.assertTrue(started["ok"])
        self.assertEqual(started["status"], "pending")
        self.assertIn("code_challenge=", started["login_url"])
        verifier = pixiv_auth._session.verifier
        session = self.mock_session(
            response(
                200,
                {"access_token": ACCESS, "refresh_token": REFRESH, "expires_in": 3600},
            )
        )
        result = app.pixiv_auth_complete(app.AuthCode(code=f"code={CODE}&state=s"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "success")
        self.assertTrue(result["local"]["ready"])
        serialized = json.dumps(result, ensure_ascii=False)
        for secret in (ACCESS, REFRESH, CODE, verifier, started["login_url"]):
            self.assertNotIn(secret, serialized)
        session.post.assert_called_once()
        kwargs = session.post.call_args.kwargs
        self.assertEqual(session.post.call_args.args[0], pixiv_auth.TOKEN_URL)
        self.assertEqual(kwargs["data"]["code"], CODE)
        self.assertEqual(kwargs["data"]["code_verifier"], verifier)
        self.assertEqual(kwargs["data"]["grant_type"], "authorization_code")
        self.assertEqual(kwargs["data"]["redirect_uri"], pixiv_auth.CALLBACK_URI)
        from pixivpy3 import AppPixivAPI

        self.assertEqual(kwargs["data"]["client_id"], AppPixivAPI.client_id)
        self.assertEqual(kwargs["data"]["client_secret"], AppPixivAPI.client_secret)
        self.assertEqual(kwargs["headers"], pixiv_auth.HEADERS)
        self.assertEqual(kwargs["proxies"], {})
        self.assertFalse(session.trust_env)
        token_path = self.data / "pixiv_refresh_token"
        self.assertEqual(token_path.read_text(encoding="utf-8"), REFRESH)
        if os.name == "posix":
            self.assertEqual(token_path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(connections.pixiv_status()["ready"])

        duplicate = pixiv_auth.complete(CODE)
        self.assertFalse(duplicate["ok"])
        self.assertEqual(duplicate["status"], "success")
        self.assertEqual(duplicate["category"], "duplicate")
        self.assertNotIn(CODE, json.dumps(duplicate, ensure_ascii=False))
        session.post.assert_called_once()
        self.assertEqual(token_path.read_text(encoding="utf-8"), REFRESH)
        self.assertEqual(app.pixiv_auth_state()["status"], "success")

    def test_proxy_is_passed_to_exchange(self):
        self.cfg.network = "proxy"
        self.cfg.proxy_url = "http://proxy.invalid:8888"
        pixiv_auth.start()
        session = self.mock_session(
            response(200, {"access_token": ACCESS, "refresh_token": REFRESH})
        )
        result = pixiv_auth.complete(CODE)
        self.assertTrue(result["ok"])
        self.assertEqual(
            session.post.call_args.kwargs["proxies"],
            {"http": self.cfg.proxy_url, "https": self.cfg.proxy_url},
        )

    def test_platform_and_network_failures_keep_old_token(self):
        old_path = self.write_old_token()
        cases = [
            (
                response(
                    400,
                    {"error": "invalid_grant", "error_description": "private-detail"},
                ),
                "invalid_grant",
                400,
                "HTTP 400",
                "private-detail",
            ),
            (
                response(400, {"errors": {"system": {"message": "invalid_client"}}}),
                "invalid_client",
                400,
                "HTTP 400",
                "private-detail",
            ),
            (
                response(400, {"error": {"code": "private-error"}}),
                "http_error",
                400,
                "平台拒绝",
                "private-error",
            ),
            (
                response(403, raw=b"<html>forbidden-private</html>"),
                "http_error",
                403,
                "HTTP 403",
                "forbidden-private",
            ),
            (
                response(503, raw=b"<html>down-private</html>"),
                "server_error",
                503,
                "HTTP 503",
                "down-private",
            ),
            (
                response(429, {"status": 429}),
                "rate_limited",
                429,
                "HTTP 429",
                "private",
            ),
            (
                response(
                    200,
                    {"error": "invalid_grant", "error_description": "private-detail"},
                ),
                "invalid_grant",
                None,
                "invalid_grant",
                "private-detail",
            ),
            (
                response(200, {"access_token": ACCESS}),
                "missing_refresh_token",
                None,
                "长期授权",
                ACCESS,
            ),
        ]
        for result, category, status_code, needle, secret in cases:
            with self.subTest(category=category, status=status_code):
                pixiv_auth.reset()
                pixiv_auth.start()
                session = self.mock_session(result)
                payload = pixiv_auth.complete(f"code={CODE}&state=private-state")
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["status"], "failed")
                self.assertEqual(payload["category"], category)
                self.assertEqual(payload.get("http_status"), status_code)
                self.assertIn(needle, payload["message"])
                serialized = json.dumps(payload, ensure_ascii=False)
                for hidden in (secret, CODE, "private-state", REFRESH, ACCESS):
                    self.assertNotIn(hidden, serialized)
                self.assertEqual(old_path.read_text(encoding="utf-8"), OLD)
                retry = pixiv_auth.complete(CODE)
                self.assertFalse(retry["ok"])
                session.post.assert_called_once()

    def test_transport_errors_are_network_problems(self):
        old_path = self.write_old_token()
        cases = [
            (requests.exceptions.Timeout("private-host"), "超时"),
            (requests.exceptions.SSLError("private-cert"), "TLS"),
            (
                requests.exceptions.ProxyError("Tunnel connection failed: 407"),
                "HTTP 407",
            ),
        ]
        for error, needle in cases:
            with self.subTest(error=type(error).__name__):
                pixiv_auth.reset()
                pixiv_auth.start()
                self.mock_session(side_effect=error)
                payload = pixiv_auth.complete(CODE)
                self.assertFalse(payload["ok"])
                self.assertEqual(payload["category"], "network_error")
                self.assertIn("网络问题", payload["message"])
                self.assertIn(needle, payload["message"])
                self.assertNotIn("private-host", payload["message"])
                self.assertNotIn("private-cert", payload["message"])
                self.assertEqual(old_path.read_text(encoding="utf-8"), OLD)

    def test_invalid_input_cancel_and_expiry_do_not_submit(self):
        old_path = self.write_old_token()
        started = pixiv_auth.start()
        reused = pixiv_auth.start()
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["login_url"], started["login_url"])
        session = self.mock_session(
            response(200, {"access_token": ACCESS, "refresh_token": REFRESH})
        )
        for bad in ("", "   ", "two words"):
            result = pixiv_auth.complete(bad)
            self.assertFalse(result["ok"])
            self.assertEqual(result["status"], "pending")
            self.assertEqual(result["category"], "input_error")
        session.post.assert_not_called()
        cancelled = pixiv_auth.cancel()
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertTrue(cancelled["ok"])
        after = pixiv_auth.complete("code=still-old")
        self.assertEqual(after["status"], "expired")
        session.post.assert_not_called()
        self.assertEqual(old_path.read_text(encoding="utf-8"), OLD)
        pixiv_auth.start()
        pixiv_auth._session.created -= pixiv_auth.SESSION_SECONDS + 1
        self.assertEqual(pixiv_auth.state()["status"], "expired")
        self.assertEqual(pixiv_auth.complete(CODE)["status"], "expired")
        session.post.assert_not_called()

    def test_invalid_rotation_or_symlink_does_not_replace_existing_token(self):
        old = self.write_old_token()
        for bad in (None, "short", "x " * 40):
            with self.assertRaises(ValueError):
                storage.save_refresh_token(bad)
            self.assertEqual(old.read_text(), OLD)
        if os.name == "posix":
            link = self.data / "other"
            link.symlink_to(old)
            with self.assertRaises(OSError):
                storage.save_refresh_token(REFRESH, link)
            self.assertTrue(link.is_symlink())
            self.assertEqual(old.read_text(), OLD)

    def test_atomic_write_failure_leaves_old_credentials_and_no_temp_files(self):
        old = self.write_old_token()
        with (
            patch.object(Path, "replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            storage.save_refresh_token(REFRESH)
        self.assertEqual(old.read_text(), OLD)
        self.assertEqual(list(self.data.iterdir()), [old])

    def test_local_config_failure_preserves_existing_token(self):
        old_path = self.write_old_token()
        pixiv_auth.start()
        self.mock_session(
            response(200, {"access_token": ACCESS, "refresh_token": REFRESH})
        )
        with patch.object(
            storage, "save_refresh_token", side_effect=OSError("secret-disk")
        ):
            result = pixiv_auth.complete(CODE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["category"], "local_config")
        self.assertIn("本机配置问题", result["message"])
        self.assertNotIn("secret-disk", result["message"])
        self.assertEqual(old_path.read_text(encoding="utf-8"), OLD)

    def test_non_regular_destination_and_invalid_saved_proxy_are_local_problems(self):
        pixiv_auth.start()
        self.mock_session(
            response(200, {"access_token": ACCESS, "refresh_token": REFRESH})
        )
        token_path = self.data / "pixiv_refresh_token"
        token_path.mkdir()
        result = pixiv_auth.complete(CODE)
        self.assertEqual(result["category"], "local_config")
        self.assertTrue(token_path.is_dir())
        pixiv_auth.reset()
        self.cfg.network = "proxy"
        self.cfg.proxy_url = ""
        pixiv_auth.start()
        result = pixiv_auth.complete(CODE)
        self.assertFalse(result["ok"])
        self.assertEqual(result["category"], "local_config")
        self.assertIn("网络", result["message"])

    def test_switching_data_directory_saves_to_current_one(self):
        self.cfg.network = "direct"
        pixiv_auth.start()
        other = self.data.parent / "other-data"
        other.mkdir()
        storage.DATA = other
        self.mock_session(
            response(200, {"access_token": ACCESS, "refresh_token": REFRESH})
        )
        result = pixiv_auth.complete(CODE)
        self.assertTrue(result["ok"])
        self.assertFalse((self.data / "pixiv_refresh_token").exists())
        self.assertEqual(
            (other / "pixiv_refresh_token").read_text(encoding="utf-8"), REFRESH
        )
        self.assertTrue(connections.pixiv_status()["ready"])

    def test_exchange_in_progress_rejects_overlapping_calls(self):
        import threading

        pixiv_auth.start()
        entered = threading.Event()
        release = threading.Event()

        def slow_exchange(code, verifier):
            self.assertEqual(code, CODE)
            entered.set()
            release.wait(5)

        with patch.object(
            pixiv_auth, "_exchange", side_effect=slow_exchange
        ) as exchange:
            thread = threading.Thread(target=pixiv_auth.complete, args=(CODE,))
            thread.start()
            self.assertTrue(entered.wait(5))
            overlapping = pixiv_auth.complete(CODE)
            self.assertEqual(overlapping["status"], "exchanging")
            self.assertEqual(pixiv_auth.cancel()["status"], "exchanging")
            release.set()
            thread.join(5)
            self.assertFalse(thread.is_alive())
            exchange.assert_called_once()

    def test_endpoints_wait_while_recommendation_task_is_running(self):
        self.assertTrue(app.lock.acquire(blocking=False))
        try:
            started = app.pixiv_auth_start()
            self.assertEqual(started["status"], "busy")
            self.assertEqual(pixiv_auth.state()["status"], "idle")
        finally:
            app.lock.release()
        pixiv_auth.start()
        self.assertTrue(app.lock.acquire(blocking=False))
        try:
            result = app.pixiv_auth_complete(app.AuthCode(code=CODE))
            self.assertEqual(result["status"], "busy")
            self.assertEqual(pixiv_auth.state()["status"], "pending")
        finally:
            app.lock.release()
        self.assertEqual(pixiv_auth.cancel()["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()

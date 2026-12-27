import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import numpy as np
import requests

from spfinder import app, pixiv_auth, ranking, sources
from spfinder import storage as s

TEST_PROXY = "http://proxy.invalid:8080"


class IsolatedCore(unittest.TestCase):
    def setUp(self):
        # Set storage explicitly: another suite may already have imported it.
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        for key, path in [
            ("DATA", "data"),
            ("CONFIG", "config.json"),
            ("CACHE", "cache"),
            ("MODELS", "models"),
        ]:
            stack.enter_context(patch.object(s, key, base / path))
        stack.enter_context(patch.object(s, "MODE", "isolated"))
        stack.enter_context(patch.dict(os.environ, SPF_DATA=str(s.DATA)))
        s._read_config.cache_clear()
        self.addCleanup(s._read_config.cache_clear)
        s.init()


class TestCore(IsolatedCore):
    def test_daily(self):
        rng = np.random.default_rng(7)
        with s.db() as c:
            for i in range(132):
                x = rng.normal(size=768)
                vector = (x / np.linalg.norm(x)).astype("<f4").tobytes()
                name = f"{i}.jpg"
                (s.config().preview_dir / name).touch()
                c.execute(
                    "INSERT INTO pictures(src,site,thumb,status,vector) VALUES(?,?,?,?,?)",
                    (str(i), "本地", name, "seed" if i < 2 else "pool", vector),
                )
        cfg = s.Config()
        self.assertEqual(ranking.publish(cfg, "2026-12-14"), 50)
        self.assertEqual(ranking.publish(cfg, "2026-12-14"), 0)
        first = app.items("2026-12-14")
        app.review(app.Action(action="rejected", ids=[first[0]["id"]]))
        self.assertEqual(ranking.publish(cfg, "2026-12-15"), 50)
        self.assertEqual(len(app.items("2026-12-14")), 49)
        self.assertEqual(len(app.items("2026-12-15")), 50)
        self.assertFalse(
            {r["id"] for r in first} & {r["id"] for r in app.items("2026-12-15")}
        )
        self.assertTrue((s.config().preview_dir / first[0]["thumb"]).exists())
        with s.db() as c:
            self.assertEqual(
                c.execute(
                    "SELECT length(vector) FROM pictures WHERE status='rejected'"
                ).fetchone()[0],
                3072,
            )

    def test_devices_and_schedule_defaults(self):
        self.assertFalse(s.Config().daily)
        self.assertEqual(s.Config().device, "cpu")
        self.assertEqual(s.Config(device="cuda").device, "cuda")
        with self.assertRaises(ValueError):
            s.Config(device="switch")
        old = s.Config.from_saved({"device": "switch", "tags": "old", "daily": True})
        self.assertEqual(old.device, "cpu")
        self.assertTrue(old.daily)
        self.assertNotIn("tags", old.model_dump())

    def test_proxy_modes_are_explicit(self):
        import requests

        for cfg, expected in [
            (s.Config(network="direct"), {}),
            (
                s.Config(network="proxy", proxy_url=TEST_PROXY),
                {"http": TEST_PROXY, "https": TEST_PROXY},
            ),
        ]:
            cfg.validate_paths()
            with (
                patch.dict(
                    os.environ, {"HTTPS_PROXY": "http://ignored:8000", "NO_PROXY": "*"}
                ),
                patch.object(
                    requests.adapters.HTTPAdapter,
                    "send",
                    side_effect=requests.exceptions.ProxyError("test only"),
                ) as send,
            ):
                with self.assertRaises(requests.exceptions.ProxyError):
                    sources.request("https://example.invalid", proxy=cfg.proxy)
                send.assert_called_once()
                self.assertEqual(send.call_args.kwargs["proxies"], expected)
        for address in (
            "file:///tmp/sample",
            "http://user:pass@host:8000",
            "http://host:70000",
            "http://host",
            "",
        ):
            with self.assertRaises(ValueError):
                s.Config(network="proxy", proxy_url=address).validate_paths()

    def test_direct_collection_passes_mode_to_listing_and_image(self):

        cfg = s.Config(network="direct", sites=["Danbooru"], budget=1)
        item = {
            "src": "test:offline",
            "md5": None,
            "preview": "preview",
            "fallback": None,
        }
        with (
            patch.object(sources, "listings", return_value=[item]) as listing,
            patch.object(sources, "fetch", side_effect=ValueError("offline")) as fetch,
            patch.object(sources.time, "sleep"),
        ):
            notes, _ = sources.collect(cfg, lambda msg: None)
        self.assertIn("联网方式：直连", notes)
        self.assertIsNone(listing.call_args.kwargs["proxy"])
        self.assertIsNone(fetch.call_args.kwargs["proxy"])

    def test_weight(self):
        def example(i, status, stars):
            return {
                "vector": np.eye(2, dtype="<f4")[i].tobytes(),
                "status": status,
                "stars": stars,
            }

        items = np.eye(2, dtype="<f4")
        score = ranking.predict(
            items, [example(0, "kept", 5)], [example(1, "rejected", 1)]
        )
        self.assertGreater(score[0], score[1])

    def test_input_protected(self):
        with self.assertRaises(ValueError):
            s.Config(favorites=[str(s.DATA)], output=str(s.DATA)).validate_paths()

    def test_proxy_required_even_if_environment_says_bypass(self):
        import requests

        with (
            patch.dict(os.environ, {"NO_PROXY": "*", "no_proxy": "*"}),
            patch.object(
                requests.adapters.HTTPAdapter,
                "send",
                side_effect=requests.exceptions.ProxyError("offline"),
            ) as send,
        ):
            with self.assertRaises(requests.exceptions.ProxyError):
                sources.request("https://example.invalid/post.json", proxy=TEST_PROXY)
            send.assert_called_once()
            self.assertEqual(
                send.call_args.kwargs["proxies"],
                {"http": TEST_PROXY, "https": TEST_PROXY},
            )

    def test_timeout_retries_smaller_page(self):
        import requests

        result = requests.Response()
        result.status_code = 200
        with (
            patch.object(
                requests.Session, "get", side_effect=[requests.Timeout(), result]
            ) as get,
            patch.object(sources.time, "sleep"),
        ):
            sources.request(
                "https://example.invalid/posts.json",
                proxy=TEST_PROXY,
                params={"limit": 50, "page": 1},
            )
            self.assertEqual(
                [c.kwargs["params"]["limit"] for c in get.call_args_list], [50, 5]
            )
            self.assertTrue(
                all(
                    c.kwargs["proxies"]["https"] == TEST_PROXY
                    for c in get.call_args_list
                )
            )

    def test_failed_collection_is_not_success(self):
        import requests

        cfg = s.Config(sites=["Danbooru"], network="proxy", proxy_url=TEST_PROXY)
        with (
            patch.object(
                sources,
                "request",
                side_effect=requests.exceptions.ProxyError("offline"),
            ),
            patch.object(app, "publish", return_value=0),
            patch.object(app, "encode"),
        ):
            self.assertTrue(app.lock.acquire(blocking=False))
            app.run(cfg, True)
            self.assertIn("联网采集失败", s.get("progress"))
            self.assertIn("联网方式：使用代理", s.get("notes"))
            self.assertNotIn(TEST_PROXY, " ".join(s.get("notes")))
            self.assertEqual(s.get("failed_sites"), cfg.sites)
            self.assertIsNone(s.get("last_day"))
            self.assertGreater(s.get("retry"), 0)

    def test_export_failure_keeps_item_pending(self):
        from unittest.mock import patch

        with s.db() as c:
            c.execute(
                "INSERT INTO pictures(src,site,original,thumb,status,day) VALUES(?,?,?,?,?,?)",
                (
                    "export-failure",
                    "本地",
                    "/missing",
                    "missing.jpg",
                    "pending",
                    "2026-12-15",
                ),
            )
            item = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            (s.config().preview_dir / "missing.jpg").write_bytes(b"preview")
        with patch.object(
            app, "export", side_effect=OSError("destination unavailable")
        ):
            result = app.review(app.Action(action="kept", ids=[item]))
            self.assertEqual(result["queued"], [item])
            self.assertTrue(app.export_next())
        with s.db() as c:
            row = c.execute(
                "SELECT status,error,exported FROM pictures WHERE id=?", (item,)
            ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIn("destination unavailable", row["error"])
        self.assertIsNone(row["exported"])
        self.assertEqual(
            (s.config().preview_dir / "missing.jpg").read_bytes(), b"preview"
        )

    def test_pixiv_uses_proxy_refresh_token_and_rotates_it(self):
        from types import SimpleNamespace

        class FakePixivAPI:
            def __init__(self):
                self.requests = SimpleNamespace(trust_env=True)
                self.refresh_token = "rotated-token-value-test-only"

            def auth(self, **kwargs):
                self.auth_args = kwargs

            def illust_recommended(self, **kwargs):
                return {
                    "illusts": [
                        {
                            "id": 123,
                            "x_restrict": 0,
                            "image_urls": {
                                "medium": "https://i.pximg.net/img-original/test.jpg"
                            },
                            "meta_single_page": {},
                            "user": {"name": "artist"},
                            "tags": [{"name": "blue_sky"}],
                        }
                    ],
                    "next_url": None,
                }

        token_file = s.DATA / "pixiv_refresh_token"
        token_file.write_text("initial-token-value-test-only")
        fake = FakePixivAPI()
        with patch("pixivpy3.AppPixivAPI", return_value=fake) as api_ctor:
            got = list(sources.pixiv_listings("", 1, proxy=TEST_PROXY))
        api_ctor.assert_called_once_with(
            proxies={"http": TEST_PROXY, "https": TEST_PROXY},
            timeout=(10, 30),
        )
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["src"], "Pixiv:123")
        self.assertEqual(got[0]["rating"], "0")
        self.assertEqual(token_file.read_text(), "rotated-token-value-test-only")
        if os.name != "nt":
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        self.assertFalse(fake.requests.trust_env)
        self.assertEqual(
            fake.auth_args, {"refresh_token": "initial-token-value-test-only"}
        )

    def test_pixiv_preview_timeout_identifies_image_route_not_auth(self):
        for proxy in (TEST_PROXY, None):
            cfg = s.Config(
                network="proxy" if proxy else "direct",
                proxy_url=proxy or "",
                sites=["Pixiv"],
                budget=1,
            )
            item = {
                "src": "Pixiv:test",
                "md5": None,
                "preview": "https://i.pximg.net/private.jpg",
                "fallback": "https://i.pximg.net/small.jpg",
            }
            with (
                patch.object(sources, "listings", return_value=[item]),
                patch.object(
                    sources, "fetch", side_effect=requests.ReadTimeout("private")
                ) as fetch,
                patch.object(sources.time, "sleep"),
            ):
                notes, failed = sources.collect(cfg, lambda msg: None)
            self.assertEqual(failed, ["Pixiv"])
            self.assertEqual(fetch.call_count, 2)
            self.assertTrue(
                all(c.kwargs["proxy"] == proxy for c in fetch.call_args_list)
            )
            message = next(line for line in notes if "预览失败" in line)
            self.assertIn("pximg.net", message)
            self.assertIn("分流" if proxy else "直连", message)
            self.assertNotIn("private", message)

    def test_pixiv_original_host_allowlist(self):
        from spfinder.sources import fetch

        with self.assertRaises(ValueError):
            fetch("https://evil.example/image.jpg", "Pixiv", proxy=None)


@unittest.skipIf(os.name == "nt", "Legacy Linux-only helper")
class TestLinuxHelper(IsolatedCore):
    def test_pixiv_auth_saves_token_private_and_atomically(self):
        from tools.pixiv_login import write_refresh_token

        with tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp") as d:
            target = Path(d) / "pixiv_refresh_token"
            saved = write_refresh_token("valid-refresh-token-test-only", target)
            self.assertEqual(saved, target)
            self.assertEqual(target.read_text(), "valid-refresh-token-test-only")
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(Path(d).iterdir()), [target])
            with self.assertRaises(ValueError):
                write_refresh_token("not a token", target)
            self.assertEqual(target.read_text(), "valid-refresh-token-test-only")

    def test_pixiv_status_is_metadata_only(self):
        from tools import pixiv_login

        with (
            tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp") as d,
            patch.object(pixiv_login, "DATA", Path(d)),
            patch.object(pixiv_login, "authorize") as login,
            patch("builtins.print") as output,
        ):
            target = Path(d) / "pixiv_refresh_token"
            self.assertEqual(pixiv_login.main(["--status"]), 1)
            target.touch(mode=0o600)
            self.assertEqual(pixiv_login.main(["--status"]), 1)
            target.write_text("placeholder")
            with patch.object(Path, "open", side_effect=AssertionError):
                self.assertEqual(pixiv_login.main(["--status"]), 0)
                target.chmod(0o644)
                self.assertEqual(pixiv_login.main(["--status"]), 2)
                target.rename(Path(d) / "other")
                target.symlink_to("other")
                self.assertEqual(pixiv_login.main(["--status"]), 2)
            login.assert_not_called()
            self.assertNotIn("placeholder", str(output.call_args_list))

    def test_pixiv_edge_preserves_personal_browser(self):
        from tools import pixiv_login

        url = "https://pixiv.invalid/login"
        proxy = ["'manual'", "'proxy.invalid'", "8080", "'proxy.invalid'", "8080"]
        with (
            patch.object(
                pixiv_login,
                "config",
                return_value=s.Config(network="proxy", proxy_url=TEST_PROXY),
            ),
            patch.object(pixiv_login.shutil, "which", return_value="/mock/edge"),
            patch.object(pixiv_login.subprocess, "check_output", side_effect=proxy),
            patch.object(pixiv_login.subprocess, "Popen") as launch,
            patch.object(pixiv_login, "_stop_browser") as stop,
        ):
            launch.return_value.wait.return_value = 0
            with pixiv_login._login_window(url, edge=True):
                self.assertEqual(launch.call_args.args[0], ["/mock/edge", url])
            stop.assert_not_called()
            launch.return_value.terminate.assert_not_called()

    def test_pixiv_edge_rejects_wrong_proxy(self):
        from tools import pixiv_login

        with (
            patch.object(
                pixiv_login,
                "config",
                return_value=s.Config(network="proxy", proxy_url=TEST_PROXY),
            ),
            patch.object(pixiv_login.shutil, "which", return_value="/mock/edge"),
            patch.object(pixiv_login.subprocess, "check_output", return_value="'none'"),
            patch.object(pixiv_login.subprocess, "Popen") as launch,
        ):
            with self.assertRaises(pixiv_login.BrowserError):
                pixiv_login._open_edge("https://pixiv.invalid/login")
            launch.assert_not_called()

    def test_pixiv_diagnostics_keep_only_known_categories(self):
        from tools import pixiv_login

        with (
            tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp") as d,
            patch.object(pixiv_login, "DATA", Path(d)),
            patch("builtins.print") as output,
        ):
            for response, expected in [
                ({"error": "invalid_grant"}, "invalid_grant"),
                (
                    {"errors": {"system": {"message": "invalid_client"}}},
                    "invalid_client",
                ),
                ({"error": {"code": "private-error"}}, "unknown_response"),
                ({"status": 429}, "rate_limited"),
            ]:
                response["error_description"] = "private-detail"
                with patch("requests.Session") as factory:
                    reply = (
                        factory.return_value.__enter__.return_value.post.return_value
                    )
                    reply.status_code = 200
                    reply.json.return_value = response
                    with self.assertRaises(pixiv_auth.TokenError) as caught:
                        pixiv_auth.request_token("test", "test", None)
                category = caught.exception.category
                self.assertEqual(category, expected)
                exc = pixiv_login.exchange_failure(category)
                self.assertNotIn("private", str(exc))
                diagnostic = Path(d) / "pixiv_login_error"
                self.assertEqual(diagnostic.read_text(), expected)
                self.assertEqual(diagnostic.stat().st_mode & 0o777, 0o600)
                self.assertEqual(pixiv_login.main(["--status"]), 1)
                self.assertIn(expected, str(output.call_args_list))
            self.assertNotIn("private", str(output.call_args_list))
            with patch.object(pixiv_login, "authorize", return_value="test-value-" * 3):
                self.assertEqual(pixiv_login.main([]), 0)
            self.assertFalse(diagnostic.exists())

    def test_pixiv_input_retry_only_before_submission(self):
        from tools import pixiv_login

        with (
            patch.dict(os.environ),
            tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp") as d,
            patch.object(pixiv_login, "DATA", Path(d)),
            patch.object(pixiv_login, "_login_window") as window,
            patch.object(
                pixiv_login.getpass, "getpass", side_effect=["", "a b", "dummy"]
            ) as prompt,
            patch(
                "spfinder.pixiv_auth.request_token",
                side_effect=pixiv_auth.TokenError(
                    "unknown_response", message="private-error"
                ),
            ) as exchange,
            patch.object(pixiv_login, "write_refresh_token") as save,
            patch("builtins.print") as output,
        ):
            self.assertEqual(pixiv_login.main([]), 1)
            window.assert_called_once()
            self.assertEqual(prompt.call_count, 3)
            exchange.assert_called_once()
            save.assert_not_called()
            self.assertNotIn("private-error", str(output.call_args_list))
            self.assertNotIn("dummy", str(output.call_args_list))

    def test_pixiv_login_uses_pkce_proxy_and_hidden_code(self):
        from unittest.mock import Mock

        from tools import pixiv_login

        process = Mock()
        process.poll.return_value = None
        process.wait.return_value = 0
        original_proxy = os.environ.get("HTTPS_PROXY")

        def exchange_with_proxy(code, verifier, proxy):
            self.assertEqual(os.environ["HTTPS_PROXY"], TEST_PROXY)
            self.assertEqual(os.environ["NO_PROXY"], "localhost,127.0.0.1,::1")
            return "valid-refresh-token-test-only"

        with (
            patch.dict(
                os.environ, {"HTTPS_PROXY": "http://bad.invalid", "NO_PROXY": "*"}
            ),
            patch.object(
                pixiv_login,
                "config",
                return_value=s.Config(network="proxy", proxy_url=TEST_PROXY),
            ),
            patch.object(
                pixiv_login, "_start_proxy_firefox", return_value=process
            ) as launch,
            patch.object(pixiv_login.getpass, "getpass", return_value="copied-code"),
            patch.object(pixiv_login.time, "sleep"),
            patch(
                "spfinder.pixiv_auth.generate_pkce",
                return_value=("verifier", "challenge"),
            ),
            patch(
                "spfinder.pixiv_auth.build_login_url",
                return_value="https://pixiv.invalid/login",
            ) as url,
            patch(
                "spfinder.pixiv_auth.extract_code", return_value="authorization-code"
            ),
            patch(
                "spfinder.pixiv_auth.request_token", side_effect=exchange_with_proxy
            ) as exchange,
        ):
            token = pixiv_login.authorize()
        self.assertEqual(token, "valid-refresh-token-test-only")
        self.assertEqual(launch.call_args.args[0], "https://pixiv.invalid/login")
        url.assert_called_once_with("challenge")
        exchange.assert_called_once_with("authorization-code", "verifier", TEST_PROXY)
        self.assertEqual(os.environ.get("HTTPS_PROXY"), original_proxy)

    def test_new_install_has_no_proxy_or_inherited_browser_route(self):
        from tools import pixiv_login

        cfg = s.Config()
        self.assertEqual(cfg.network, "direct")
        self.assertEqual(cfg.proxy_url, "")
        self.assertIsNone(cfg.proxy)
        cfg.validate_paths()
        with (
            tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp") as folder,
            patch.object(pixiv_login, "config", return_value=cfg),
            patch.dict(
                os.environ,
                {
                    "http_proxy": TEST_PROXY,
                    "ALL_PROXY": TEST_PROXY,
                    "HTTPS_PROXY": TEST_PROXY,
                },
            ),
        ):
            pixiv_login.configure_network()
            for key in ("http_proxy", "ALL_PROXY", "HTTPS_PROXY"):
                self.assertNotIn(key, os.environ)
            pixiv_login._write_firefox_proxy_profile(Path(folder))
            prefs = (Path(folder) / "user.js").read_text()
            self.assertIn('"network.proxy.type", 0', prefs)
            self.assertNotIn("proxy.invalid", prefs)
            cfg.network = "proxy"
            with self.assertRaises(pixiv_login.BrowserError):
                pixiv_login.configure_network()
            cfg.proxy_url = TEST_PROXY
            pixiv_login.configure_network()
            pixiv_login._write_firefox_proxy_profile(Path(folder))
            prefs = (Path(folder) / "user.js").read_text()
            self.assertIn('"network.proxy.http", "proxy.invalid"', prefs)
            self.assertIn('"network.proxy.ssl_port", 8080', prefs)
            self.assertEqual(os.environ["HTTPS_PROXY"], TEST_PROXY)

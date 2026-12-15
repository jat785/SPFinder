import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from fastapi import HTTPException

from spfinder import app, assets, connections, sources, storage


class TestConnections(unittest.TestCase):
    def test_probes_use_unsaved_settings_without_fetching_bodies(self):
        proxy = "http://proxy.invalid:8888"
        with (
            patch("requests.Session") as factory,
            patch.object(storage, "save_config") as save,
        ):
            session = factory.return_value.__enter__.return_value
            response = session.get.return_value.__enter__.return_value
            response.headers = {"Content-Type": "application/json"}
            response.status_code = 200
            for site in storage.SITES:
                result = app.connection(
                    connections.Probe(target=site, network="proxy", proxy_url=proxy)
                )
                self.assertTrue(result["ok"])
                self.assertFalse(session.trust_env)
                self.assertEqual(
                    session.get.call_args.kwargs["proxies"],
                    {"http": proxy, "https": proxy},
                )
                self.assertTrue(session.get.call_args.kwargs["stream"])
                if site == "Pixiv":
                    self.assertIn("未验证授权", result["message"])
                else:
                    self.assertEqual(
                        session.get.call_args.args[0],
                        sources.listing_url(site) + "?limit=1",
                    )
            response.headers = {"Content-Type": "application/octet-stream"}
            response.status_code = 206
            result = app.connection(connections.Probe(target="model", network="direct"))
            self.assertIn("HTTP 206", result["message"])
            self.assertEqual(session.get.call_args.args[0], assets.URL)
            self.assertEqual(
                session.get.call_args.kwargs["headers"]["Range"], "bytes=0-0"
            )
            self.assertEqual(session.get.call_args.kwargs["proxies"], {})
            response.iter_content.assert_not_called()
            save.assert_not_called()

    def test_http_and_transport_errors(self):
        body = connections.Probe(target="Konachan", network="direct")
        with patch("requests.Session.get") as get:
            response = get.return_value.__enter__.return_value
            response.headers = {"Content-Type": "text/html"}
            for code, reason in [
                (200, "JSON"),
                (401, "身份"),
                (403, "拒绝"),
                (404, "找不到"),
                (407, "代理"),
                (429, "频繁"),
                (503, "暂时"),
            ]:
                response.status_code = code
                result = app.connection(body)
                self.assertFalse(result["ok"])
                self.assertIn(f"HTTP {code}", result["message"])
                self.assertIn(reason, result["message"])
            for error, reason in [
                (requests.Timeout, "超时"),
                (requests.exceptions.SSLError, "TLS"),
                (requests.exceptions.ProxyError, "代理"),
            ]:
                get.side_effect = error("private-detail")
                message = app.connection(body)["message"]
                self.assertIn(reason, message)
                self.assertNotIn("private-detail", message)
                self.assertNotIn("HTTP ", message)

    def test_invalid_probe_refused_before_connection(self):
        with patch("requests.Session.get") as get:
            with self.assertRaises(ValueError):
                connections.Probe(target="https://example.invalid", network="direct")
            body = connections.Probe(
                target="network", network="proxy", proxy_url="invalid"
            )
            self.assertFalse(app.connection(body)["ok"])
            get.assert_not_called()

    def test_pixiv_local_metadata_and_save_guard(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(storage, "DATA", Path(tmp)),
            patch.object(assets, "apply_config") as apply,
        ):
            cfg = storage.Config(sites=["Pixiv"])
            self.assertFalse(app.pixiv_status()["ready"])
            with self.assertRaises(HTTPException):
                app.configure(cfg)
            apply.assert_not_called()
            path = Path(tmp) / "pixiv_refresh_token"
            path.touch(mode=0o600)
            self.assertFalse(app.pixiv_status()["ready"])
            path.write_text("test-only")
            with (
                patch.object(Path, "open", side_effect=AssertionError),
                patch("requests.Session.get", side_effect=AssertionError),
            ):
                result = app.pixiv_status()
                self.assertTrue(result["ready"])
                self.assertNotIn("test-only", str(result))
                app.configure(cfg)
                apply.assert_called_once()
                if os.name == "posix":
                    path.chmod(0o644)
                    self.assertFalse(app.pixiv_status()["ready"])

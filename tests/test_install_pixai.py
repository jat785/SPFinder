"""The public installer must not publish unverified or partial files."""

import hashlib
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from spfinder import install_pixai, personal, pixai


class TestInstall(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.source = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        self.dest = self.source / "installed"
        self.checks = {}
        for name in ("config.json", "tagger_pipeline.py", "model.safetensors"):
            content = ("example " + name).encode()
            (self.source / name).write_bytes(content)
            self.checks[name] = hashlib.sha256(content).hexdigest()
        stack.enter_context(patch.object(personal, "MODEL_DIR", self.dest))
        stack.enter_context(patch.object(pixai, "CHECKS", self.checks))
        self.download = stack.enter_context(patch.object(install_pixai.requests, "get"))

    def test_local_install_is_idempotent_and_never_overwrites(self):
        install_pixai.install(self.source)
        install_pixai.install()
        for name in self.checks:
            self.assertEqual(
                (self.dest / name).read_bytes(), (self.source / name).read_bytes()
            )
        marker = self.dest / "config.json"
        marker.write_text("changed")
        with self.assertRaises(RuntimeError):
            install_pixai.install(self.source)
        self.assertEqual(marker.read_text(), "changed")
        self.download.assert_not_called()

    def test_failed_check_does_not_install_partial_files(self):
        (self.source / "model.safetensors").write_bytes(b"partial")
        with self.assertRaises(RuntimeError):
            install_pixai.install(self.source)
        self.assertFalse(list(self.dest.iterdir()))

    def test_pinned_download_checks_contents(self):
        def request(url, **_kwargs):
            name = url.rsplit("/", 1)[-1]
            self.assertEqual(url, f"{install_pixai.BASE}/{name}")
            response = self.download.return_value.__enter__.return_value
            response.iter_content.return_value = [(self.source / name).read_bytes()]
            return self.download.return_value

        self.download.side_effect = request
        install_pixai.install()
        self.assertEqual(self.download.call_count, 3)
        self.assertEqual({path.name for path in self.dest.iterdir()}, set(self.checks))

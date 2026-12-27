"""Model selection, offline verification and explicit downloads use a private fixture."""

import hashlib
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from pydantic import ValidationError

from spfinder import assets, note_models, small_models, storage, training


class NoteModels(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        stack.enter_context(patch.object(storage, "MODELS", self.base / "models"))
        self.body = training.Download(
            model="thinking", network="proxy", proxy_url="http://proxy.invalid:9999"
        )
        self.data = b"fake weights"
        spec = {
            "model.safetensors": (len(self.data), hashlib.sha256(self.data).hexdigest())
        }
        stack.enter_context(
            patch.dict(small_models.FILES, {"thinking": spec, "instruct": spec})
        )
        stack.enter_context(patch.dict(small_models._download, active=False, error=""))
        self.request = stack.enter_context(
            patch.object(small_models.sources, "request")
        )
        self.stream = self.request.return_value.__enter__.return_value.iter_content
        self.stream.return_value = [self.data]
        self.target = small_models.directory("thinking") / "model.safetensors"

    def wait(self):
        self.assertTrue(small_models._lock.acquire(timeout=4))
        small_models._lock.release()

    def test_explicit_download_only_and_no_implicit_activation(self):
        self.assertEqual(storage.Config().note_model, "off")
        with self.assertRaises(ValidationError):
            training.Download(model="qwen4", network="direct")
        with self.assertRaises(HTTPException):
            training.download(training.Download(model="thinking", network="proxy"))
        self.request.assert_not_called()
        pause, resume = threading.Event(), threading.Event()

        def feed(_):
            yield self.data[:3]
            pause.set()
            resume.wait(5)
            yield self.data[3:]

        self.stream.side_effect = feed
        training.download(self.body)
        try:
            self.assertTrue(pause.wait(4))
            status = small_models.status()
            self.assertTrue(status["active"])
            self.assertEqual(status["received"], 3)
            self.assertFalse(self.target.exists())
            with self.assertRaises(HTTPException):
                training.download(self.body)
        finally:
            resume.set()
            self.wait()
        status = small_models.status()
        self.assertFalse(status["active"])
        self.assertEqual(status["present"], ["thinking"])
        self.assertEqual(status["received"], status["total"])
        self.assertIn(
            f"Qwen3-VL-2B-Thinking/resolve/{small_models.REVISIONS['thinking']}/",
            self.request.call_args.args[0],
        )
        self.assertEqual(self.request.call_args.kwargs["proxy"], self.body.proxy_url)
        self.assertEqual(self.target.read_bytes(), self.data)
        small_models.install("thinking")
        self.request.assert_called_once()
        self.assertEqual(storage.Config().note_model, "off")

    def test_bad_bytes_are_not_activated_or_overwritten(self):
        self.stream.return_value = [b"x" * len(self.data)]
        training.download(self.body)
        self.wait()
        self.assertIn("SHA-256", small_models.status()["error"])
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.target.parent.iterdir()))
        self.target.write_bytes(b"existing")
        with self.assertRaises(assets.ModelError):
            small_models.install("thinking")
        self.assertEqual(self.target.read_bytes(), b"existing")
        self.assertFalse(small_models.installed("thinking"))

    def test_offline_install_and_change_detection(self):
        (self.base / self.target.name).write_bytes(self.data)
        small_models.install("thinking", source=self.base)
        # Reproduce a coarse filesystem clock without depending on scheduling.
        original = self.target.lstat()
        with patch.object(Path, "lstat", return_value=original):
            note_models.validate("thinking")
            self.target.write_bytes(b"z" * len(self.data))
            with self.assertRaises(ValueError):
                note_models.validate("thinking")
        self.request.assert_not_called()

    def test_small_answers_must_match_expected_keys(self):
        parse = note_models.parse
        self.assertEqual(
            parse('```json\n{"image_1":-1}\n```', ["image_1"]), {"image_1": "-1"}
        )
        for bad in ("[]", '{"extra":"bad"}', '{"like":["x"]}', "text"):
            with self.assertRaises((ValueError, TypeError)):
                parse(bad, ["like"])

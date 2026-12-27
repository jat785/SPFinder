"""Isolated tests for the local PixAI edition. No network, GPUs or user profile."""

import io
import tempfile
import threading
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi import HTTPException
from PIL import Image

from spfinder import app, learning, note_models, personal, ranking, storage, training


class Personal(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        for k, v in {
            "V2": True,
            "DATA": base,
            "CONFIG": base / "config.json",
            "CACHE": base / "cache",
            "MODELS": base / "models",
            "MODE": "isolated",
        }.items():
            stack.enter_context(patch.object(storage, k, v))
        stack.enter_context(
            patch.object(
                personal, "tags", return_value=["blue_eyes", "blonde_hair", "hat"]
            )
        )
        stack.enter_context(
            patch.object(
                personal,
                "tag_index",
                return_value={"blue_eyes": 0, "blonde_hair": 1, "hat": 2},
            )
        )
        storage.init()
        self.cfg = storage.config()
        storage.save_config(self.cfg)
        self.img = io.BytesIO()
        Image.new("RGB", (12, 14), "blue").save(self.img, "PNG")
        self.data = self.img.getvalue()
        self.call = stack.enter_context(
            patch.object(
                learning.qwen,
                "call",
                return_value={
                    "like": "蓝眼",
                    "avoid": "金发",
                    "like_tags": "blue_eyes",
                    "avoid_tags": "blonde_hair",
                },
            )
        )

    def ask(self, *args):
        return self.call(None, *args)

    def add(self, status="pending", axis=0, cue=0, stars=0):
        with storage.db() as c:
            key = c.execute(
                "INSERT INTO pictures(site,day,status,stars) VALUES('本地',?,?,?)",
                (None if status == "pool" else "2026-12-24", status, stars),
            ).lastrowid
            thumb = f"{key}.jpg"
            c.execute(
                "UPDATE pictures SET thumb=?,fp=? WHERE id=?", (thumb, str(key), key)
            )
            (self.cfg.preview_dir / thumb).write_bytes(self.data)
            self.encode(c, key, axis, cue)
        return key

    def encode(self, c, key, axis=0, cue=0):
        v = np.zeros(personal.DIM)
        v[axis] = 1.0
        self.assertTrue(personal.save_features(c, key, v, np.eye(3)[cue]))

    def jobs(self):
        with storage.db() as c:
            return learning.queued(c)

    def review(self, action, ids, **kwargs):
        return app.review(app.Action(action=action, ids=ids, **kwargs))

    def test_drafts_delete_and_undo(self):
        key = self.add()
        training.save_draft(key, training.Note(note="喜欢蓝眼"))
        self.review("rate", [key], stars=5)
        self.assertFalse(self.jobs())
        self.assertEqual(app.items()[0]["note"], "喜欢蓝眼")
        self.review("deleted", [key], notes={key: "删除时忽略"})
        self.assertFalse(self.jobs())
        with storage.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM opinion").fetchone())
            self.assertFalse(c.execute("SELECT 1 FROM pix").fetchone())
            self.assertFalse(personal.samples(c))
        self.review("undo", [key])
        self.assertEqual(app.items()[0]["note"], "")
        self.call.assert_not_called()

    def test_batch_and_revision(self):
        a, b = self.add(stars=3), self.add()
        with self.assertRaises(HTTPException):
            self.review("feedback", [a, b], notes={a: "A", b: "B"})
        self.assertFalse(self.jobs())
        self.review("rate", [b], stars=2)
        self.review("feedback", [a, b], notes={a: "A", b: "B"})
        self.assertEqual(len(self.jobs()), 2)
        self.assertEqual({t["note"] for t in training.recent()}, {"A", "B"})
        job = self.jobs()[0]
        self.review("undo", [job["item"]])
        learning.analyze(self.ask, job)
        self.call.assert_not_called()
        other = self.jobs()[0]

        def race(*args):
            self.review("undo", [other["item"]])
            return {
                "like": "蓝眼",
                "avoid": "",
                "like_tags": "blue_eyes",
                "avoid_tags": "",
            }

        self.call.side_effect = race
        learning.analyze(self.ask, other)
        self.assertFalse(training.recent())

    def test_keep_waits_for_export(self):
        key = self.add(stars=4)
        self.review("kept", [key], notes={key: "眼睛好看"})
        self.assertFalse(self.jobs())
        with patch.object(app, "export", side_effect=OSError("test")):
            app.export_next()
        self.assertFalse(self.jobs())
        self.assertEqual(app.items()[0]["note"], "眼睛好看")
        self.review("retry", [key])
        with patch.object(app, "export", return_value="/test.jpg"):
            app.export_next()
        self.assertEqual(len(self.jobs()), 1)
        learning.analyze(self.ask, self.jobs()[0])
        self.assertIn("保留", self.call.call_args.args[2])
        self.assertEqual(training.recent()[0]["state"], "done")
        row = app.items(status="kept")[0]
        app.rerate(
            key,
            app.RatingEdit(
                status="kept", stars=5, previous=4, modified=row["modified"]
            ),
        )
        self.assertEqual(len(self.jobs()), 1)
        self.assertIsNone(training.recent()[0]["answer"])

    def test_rejection_and_signed_adjustment(self):
        key = self.add()
        self.review("rejected", [key], notes={key: "蓝眼很好，但反感金发"})
        learning.analyze(self.ask, self.jobs()[0])
        self.assertIn("不喜欢", self.call.call_args.args[2])
        self.assertIn("蓝眼很好", self.call.call_args.args[2])
        self.add("pool", 1, 1)
        preferred = self.add("pool", 2, 0)
        self.cfg.count = 1
        self.assertEqual(ranking.publish(self.cfg, day="2026-12-25"), 1)
        self.assertEqual(app.items()[0]["id"], preferred)
        self.review("undo", [key])
        with storage.db() as c:
            self.assertFalse(personal.cues(c))

    def test_manual_dedup_edit_remove_and_stats(self):
        a = training.import_one(self.data, "demo.png", 5, "蓝眼")
        self.assertFalse(a["updated"])
        self.assertFalse(self.jobs())
        with storage.db() as c:
            self.encode(c, -a["id"])
        b = training.import_one(self.data, "another.png", 4, "新意见")
        self.assertEqual(a["id"], b["id"])
        self.assertTrue(b["updated"])
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(app.profile()["reviewed"], 0)
        old = training.training()[0]
        self.assertEqual(old["note"], "新意见")
        training.edit(a["id"], training.Edit(previous=old["changed"], stars=1, note=""))
        self.assertFalse(self.jobs())
        with self.assertRaises(HTTPException):
            training.remove(a["id"], training.Revision(previous=old["changed"]))
        personal.refit()
        self.assertEqual(app.state()["personal"]["negative"], 1)
        training.remove(
            a["id"], training.Revision(previous=training.training()[0]["changed"])
        )
        with storage.db() as c:
            self.assertFalse(personal.samples(c))
            self.assertFalse(c.execute("SELECT 1 FROM pix").fetchone())

    def test_manual_override_restores_previous(self):
        original = self.add("kept", stars=5)
        a = training.import_one(self.data, "demo.png", 1, "")
        with storage.db() as c:
            self.encode(c, -a["id"])
            c.execute(
                "UPDATE pictures SET fp=(SELECT fp FROM manual) WHERE id=?", (original,)
            )
            self.assertEqual([r["id"] for r in personal.samples(c)], [-a["id"]])
        training.remove(
            a["id"], training.Revision(previous=training.training()[0]["changed"])
        )
        with storage.db() as c:
            self.assertEqual([r["id"] for r in personal.samples(c)], [original])

    def test_ridge_persistence_and_retraining(self):
        a = self.add("kept", 0, stars=4)
        self.add("rejected", 1)
        w, _ = personal.refit()
        self.assertGreater(w[0], w[1])
        with storage.db() as c:
            before = c.execute("SELECT * FROM personal_fit").fetchone()
            self.assertEqual(len(before["weights"]), 4096)
        storage.init()
        self.assertTrue(np.array_equal(w, personal.refit()[0]))
        self.review("undo", [a])
        self.assertEqual(np.linalg.norm(personal.refit()[0]), 0)

    def test_off_keeps_notes_without_starting_or_retrying(self):
        self.assertEqual(self.cfg.note_model, "off")
        key = self.add()
        self.review("rejected", [key], notes={key: "喜欢眼睛"})
        scores = np.array([0.25])
        with patch.object(note_models, "session") as start:
            for _ in range(4):
                learning.process(threading.Event())
            self.assertIs(
                learning.refine(
                    [],
                    scores,
                    [{"like": "眼睛", "avoid": ""}],
                    self.cfg.preview_dir,
                    threading.Event(),
                ),
                scores,
            )
            start.assert_not_called()
        with storage.db() as c:
            self.assertEqual(
                tuple(c.execute("SELECT note,attempts,state FROM opinion").fetchone()),
                ("喜欢眼睛", 0, "queued"),
            )
        self.cfg.note_model = "thinking"
        with (
            patch.object(note_models.small_models, "installed", return_value=True),
            patch.object(note_models, "session", return_value=nullcontext(self.ask)),
            patch.object(learning.qwen, "session") as q4,
        ):
            app.configure(self.cfg)
            self.assertTrue(learning.wake.is_set())
            learning.process(threading.Event())
            q4.assert_not_called()
        self.assertEqual(training.recent()[0]["state"], "done")
        self.cfg.note_model = "off"
        app.configure(self.cfg)
        self.assertEqual(training.recent()[0]["state"], "done")
        self.call.assert_called_once()

    def test_missing_engine_cannot_replace_current_selection(self):
        for choice in ("instruct", "thinking", "qwen4"):
            self.cfg.note_model = choice
            with (
                patch.object(learning.qwen, "configured", return_value=False),
                self.assertRaises(HTTPException),
            ):
                app.configure(self.cfg)
            self.assertEqual(storage.config().note_model, "off")

    def test_old_model_result_cannot_overwrite_after_switch(self):
        key = self.add()
        self.review("rejected", [key], notes={key: "喜欢蓝眼睛"})
        job = self.jobs()[0]

        def switch(*args):
            learning.switch_model("off")
            return self.ask(*args)

        learning.analyze(switch, job)
        self.assertNotEqual(self.jobs()[0]["version"], job["version"])
        self.assertIsNone(training.recent()[0]["answer"])

    def test_switch_recovers_failed_notes(self):
        key = self.add()
        self.review("rejected", [key], notes={key: "test"})
        with storage.db() as c:
            c.execute("UPDATE opinion SET state='error',attempts=3,error='failed'")
        self.cfg.note_model = "qwen4"
        with patch.object(learning.qwen, "configured", return_value=True):
            app.configure(self.cfg)
        self.assertEqual(len(self.jobs()), 1)
        self.assertIsNone(training.recent()[0]["error"])

    def test_retry_and_fallback(self):
        self.cfg.note_model = "qwen4"
        storage.save_config(self.cfg)
        key = self.add()
        self.review("rejected", [key], notes={key: "test"})
        for _ in range(3):
            learning.process(threading.Event())
            with storage.db() as c:
                c.execute("UPDATE opinion SET retry=0")
        self.assertEqual(training.recent()[0]["state"], "error")
        training.retry()
        self.assertEqual(len(self.jobs()), 1)
        s = np.array([1.23])
        self.assertTrue(
            np.array_equal(
                learning.refine(
                    [],
                    s,
                    [{"like": "蓝眼", "avoid": ""}],
                    self.cfg.preview_dir,
                    threading.Event(),
                ),
                s,
            )
        )
        self.call.assert_not_called()

    def test_edit_committed_note_after_preview_cleanup(self):
        key = self.add(stars=3)
        self.review("feedback", [key], notes={key: "蓝色"})
        stale = self.jobs()[0]
        (self.cfg.preview_dir / f"{key}.jpg").unlink()
        edit = training.Correction(note="蓝眼很好", version=stale["version"])
        training.correct(key, edit)
        with self.assertRaises(HTTPException):
            training.correct(key, edit)
        learning.analyze(self.ask, stale)
        self.call.assert_not_called()
        learning.analyze(self.ask, self.jobs()[0])
        self.assertEqual(self.call.call_args.args[1], [self.data])
        note = training.recent()[0]
        self.assertEqual(note["note"], "蓝眼很好")
        self.assertEqual(note["state"], "done")
        training.correct(key, training.Correction(note="", version=note["version"]))
        self.assertEqual(training.recent(), [])
        self.assertEqual(app.items(status="feedback")[0]["stars"], 3)
        with storage.db() as c:
            self.assertFalse(personal.cues(c))
            self.assertEqual(len(personal.samples(c)), 1)

    def test_changed_preferences_in_middle_of_refinement(self):
        key = self.add(stars=4)
        self.review("feedback", [key], notes={key: "喜欢蓝眼"})
        learning.analyze(self.ask, self.jobs()[0])
        first = self.add("pool", 1, 1)
        self.add("pool", 2, 0)
        self.cfg.count = 1

        def update(rows, scores, *args):
            self.review("undo", [key])
            return np.array([-1000, 1000])

        with patch.object(learning, "refine", side_effect=update) as refine:
            self.assertEqual(
                ranking.publish(self.cfg, day="2026-12-25", stop=threading.Event()), 1
            )
        refine.assert_called_once()
        # No learned preferences remain after undo. Exploration must not publish stale scores.
        entry = app.items(day="2026-12-25")[0]
        with storage.db() as c:
            score = c.execute(
                "SELECT score FROM pictures WHERE id=?", (entry["id"],)
            ).fetchone()[0]
            self.assertEqual(score, 1.0)
        self.assertGreaterEqual(entry["id"], first)
        self.assertEqual(entry["reason"], "探索")

    def test_explicit_details_reach_shortlist(self):
        self.cfg.note_model = "qwen4"
        storage.save_config(self.cfg)

        self.add("pool", 1, 1)
        self.add("pool", 2, 0)
        with storage.db() as c:
            rows = c.execute("SELECT * FROM pictures ORDER BY id").fetchall()
        scores = np.array([1.0, 0.91])
        self.call.return_value = {"image_1": "-1", "image_2": "1"}
        clues = [{"like": "逆光", "avoid": "平光"}]
        with patch.object(learning.qwen, "session", return_value=nullcontext(None)):
            result = learning.refine(
                rows, scores, clues, self.cfg.preview_dir, threading.Event()
            )
        self.assertGreater(result[1], result[0])
        prompt = self.call.call_args.args[2]
        self.assertIn("逆光", prompt)
        self.assertIn("平光", prompt)
        self.assertEqual(self.call.call_args.args[1], [self.data, self.data])
        self.assertEqual(scores.tolist(), [1.0, 0.91])

    def test_batched_tags_preserve_order_and_skip_missing(self):
        blue = self.add("pool", cue=0)
        blonde = self.add("pool", cue=1)
        records = [{"id": i} for i in (blonde, 9999, blue) * 350]
        scores = np.zeros(len(records))
        statements = []
        with storage.db() as c:
            c.set_trace_callback(statements.append)
            personal.apply_tag_scores(c, records, scores, np.array([1.0, -1.0, 0.0]))
        np.testing.assert_allclose(
            scores, np.tile([-0.7 / np.sqrt(2), 0.0, 0.7 / np.sqrt(2)], 350)
        )
        self.assertEqual(sum("FROM pix WHERE" in sql for sql in statements), 3)

    def test_pending_imports_only_load_current_preview(self):
        added = training.import_one(self.data, "single.png", 5, "")
        with storage.db() as c:
            row = learning.pixai.pending(c, "manual")[0]
            self.assertEqual(row["id"], -added["id"])
            self.assertNotIn("image", row.keys())

    def test_idle_retry_checks_do_not_refit_until_woken(self):
        stop = threading.Event()
        wake = threading.Event()
        ticks = iter(["timeout", "change", "stop"])

        def tick(_seconds):
            decision = next(ticks)
            if decision == "stop":
                stop.set()
            if decision == "change":
                wake.set()

        with (
            patch.object(learning, "wake", wake),
            patch.object(wake, "wait", side_effect=tick),
            patch.object(personal, "refit") as fit,
            patch.object(learning, "process") as retry,
        ):
            learning.worker(stop)
        self.assertEqual(fit.call_count, 2)
        self.assertEqual(retry.call_count, 3)

import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi import HTTPException
from PIL import Image

from spfinder import app, ranking, sources, storage


class TestFeedback(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        base = Path(
            stack.enter_context(tempfile.TemporaryDirectory(dir=Path.cwd() / ".tmp"))
        )
        stack.enter_context(patch.object(storage, "DATA", base))
        stack.enter_context(patch.object(storage, "MODE", "isolated"))
        for key, path in [
            ("CONFIG", "config.json"),
            ("CACHE", "cache"),
            ("MODELS", "models"),
        ]:
            stack.enter_context(patch.object(storage, key, base / path))
        storage.init()
        self.original = base / "original.png"
        Image.new("RGB", (10, 20)).save(self.original)
        self.source_bytes = self.original.read_bytes()
        storage.save_config(storage.Config(output=str(base / "exports")))
        self.export = stack.enter_context(patch.object(app, "export"))

    def sample(self, name, axis, stars=0, status="pending"):
        vector = np.eye(5, dtype="<f4")[axis].tobytes()
        thumb = name + ".jpg"
        (storage.config().preview_dir / thumb).write_bytes(self.source_bytes)
        with storage.db() as c:
            return c.execute(
                "INSERT INTO pictures(src,site,thumb,original,status,vector,stars,day) VALUES(?,?,?,?,?,?,?,?)",
                (
                    name,
                    "本地",
                    thumb,
                    str(self.original),
                    status,
                    vector,
                    stars,
                    None if status == "pool" else "2026-12-14",
                ),
            ).lastrowid

    def review(self, action, ids, stars=0):
        result = app.review(app.Action(ids=ids, action=action, stars=stars))
        self.assertEqual(result["errors"], [])
        if action in ("kept", "retry"):
            self.assertEqual(result["queued"], ids)

    def test_state_and_preview_lookups_are_batched(self):
        self.sample("rated", 0, 5, "kept")
        item = self.sample("waiting", 1)
        self.sample("candidate", 2, status="pool")
        with storage.db() as c:
            c.execute(
                "UPDATE pictures SET vector=NULL, error='failed' WHERE id=?", (item,)
            )
        storage.put("notes", ["test"])
        with patch.object(app, "db", wraps=storage.db) as db:
            state = app.state()
            db.assert_called_once()
        self.assertEqual(state["counts"], {"kept": 1, "pending": 1, "pool": 1})
        self.assertEqual((state["encoded"], state["errors"]), (2, 1))
        self.assertEqual(state["days"][0]["total"], 2)
        self.assertEqual(state["notes"], ["test"])
        (storage.config().preview_dir / "waiting.jpg").unlink()
        with patch.object(app, "config", wraps=storage.config) as config:
            items = app.items(status="all")
            config.assert_called_once()
        self.assertEqual(
            {r["src"]: r["available"] for r in items}, {"rated": True, "waiting": False}
        )

    def test_cache_budget_charges_only_new_previews(self):
        preview = storage.config().preview_dir
        charges = []
        for expected in (1, 0):
            added = sources.save_image(
                self.source_bytes,
                None,
                "本地",
                str(self.original),
                preview,
                reserve=charges.append,
            )
            self.assertEqual(added, expected)
        self.assertEqual(charges, [next(preview.glob("*.jpg")).stat().st_size])

    def test_ratings_change_ranking_without_any_kept_or_rejected(self):
        feedback = [self.sample(f"rated{i}", i, i + 1) for i in range(5)]
        self.review("feedback", feedback)
        for i in range(5):
            self.sample(f"new{i}", i, status="pool")
        self.assertEqual(ranking.publish(storage.Config(count=1), "2026-12-15"), 1)
        self.assertEqual(app.items("2026-12-15")[0]["src"], "new4")
        self.review("undo", [feedback[0]])
        self.review("rate", [feedback[0]], 5)
        self.review("feedback", [feedback[0]])
        self.assertEqual(ranking.publish(storage.Config(count=1), "2026-12-16"), 1)
        self.assertEqual(app.items("2026-12-16")[0]["src"], "new0")
        self.export.assert_not_called()

    def test_rerate_changes_profile_and_next_ranking_without_touching_original(self):
        item = self.sample("rerate", 0, 1)
        self.review("feedback", [item])
        before = app.items(status="feedback")[0]
        storage.config().preview_dir.joinpath(before["thumb"]).unlink()
        self.assertIn("负向样本 1 张", app.profile()["evidence"])
        edit = app.RatingEdit(
            status="feedback", previous=1, stars=5, modified=before["modified"]
        )
        self.assertEqual(app.rerate(item, edit), {"stars": 5})
        with self.assertRaises(HTTPException):
            app.rerate(item, edit)
        after = app.items(status="feedback")[0]
        self.assertEqual(after, dict(before, stars=5, available=False))
        self.assertIn("正向样本 1 张", app.profile()["evidence"])
        self.sample("unrelated", 1, status="pool")
        self.sample("related", 0, status="pool")
        ranking.publish(storage.Config(count=1), "2026-12-15")
        self.assertEqual(app.items("2026-12-15")[0]["src"], "related")
        self.export.assert_not_called()

    def test_rerate_only_learning_decisions_and_rejects_stale_edits(self):
        for status in (
            "kept",
            "rejected",
            "feedback",
            "pending",
            "deleted",
            "skipped",
            "exporting",
            "pool",
        ):
            item = self.sample(status, 1, 4, status)
            allowed = status in ("kept", "rejected", "feedback")
            args = {
                "status": status if allowed else "kept",
                "previous": 4,
                "modified": 0,
            }
            edit = app.RatingEdit(**args, stars=2)
            if allowed:
                app.rerate(item, edit)
                with storage.db() as c:
                    row = c.execute(
                        "SELECT status, stars, modified FROM pictures WHERE id=?",
                        (item,),
                    ).fetchone()
                    self.assertEqual(tuple(row), (status, 2, 0))
                    c.execute(
                        "UPDATE pictures SET stars=4, modified=100 WHERE id=?", (item,)
                    )
            with self.assertRaises(HTTPException) as err:
                app.rerate(item, edit)
            self.assertEqual(err.exception.status_code, 409)
            for stars in (0, 6, True):
                with self.assertRaises(ValueError):
                    app.RatingEdit(**args, stars=stars)
        self.export.assert_not_called()

    def test_regular_rate_only_applies_to_pending(self):
        pending = self.sample("pending", 0, 3)
        for status in (
            "kept",
            "feedback",
            "rejected",
            "deleted",
            "skipped",
            "exporting",
        ):
            with self.subTest(status=status):
                before = 0 if status in ("deleted", "skipped") else 4
                item = self.sample(status, 1, before, status)
                with self.assertRaises(HTTPException) as err:
                    self.review("rate", [pending, item], 1)
                self.assertEqual(err.exception.status_code, 409)
                rows = {r["id"]: r for r in app.items(status="all")}
                self.assertEqual(rows[pending]["stars"], 3)
                self.assertEqual(rows[item]["stars"], before)
                self.review("undo", [item])
                self.review("rate", [item], 1)
                self.assertIn(item, [r["id"] for r in app.items() if r["stars"] == 1])

    def test_profile_uses_repeated_directional_tags_only_and_updates_on_undo(self):
        self.assertIn("还看不出", app.profile()["insights"][0])
        rows = [
            ("kept", 0, "sky sky sea rare"),
            ("feedback", 4, "sky ocean"),
            ("feedback", 3, "rare rare"),
            ("feedback", 2, "sky night"),
            ("rejected", 0, "sky night"),
            ("pending", 5, "rare"),
            ("deleted", 5, "rare"),
            ("skipped", 5, "rare"),
            ("exporting", 5, "rare"),
        ]
        for i, (status, stars, tags) in enumerate(rows):
            item = self.sample(str(i), 0, stars, status)
            with storage.db() as c:
                c.execute("UPDATE pictures SET tags=? WHERE id=?", (tags, item))
        profile = app.profile()
        self.assertIn("「海景」", profile["insights"][0])
        self.assertIn("「夜景」", profile["insights"][1])
        for tag in ("rare", "天空"):
            self.assertNotIn(tag, "".join(profile["insights"]))
        self.assertIn("正向样本 2 张 · 负向样本 2 张", profile["evidence"])
        self.review("undo", [app.items(status="kept")[0]["id"]])
        self.assertNotIn("海景", "".join(app.profile()["insights"]))

    def test_prediction_uses_visual_ranker_without_publishing(self):
        for n in range(3):
            self.sample(f"seed{n}", 0, status="seed")
        self.assertIn("缺少", app.profile()["insights"][0])
        for n in range(16):
            item = self.sample(f"pool{n}", 0 if n < 4 else 1, status="pool")
            with storage.db() as c:
                c.execute(
                    "UPDATE pictures SET tags=? WHERE id=?",
                    ("snow" if n < 4 else "tree", item),
                )
        profile = app.profile()
        self.assertIn("视觉模型预测", profile["insights"][0])
        self.assertIn("雪景", profile["insights"][0])
        self.assertEqual(app.items(), [])
        with storage.db() as c:
            c.execute(
                "UPDATE pictures SET vector=(SELECT vector FROM pictures LIMIT 1)"
            )
        self.assertNotIn("预测", "".join(app.profile()["insights"]))

    def test_full_rating_scale_and_neutral(self):
        items = np.eye(5, dtype="<f4")
        rated = [{"vector": v.tobytes(), "stars": i + 1} for i, v in enumerate(items)]
        result = ranking.apply_ratings(items, np.zeros(5), rated)
        self.assertTrue(np.all(np.diff(result) > 0))
        self.assertEqual(result[2], 0)
        self.assertLess(ranking.apply_ratings(items, np.ones(5), rated)[2], 1)

    def test_unrated_batch_and_undo(self):
        ids = [self.sample("rated", 1, 2), self.sample("unrated", 2)]
        with self.assertRaises(HTTPException):
            self.review("feedback", ids)
        self.assertEqual(len(app.items()), 2)
        self.review("rate", [ids[1]], 3)
        self.review("feedback", ids)
        with self.assertRaises(HTTPException):
            self.review("rate", ids, 0)
        self.review("undo", ids)
        self.assertEqual(sorted(r["stars"] for r in app.items()), [2, 3])
        self.review("deleted", ids)
        self.assertFalse(any(r["stars"] for r in app.items(status="deleted")))
        with self.assertRaises(HTTPException):
            self.review("rate", ids, 5)
        with (
            patch.object(app, "create_session") as session,
            patch.object(
                app, "embed", return_value=[np.eye(5, dtype="<f4")[0].tobytes()]
            ),
        ):
            self.review("undo", ids)
            session.assert_called_once_with("cpu")
        self.assertEqual(len(app.items()), 2)
        self.assertTrue(all(r["available"] and not r["stars"] for r in app.items()))
        with storage.db() as c:
            self.assertEqual(
                c.execute("SELECT count(vector) FROM pictures").fetchone()[0], 2
            )
        self.export.assert_not_called()

    def test_deleted_and_legacy_skips_never_train(self):
        self.review("deleted", [self.sample("discarded", 1, 5)])
        self.sample("old", 1, 5, "skipped")
        self.sample("first", 0, status="pool")
        self.sample("other", 1, status="pool")
        with (
            patch.object(
                ranking, "apply_ratings", wraps=ranking.apply_ratings
            ) as ratings,
            patch.object(ranking, "predict", wraps=ranking.predict) as predict,
        ):
            ranking.publish(storage.Config(count=1), "2026-12-15")
        self.assertEqual(ratings.call_args.args[2], [])
        self.assertEqual(predict.call_args.args[1:], ([], []))
        self.assertEqual(len(app.items(status="deleted")), 2)
        self.export.assert_not_called()

    def test_kept_ratings_affect_neighbours_and_classifier(self):
        items = np.eye(4, dtype="<f4")
        positive = [
            {"vector": v.tobytes(), "status": "kept", "stars": stars}
            for v, stars in zip(items, [0, 4, 5])
        ]
        for negative in (
            [],
            [{"vector": items[3].tobytes(), "status": "rejected", "stars": 1}],
        ):
            scores = ranking.predict(items, positive, negative)
            self.assertTrue(scores[2] > scores[1] > scores[0] > scores[3])

    def test_cleanup_after_24_hours_and_original_fallback(self):
        self.export.side_effect = sources.export
        self.review("kept", [self.sample("kept", 2, 4)])
        self.review("rejected", [self.sample("rejected", 3, 2)])
        self.review("deleted", [self.sample("deleted", 0, 5)])
        self.review("feedback", [self.sample("feedback", 1, 1)])
        self.export.assert_not_called()
        self.assertTrue(app.export_next())
        with storage.db() as c:
            now = c.execute("SELECT max(modified) FROM pictures").fetchone()[0]
        with patch.object(app.time, "time", return_value=now + 86390):
            app.cleanup()
            self.assertTrue(all(row["available"] for row in app.items(status="all")))
        with patch.object(app.time, "time", return_value=now + 86400):
            app.cleanup()
            self.assertFalse(any(row["available"] for row in app.items(status="all")))
        with storage.db() as c:
            self.assertEqual(
                dict(c.execute("SELECT status, length(vector) FROM pictures")),
                {"feedback": 20, "deleted": None, "kept": 20, "rejected": 20},
            )
        self.assertEqual(self.original.read_bytes(), self.source_bytes)
        kept = app.items(status="kept")[0]
        output = Path(kept["exported"])
        self.assertEqual(output.read_bytes(), self.source_bytes)
        self.original.unlink()
        self.review("undo", [kept["id"]])
        self.assertTrue(app.items()[0]["available"])
        self.review("kept", [kept["id"]])
        self.assertTrue(app.export_next())
        self.export.assert_called_once()
        self.assertEqual(output.read_bytes(), self.source_bytes)

    def test_failed_undo_leaves_decision_intact(self):
        item = self.sample("missing", 0, 2)
        self.review("feedback", [item])
        self.original.unlink()
        (storage.config().preview_dir / "missing.jpg").unlink()
        with self.assertLogs(app.logger, level="ERROR"):
            result = app.review(app.Action(ids=[item], action="undo"))
        self.assertTrue(result["errors"])
        self.assertFalse(app.items())
        self.assertEqual(app.items(status="feedback")[0]["stars"], 2)
        self.assertFalse(list(storage.config().preview_dir.iterdir()))

    def test_legacy_cleanup_and_retry_do_not_touch_pending_or_pool(self):
        self.sample("pool", 0, status="pool")
        self.sample("past", 1, status="kept")
        self.sample("skip", 2, 5, "skipped")
        self.review("rate", [self.sample("waiting", 3)], 5)
        item = self.sample("retry", 4)
        self.review("rejected", [item])
        with storage.db() as c:
            c.execute("UPDATE pictures SET modified=0 WHERE id=?", (item,))
        app.cleanup()
        self.assertEqual(
            {p.name for p in storage.config().preview_dir.iterdir()},
            {"pool.jpg", "waiting.jpg"},
        )
        self.assertEqual(app.items()[0]["stars"], 5)
        self.assertEqual(app.items(status="deleted")[0]["stars"], 0)
        self.assertEqual(self.original.read_bytes(), self.source_bytes)

    def test_cached_undo_does_not_fetch_original(self):
        item = self.sample("cached", 1, 4)
        self.review("feedback", [item])
        self.original.unlink()
        with patch.object(app, "rebuild_preview") as rebuild:
            self.review("undo", [item])
            rebuild.assert_not_called()
        with patch.object(app.time, "time", return_value=10**10):
            app.cleanup()
        self.assertTrue(app.items()[0]["available"])

    def test_queue_continues_after_failure_and_restart(self):
        first = self.sample("first", 0, 5)
        second = self.sample("second", 1, 4)
        self.review("kept", [first, second])
        self.assertEqual(
            app.review(app.Action(action="kept", ids=[first]))["queued"], []
        )
        storage.init()
        app.cleanup()
        self.assertEqual(len(app.items(status="exporting")), 2)
        self.export.side_effect = [OSError("offline"), "saved2", "saved1"]
        self.assertTrue(app.export_next())
        self.assertTrue(app.export_next())
        self.assertFalse(app.export_next())
        self.assertEqual(app.items()[0]["stars"], 5)
        self.assertEqual(app.items()[0]["error"], "offline")
        self.assertTrue(app.items()[0]["available"])
        self.review("retry", [first])
        self.assertTrue(app.export_next())
        self.assertEqual(len(app.items(status="kept")), 2)

    def test_slow_export_does_not_block_reviews_or_override_undo(self):
        first = self.sample("slow", 0, 5)
        second = self.sample("queued", 1, 4)
        other = self.sample("other", 2)
        started, release = threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            started.set()
            release.wait(5)
            return "already-written"

        self.export.side_effect = slow
        self.review("kept", [first, second])
        thread = threading.Thread(target=app.export_next)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            self.review("rate", [other], 4)
            self.review("undo", [first, second])
            self.review("feedback", [first])
            self.assertTrue(thread.is_alive())
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertFalse(app.export_next())
        self.assertEqual(app.items(status="feedback")[0]["exported"], "already-written")
        self.assertEqual(len(app.items()), 2)

    def test_profile_counts_all_completed_decisions_only(self):
        self.assertEqual(app.profile()["reviewed"], 0)
        for i, status in enumerate(
            [
                "kept",
                "rejected",
                "feedback",
                "deleted",
                "skipped",
                "pending",
                "exporting",
                "pool",
                "seed",
            ]
        ):
            self.sample(status, i % 5, status=status)
        profile = app.profile()
        self.assertEqual((profile["kept"], profile["reviewed"]), (1, 5))
        self.assertEqual(profile["sites"], [{"site": "本地", "n": 5, "kept": 1}])
        self.review("undo", [app.items(status="feedback")[0]["id"]])
        self.assertEqual(app.profile()["reviewed"], 4)

    def test_export_uses_network_snapshot(self):
        item = self.sample("queued-network", 1, 5)
        cfg = storage.config()
        cfg.network = "direct"
        storage.save_config(cfg)
        self.review("kept", [item])
        cfg.network = "proxy"
        storage.save_config(cfg)
        self.export.return_value = "saved"
        self.assertTrue(app.export_next())
        self.assertIsNone(self.export.call_args.kwargs["proxy"])

    def test_preview_path_cannot_remove_external_files(self):
        outside = self.original.with_suffix(".jpg")
        outside.write_bytes(self.source_bytes)
        with self.assertLogs(app.logger, level="WARNING"):
            self.assertFalse(app.discard_preview(str(outside)))
            self.assertFalse(app.discard_preview("../original.jpg"))
        self.assertEqual(outside.read_bytes(), self.source_bytes)

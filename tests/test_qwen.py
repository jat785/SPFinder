"""Test server ownership and timer races without starting a model or opening any ports."""

import os
import threading
import unittest
from contextlib import ExitStack, contextmanager
from unittest.mock import Mock, patch

from spfinder import qwen


class QwenSessions(unittest.TestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.addCleanup(qwen.shutdown)
        patches.enter_context(patch.dict(os.environ, SPF_TEST_QWEN="1"))
        self.running = patches.enter_context(
            patch.object(qwen, "local_running", return_value=False)
        )
        self.stats = patches.enter_context(
            patch.object(qwen, "post", return_value={"has_vision": True})
        )
        key = patches.enter_context(patch.object(qwen, "KEYFILE"))
        key.read_text.return_value = "temporary-test-value"
        self.timers = []

        def timer(seconds, callback):
            result = Mock(seconds=seconds, callback=callback)
            self.timers.append(result)
            return result

        patches.enter_context(patch.object(qwen.threading, "Timer", side_effect=timer))
        self.children = []

        @contextmanager
        def temporary(stop):
            proc = Mock()
            proc.poll.return_value = None
            self.children.append(proc)
            try:
                yield (9000 + len(self.children), "isolated"), proc
            finally:
                proc.terminate()

        patches.enter_context(patch.object(qwen, "temporary", temporary))
        self.stop = threading.Event()

    def test_reuse_and_renew_only_when_work_finishes(self):
        with qwen.session(self.stop) as first:
            active = self.timers[-1]
            self.assertEqual(active.seconds, 40 * 60)
        idle = self.timers[-1]
        self.assertEqual(idle.seconds, 600)
        self.assertIn("待机", qwen.activity)
        active.callback()
        with qwen.session(self.stop) as second:
            self.assertEqual(first, second)
            idle.cancel.assert_called_once()
            idle.callback()  # Simulate an old timeout that was already waiting for the lock.
            self.children[0].terminate.assert_not_called()
        renewed = self.timers[-1]
        self.assertIsNot(idle, renewed)
        self.assertEqual(renewed.seconds, 600)
        idle.callback()
        self.children[0].terminate.assert_not_called()
        self.assertEqual(len(self.children), 1)
        renewed.callback()
        self.children[0].terminate.assert_called_once()
        self.assertEqual(qwen.activity, "按需启动")
        with qwen.session(self.stop) as third:
            self.assertNotEqual(third, first)
            renewed.callback()
            self.children[1].terminate.assert_not_called()

    def test_never_manages_user_server(self):
        self.running.return_value = True
        with qwen.session(self.stop) as access:
            self.assertEqual(access[0], 8003)
        qwen.shutdown()
        self.assertFalse(self.children)
        self.assertFalse(self.timers)
        self.stats.return_value = {"has_vision": False}
        with self.assertRaises(qwen.Unavailable), qwen.session(self.stop):
            self.fail("Expected the manual server to remain untouched")
        self.assertFalse(self.children)

    def test_external_service_takes_priority_over_parked_child(self):
        with qwen.session(self.stop):
            pass
        idle = self.timers[-1]
        self.running.return_value = True
        with qwen.session(self.stop) as access:
            self.assertEqual(access[0], 8003)
            self.children[0].terminate.assert_called_once()
            idle.callback()
            self.assertIn("本机服务", qwen.activity)
        self.assertEqual(len(self.children), 1)
        self.assertIsNone(qwen._owned)

    def test_dead_or_unhealthy_process_is_replaced(self):
        with qwen.session(self.stop):
            pass
        self.children[0].poll.return_value = 1
        with qwen.session(self.stop):
            self.assertEqual(len(self.children), 2)
        self.stats.side_effect = qwen.Unavailable("no response")
        with qwen.session(self.stop):
            self.assertEqual(len(self.children), 3)
            self.children[1].terminate.assert_called_once()

    def test_shutdown_and_watchdog_do_not_rearm_timers(self):
        with qwen.session(self.stop):
            self.timers[-1].callback()
        self.assertIsNone(qwen._owned)
        self.assertEqual(len(self.timers), 1)
        with qwen.session(self.stop):
            qwen.shutdown()
        qwen.shutdown()
        self.assertIsNone(qwen._owned)
        self.assertEqual(len(self.timers), 2)
        self.children[-1].terminate.assert_called_once()
        with qwen.session(self.stop):
            self.stop.set()
        self.assertIsNone(qwen._owned)
        self.children[-1].terminate.assert_called_once()
        with self.assertRaises(qwen.Unavailable), qwen.session(self.stop):
            self.fail("Cannot acquire an engine during shutdown")

    def test_exception_releases_lock_and_schedules_cleanup(self):
        with self.assertRaises(ValueError), qwen.session(self.stop):
            raise ValueError("bad response")
        idle = self.timers[-1]
        self.assertEqual(idle.seconds, 600)
        qwen.shutdown()
        idle.cancel.assert_called_once()
        idle.callback()
        self.children[0].terminate.assert_called_once()

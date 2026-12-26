"""Real mutex rendezvous. No sleep ordering or synthetic Draining exception."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from unittest import TestCase
from unittest.mock import Mock, patch

from barlink_studio import dispatcher as d
from barlink_studio.host_checks import Stopped


class WaitLock:
    def __init__(self):
        self.gate, self.waiting = Lock(), Event()

    def __enter__(self):
        self.waiting.set()
        self.gate.acquire()

    def __exit__(self, *args):
        self.gate.release()


class PollDrain(TestCase):
    def rendezvous(self, healthy):
        valid = Event()
        valid.set()
        lane = d.Lane(valid.is_set)
        lane.lock = WaitLock()
        log = Mock()
        with patch.object(d, "housekeeping") as work, ThreadPoolExecutor(1) as pool:
            with lane.lock.gate:
                result = pool.submit(d.serve, None, lane, None, None, None, lambda: False, log)
                self.assertTrue(lane.lock.waiting.wait(3))
                self.assertFalse(result.done())
                lane.stopping.set()
                if not healthy:
                    valid.clear()
            if healthy:
                self.assertIsNone(result.result(timeout=3))
                log.assert_called_once_with("drained_before_poll")
            else:
                with self.assertRaisesRegex(Stopped, "监护"):
                    result.result(timeout=3)
                log.assert_not_called()
            work.assert_not_called()
        self.assertFalse(lane.lock.gate.locked())
        self.assertIsNone(lane.deadline)

    def test_stop_when_poll_is_waiting(self):
        self.rendezvous(True)

    def test_loss_of_guard_during_wait(self):
        self.rendezvous(False)

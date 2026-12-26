"""One-draft identity, pre-claim isolation and fail-closed boundaries."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from barlink_studio import capacity, closure, submission
from barlink_studio.accounts import Rejected
from barlink_studio.drafts import Drafts, Upload
from barlink_studio.volume import Refused


class VisualGate(TestCase):
    def setUp(self):
        self.db = Mock()
        self.owner, self.draft, self.item = uuid4(), uuid4(), uuid4()
        self.sum = "a" * 64

    def conflict(self, state, **kwargs):
        self.db.execute.return_value.fetchall.return_value = [(self.item, state)]
        return capacity.visual_conflict(self.db, self.owner, self.draft, self.sum, 77, **kwargs)

    def test_same_content_and_self_replace(self):
        self.assertEqual(self.conflict("VALID"), "duplicate_visual")
        self.assertIsNone(self.conflict("VALID", replaces=self.item))
        self.assertEqual(self.conflict("VALID", replaces=uuid4()), "duplicate_visual")

    def test_inflight_is_not_verified(self):
        for state in ("PREPARED", "RECEIVING"):
            self.assertEqual(self.conflict(state, opening=True), "visual_pending")
            self.assertIsNone(self.conflict(state))

    def test_old_draft_rejects_across_pools(self):
        service = Mock()
        service.limits.visuals = 100
        data = [(uuid4(), uuid4(), "VISUAL", "VALID", self.sum, 77, None, None,
                 service.volume.volume_id, i) for i in (1, 2)]
        self.db.execute.return_value.fetchall.return_value = data
        with self.assertRaisesRegex(Refused, "duplicate_visual"):
            submission._inputs(self.db, service, self.owner, self.draft)
        self.assertEqual(self.db.execute.call_count, 1)

    def test_retry_before_duplicate(self):
        volume = Mock(volume_id=uuid4())
        svc = capacity.Capacity(None, None, volume, capacity.Limits(90, 200, 1, 20))
        svc.locked = lambda *_: nullcontext((self.db, self.owner, None))
        args = [None, self.draft, uuid4(), "VISUAL", "mov", 77, self.sum]
        self.db.execute.return_value.fetchone.return_value = (
            self.item, self.draft, *args[3:], None, volume.volume_id)
        self.assertEqual(svc.reserve(*args), self.item)
        with self.assertRaisesRegex(Refused, "conflict"):
            svc.reserve(*args[:-1], "b" * 64)
        self.db.execute.return_value.fetchall.assert_not_called()

    def test_loser_is_closed_before_reporting(self):
        from io import BytesIO
        from hashlib import sha256
        svc = Drafts(None, None, Mock(), None, None)
        svc.locked = lambda *_: nullcontext((self.db, self.owner, None))
        svc.prepare = Mock(return_value={"state": "PREPARED"})
        data = b"prepared"
        obj = Upload(uuid4(), "PREPARED", 8, 8, 8, sha256(data).hexdigest(), "VISUAL", "mp4", None)
        svc._upload = Mock(return_value=obj)
        svc.volume.read.return_value = BytesIO(data)
        result = self.db.execute.return_value
        result.fetchone.return_value = (uuid4(), "id")
        result.fetchall.return_value = [(uuid4(), "VALID")]
        result.rowcount = 1
        with self.assertRaisesRegex(Refused, "duplicate_visual"):
            svc.finish(None, self.draft, self.item)
        sql, params = self.db.execute.call_args.args
        self.assertIn("state='CANCELLED'", sql)
        self.assertEqual(params, (self.item, self.item))


class DuplicateClosure(TestCase):
    safe = closure.Isolation(True, True, True, True, True)

    def setUp(self):
        self.bid = uuid4()
        self.db = Mock()

    def reject(self, safety, reason="duplicate_visual"):
        closure.reject_duplicate(self.db, self.bid, reason, safety)

    def test_missing_or_incomplete_barrier(self):
        for i in range(5):
            with self.assertRaises(Rejected):
                self.reject(closure.Isolation(*(n != i for n in range(5))))
        with self.assertRaises(Rejected):
            self.reject(None)
        self.db.execute.assert_not_called()

    def test_unknown_reason_or_wrong_head(self):
        with self.assertRaises(Rejected):
            self.reject(self.safe, "invalid")
        for head in ((uuid4(), "QUEUED"), (self.bid, "RUNNING"), None):
            self.db.execute.return_value.fetchone.return_value = head
            with self.assertRaises(Rejected):
                self.reject(self.safe)

    def test_unreleased_prevents_revoke(self):
        with patch.object(closure, "head", return_value=(self.bid, "QUEUED")), \
                patch.object(closure, "occupied", return_value=True):
            with self.assertRaisesRegex(Rejected, "resource_held"):
                self.reject(self.safe)
        self.db.execute.assert_not_called()

    def test_missing_final_release(self):
        with patch.object(closure, "head", return_value=(self.bid, "QUEUED")), \
                patch.object(closure, "occupied", side_effect=[False, True]), \
                patch.object(closure, "finalize", return_value="FAILED"):
            self.db.execute.return_value.fetchone.side_effect = [(3,), None]
            self.db.execute.return_value.rowcount = 3
            with self.assertRaisesRegex(Rejected, "resource_held"):
                self.reject(self.safe, "duplicate_capture")

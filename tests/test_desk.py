"""Small offline checks. Real isolation and concurrent queue evidence live outside Git."""
import io
import json
import unittest
from datetime import datetime, timezone
from uuid import uuid4

from barlink_studio.accounts import Rejected
from barlink_studio.auth_api import request_body
from barlink_studio.desk import FIELDS, classify, clean, progress


class DeskTests(unittest.TestCase):
    def test_multiselect_and_scope(self):
        self.assertEqual(classify("音乐|镜头选择", True), sorted(["音乐", "镜头选择"]))
        self.assertEqual(classify("上传与下载", False), ["上传与下载"])
        for value, film in [("", True), ("操作体验", True), ("画质不清", False),
                            ("音乐|音乐", True), ("账号|其他", False), ("字幕", True)]:
            with self.subTest(value=value), self.assertRaises(Rejected):
                classify(value, film)

    def test_unicode_text_boundaries(self):
        self.assertEqual(clean("音"*500), "音"*500)
        self.assertEqual(clean(" <a> "), "<a>")
        for invalid in [" ", "\n\t", "音"*501, "a\0", "\ud800", 41]:
            with self.assertRaises(Rejected):
                clean(invalid)

    def test_feedback_has_no_client_identity_or_player_clock(self):
        for op, extra in [("film", "seconds"), ("film", "author"), ("feedback", "target"),
                          ("feedback", "film"), ("reply", "responder"), ("read", "recipient")]:
            raw = json.dumps({key: "x" for key in FIELDS[op] | {extra}}).encode()
            env = {"wsgi.input": io.BytesIO(raw), "CONTENT_TYPE": "application/json",
                   "CONTENT_LENGTH": str(len(raw))}
            with self.assertRaises(Rejected):
                request_body(env, FIELDS[op])

    def test_projection_counts_from_snapshot(self):
        owner, batch = uuid4(), uuid4()
        now = datetime.now(timezone.utc)

        class Snapshot:
            def execute(self, sql, args):
                self.view, self.scope = sql, args
                return self

            def fetchall(self):
                return [(batch, 501, "QUEUED", 20, "title", uuid4(), now, None,
                         None, now, 3, 1, 1, 0)]

        db = Snapshot()
        row, = progress(db, owner)
        self.assertEqual(db.scope, (owner,))
        self.assertEqual((row["ahead"], row["active"], row["finishing"]), (3, 1, 1))
        self.assertIsNone(row["started"])
        self.assertNotIn("owner", row)
        self.assertIn("closed IS NULL", db.view)
        self.assertIn("attempt_id IS NOT NULL", db.view)

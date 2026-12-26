"""Boundary and transport regressions. No media, listeners or database here."""
from io import BytesIO
import unittest

from barlink_studio.accounts import Rejected
from barlink_studio.desk import FIELDS
from barlink_studio.preview import PreviewAPI, position


class PreviewTest(unittest.TestCase):
    def test_end_is_exclusive(self):
        for frames in (1, 2, 29, 30, 180, 703, 900):
            limit = (frames*1000+29)//30
            self.assertEqual(position(str(limit-1), frames)*30//1000, frames-1)
            with self.assertRaises(Rejected):
                position(str(limit), frames)

    def test_exact_millisecond_strings(self):
        for invalid in (None, True, 0, -1, "-1", "0.1", " 1", "01", "1e2", "０", "+2", "100000000"):
            with self.assertRaises(Rejected):
                position(invalid, 180)
        self.assertEqual(position("0", 180), 0)
        self.assertEqual(position("3200", 180), 3200)

    def test_feedback_scope(self):
        self.assertEqual(FIELDS["moment"], FIELDS["film"] | {"position_ms"})
        self.assertEqual([k for k,v in FIELDS.items() if "position_ms" in v], ["moment"])

    def test_refuse_before_derive(self):
        calls = []
        api = PreviewAPI(None, "https://example.invalid", lambda *args: calls.append(1))
        for extra in [dict(REQUEST_METHOD="GET"), dict(HTTP_RANGE="bytes=0-10"),
                      dict(QUERY_STRING="other"), dict(HTTP_ORIGIN="https://example.invalid:81"), {}]:
            env = {"wsgi.url_scheme":"https", "wsgi.input":BytesIO(), "HTTP_HOST":"example.invalid",
                   "HTTP_ORIGIN":"https://example.invalid", "REQUEST_METHOD":"POST",
                   "PATH_INFO":"/v2/preview/open", **extra}
            replies = []
            self.assertFalse(b"".join(api(env, lambda code,h: replies.append((code,dict(h))))))
            self.assertIn(replies[0][0][:3], ("401","403"))
            self.assertIn("no-store", replies[0][1]["Cache-Control"])
        self.assertEqual(calls, [])

    def test_preview_route_before_session(self):
        api = PreviewAPI(None, "https://example.invalid", None)
        for path in ["/v2/preview/open", "/v2/preview/open/", "/v2/preview/read", "/other/preview/open"]:
            env = {"wsgi.url_scheme":"https", "HTTP_HOST":"example.invalid", "REQUEST_METHOD":"POST",
                   "HTTP_ORIGIN":"https://example.invalid", "PATH_INFO":path}
            with self.assertRaises(Rejected) as refused:
                api.open(env)
            self.assertEqual(str(refused.exception), "unauthorized" if path == "/v2/preview/open" else "forbidden")

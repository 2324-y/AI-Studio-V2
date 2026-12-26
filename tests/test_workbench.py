"""Workbench transport and source allowlist, independent of live PostgreSQL."""

import unittest
from types import SimpleNamespace

from boundaries import permitted_file
from barlink_studio.workbench import Workbench


class WorkbenchTests(unittest.TestCase):
    def call(self, path, method="GET", **options):
        app = Workbench(None, SimpleNamespace(drafts=None), "https://studio.invalid")
        env = {"PATH_INFO": path, "REQUEST_METHOD": method, "HTTP_HOST": "studio.invalid",
               "wsgi.url_scheme": "https", **options}
        result = []
        body = b"".join(app(env, lambda code, headers: result.extend([int(code[:3]), dict(headers)])))
        return *result, body

    def test_public_shell(self):
        for path in ("/", "/studio.css", "/studio.js", "/transfer.js"):
            code, headers, body = self.call(path)
            self.assertEqual(code, 200)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn(b"onclick=", body)
            self.assertNotIn(b"unsafe-inline", body)
            self.assertNotIn(b"localStorage.setItem('csrf'", body)
            self.assertNotIn(b"https://", body)

    def test_closed_paths(self):
        for path in ("/../README.md", "/web/studio.js", "/%2e%2e", "//", "/v2/worker/claim"):
            self.assertEqual(self.call(path)[0], 404)
        self.assertEqual(self.call("/", HTTP_HOST="other.invalid")[0], 404)
        self.assertEqual(self.call("/", **{"wsgi.url_scheme": "http"})[0], 404)
        self.assertEqual(self.call("/", "POST")[0], 404)

    def test_read_routes_fail_closed(self):
        for op in ("mine", "inventory"):
            path = "/v2/studio/" + op
            self.assertEqual(self.call(path, "POST")[0], 403)
            self.assertEqual(self.call(path, "POST", HTTP_ORIGIN="https://studio.invalid")[0], 401)
        self.assertEqual(self.call("/v2/studio/mode")[0], 401)

    def test_static_scope(self):
        for name in ("web/private.js", "web/../studio.js", "web/a.png", "web/studio.js.map",
                     "web/credentials.html", "web/images/demo.jpg", "docs/studio.html"):
            self.assertFalse(permitted_file(name))
        self.assertTrue(permitted_file("web/studio.js"))

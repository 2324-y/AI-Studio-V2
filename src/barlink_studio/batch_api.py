"""Closed user-facing WSGI actions. No operator, worker or file controls."""

from .accounts import Rejected
from .auth_api import AuthAPI, request_body
from .volume import Refused
from .closure import cancel, overview, status


class BatchAPI(AuthAPI):
    fields = {"cancel": {"batch", "request"}, "status": {"batch"}, "overview": set(),
              "review": {"draft"}, "submit": {"draft", "request", "review"}}

    def _request(self, env):
        method = self.check_transport(env)
        token = self.session_token(env)
        parts = env.get("PATH_INFO", "").split(chr(47))
        if (method != "POST" or len(parts) != 4 or parts[:3] != ["", "v2", "batches"]
                or parts[3] not in self.fields):
            raise Rejected("forbidden")
        action = parts[3]
        fields = self.fields[action]
        if action == "submit" and getattr(self.accounts, "accepting", None) is not None:
            fields = fields | {"originals"}
        data = request_body(env, fields)
        try:
            return 200, self.execute(action, token, data), []
        except Refused as exc:
            if str(exc) == "duplicate_visual":
                return 409, {"error": "duplicate_visual"}, []
            raise Rejected("forbidden" if str(exc) == "denied" else "stale") from None

    def execute(self, action, token, data):
        if action == "cancel":
            return cancel(self.accounts.core, token, **data)
        if action == "overview":
            return overview(self.accounts.core, token)
        if action == "status":
            return status(self.accounts.core, token, **data)
        if action == "review":
            return self.accounts.review(token, **data)
        return self.accounts.submit(token, **data)

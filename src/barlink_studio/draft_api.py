"""In-process owner-only WSGI boundary. No client paths or arbitrary operations."""

import json
import re
from uuid import UUID

from .accounts import Rejected
from .auth_api import AuthAPI, unique_fields
from .submission import assign, preview
from .volume import Refused, require


_FIELDS = {
    "plan": {"draft", "plan"}, "preview": {"draft"},
    "create": set(), "view": {"draft"}, "edit": {"draft", "title"},
    "remove": {"draft", "versions"},
    "open": {"draft", "request", "role", "suffix", "size", "checksum", "replaces"},
    "progress": {"draft", "upload"}, "finish": {"draft", "upload"},
    "cancel": {"draft", "upload"},
}


def identifier(value):
    require(type(value) is str and len(value) == 36)
    key = UUID(value)
    require(str(key) == value)
    return key


class DraftAPI(AuthAPI):
    def __init__(self, service, origin):
        super().__init__(service, origin)
        self.service = service

    def _request(self, env):
        method = self.check_transport(env)
        token = self.session_token(env)
        parts = env.get("PATH_INFO", "").split(chr(47))
        if len(parts) != 4 or parts[:3] != ["", "v2", "drafts"]:
            raise Rejected("forbidden")
        op = parts[-1]
        try:
            require(method == ("PUT" if op == "chunk" else "POST"))
            length = env.get("CONTENT_LENGTH", "")
            require(re.fullmatch("[0-9]{1,18}", length))
            length = int(length)
            source = env["wsgi.input"]
            media = env.get("CONTENT_TYPE", "").split(";")[0].strip().lower()
            if op == "chunk":
                require(media == "application/octet-stream")
                offset = env.get("HTTP_X_OFFSET", "")
                require(re.fullmatch("[0-9]{1,18}", offset))
                result = self.service.append(token, identifier(env.get("HTTP_X_DRAFT")),
                    identifier(env.get("HTTP_X_UPLOAD")), int(offset),
                    env.get("HTTP_X_SHA256"), length, source.read)
            else:
                require(op in _FIELDS and media == "application/json" and 0 < length <= 262144)
                raw = source.read(length)
                require(len(raw) == length)
                data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
                require(type(data) is dict and set(data) == _FIELDS[op])
                for key in ("draft", "upload", "request", "replaces"):
                    if key in data and (key != "replaces" or data[key] is not None):
                        data[key] = identifier(data[key])
                if "versions" in data:
                    require(type(data["versions"]) is list and 0 < len(data["versions"]) <= 200)
                    data["versions"] = [identifier(k) for k in data["versions"]]
                result = self.command(op, token, data)
            return 200, result or {"ok": True}, []
        except (ValueError, TypeError, RecursionError):
            raise Rejected("invalid") from None
        except Refused as exc:
            reason = str(exc)
            if reason == "denied":
                raise Rejected("forbidden") from None
            public = {"duplicate_visual", "visual_pending", "length", "hash_mismatch", "offset", "conflict", "incomplete", "format",
                      "audio_only", "duration", "timeline", "decode", "count_limit", "space",
                      "batch_limit", "busy", "expired", "closed", "stale", "invalid", "empty_pool"}
            if reason not in public:
                raise Rejected("unavailable") from None
            return 409, {"error": reason}, []

    def command(self, op, token, data):
        service = self.service
        if op == "plan":
            return {"allowed": assign(service, token, **data)}
        if op == "preview":
            return preview(service, token, **data).public()
        if op == "create":
            return {"draft": service.create(token)}
        if op == "open":
            return {"upload": service.reserve(token, **data)}
        return {"view": service.view, "edit": service.edit, "remove": service.remove,
                "progress": service.progress, "finish": service.finish,
                "cancel": service.cancel}[op](token, **data)

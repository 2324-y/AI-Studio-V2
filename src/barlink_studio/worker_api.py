"""Local JSON contract. Credential binding and dispatch are owned by the Core process."""

import hmac
import json
from uuid import UUID

from .accounts import Rejected
from .admission import ensure, identifier
from .auth_api import unique_fields


class WorkerAPI:
    def __init__(self, executor, identities):
        self.executor = executor
        self.identities = dict(identities)
        ensure(all(type(k) is UUID and role in ("analysis", "music", "render")
                   and type(secret) is str and secret.isascii() and len(secret) >= 32
                   for k, (role, secret) in self.identities.items()))
        ensure(len({p[1] for p in self.identities.values()}) == len(self.identities))

    def handle(self, peer, bearer, body):
        try:
            ensure(peer == "127.0.0.1" and type(body) is bytes and len(body) <= 4096, "forbidden")
            msg = json.loads(body.decode("utf8"), object_pairs_hook=unique_fields)
            ensure(type(msg) is dict and set(msg) == {"role", "instance", "op", "data"})
            who = identifier(msg["instance"])
            ensure(who in self.identities, "forbidden")
            role, secret = self.identities[who]
            ensure(type(bearer) is str and bearer.isascii() and hmac.compare_digest(secret, bearer)
                   and msg["role"] == role, "forbidden")
            return 200, self.executor.request(who, role, msg["op"], msg["data"])
        except Rejected as exc:
            code = str(exc)
            if code in {"invalid", "conflict", "closed", "stale", "busy", "forbidden"}:
                return (403 if code == "forbidden" else 409), {"error": code}
        except (ValueError, TypeError, RecursionError):
            return 400, {"error": "invalid"}
        except Exception:
            return 503, {"error": "unavailable"}
        return 403, {"error": "forbidden"}

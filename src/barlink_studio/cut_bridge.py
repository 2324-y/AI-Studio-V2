"""Core-owned isolated analysis channel. No public endpoint, database secret or file name on wire."""
from threading import Lock
from uuid import uuid4

from .admission import ensure, frame_keys, identifier
from .cut_contract import InvalidCut, fingerprint, observations, pack, sha, unpack, validate
from .cut_review import consume
from .visual_a import bind
from .execution import grant_valid, head


def goal_for(doc, ordinal, voice):
    """The stable number and immutable narration must agree, regardless of list order."""
    goals = doc["targets"]
    by_number = {g["number"]: g for g in goals}
    ensure(set(by_number) == set(range(1, len(goals) + 1)) and ordinal in by_number, "forbidden")
    goal = by_number[ordinal]
    ensure(goal["narration"]["version"] == voice, "forbidden")
    voices = {g["narration"]["version"] for g in goals}
    if len(voices) == 1:
        ensure(all(all(g[k] == goal[k] for k in ("narration", "allowed", "samples", "rate"))
                   for g in goals), "forbidden")
    else:
        ensure(len(voices) == len(goals), "forbidden")
    return goal


def _scope(db, instance, grant, *, render=False):
    task, attempt, lease, batch = (identifier(grant[k]) for k in ("task", "attempt", "lease", "batch"))
    version = grant["version"]
    ensure(type(version) is int and 0 < version < 2**63)
    ensure(head(db) == (batch, "RUNNING"), "stale")
    row = db.execute("""SELECT b.owner_id,b.draft_id,f.payload,f.checksum,t.plan_id,t.voice,
            t.samples,t.rate,t.allowed,t.ordinal,b.quantity FROM studio.batches b
        JOIN studio.snapshots f ON f.draft_id=b.draft_id AND f.owner_id=b.owner_id
        JOIN studio.targets t ON t.batch_id=b.id AND t.state='WAITING' AND t.pending_boot IS NULL
        JOIN studio.stages s ON s.batch_id=b.id AND s.voice=t.voice AND s.role=%s
            AND ((s.role='analysis' AND t.ordinal=(SELECT min(first.ordinal) FROM studio.targets first
                WHERE first.batch_id=t.batch_id AND first.voice=t.voice)) OR s.ordinal=t.ordinal)
        JOIN studio.attempts a ON a.task_id=s.id AND a.version=s.version
        WHERE b.id=%s AND b.quantity BETWEEN 1 AND 20 AND b.cancel_id IS NULL AND a.instance=%s AND a.id=%s AND s.id=%s
        AND a.lease=%s AND s.version=%s FOR UPDATE OF s,a""",
                     ("render" if render else "analysis", batch, instance, attempt, task, lease, version)).fetchone()
    ensure(row and grant_valid(db, attempt), "stale")
    owner, draft, payload, checksum, plan, voice, samples, rate, allowed, ordinal, quantity = row
    ensure(sha(payload) == checksum, "forbidden")
    doc = unpack(payload)
    ensure(doc["contract"] == "studio.input.v1" and doc["owner"] == str(owner)
           and doc["draft"] == str(draft) and len(doc["targets"]) == quantity and 1 <= ordinal <= quantity, "forbidden")
    goal = goal_for(doc, ordinal, str(voice))
    ensure((goal["number"], goal["samples"], goal["rate"]) == (ordinal, samples, rate)
           and goal["narration"]["version"] == str(voice)
           and [a["version"] for a in goal["allowed"]] == list(map(str, allowed)), "forbidden")
    rows = db.execute("""SELECT u.asset_id,u.id,u.role,u.expected,u.samples,u.rate,u.total,u.volume_id
        FROM studio.input_refs r JOIN studio.uploads u ON u.id=r.version AND u.asset_id=r.asset_id
        JOIN studio.objects o ON o.upload_id=u.id AND o.position=-1 AND o.exited AND o.state='VALID'
        AND o.checksum=u.expected AND o.bytes=u.total
        WHERE r.draft_id=%s AND u.draft_id=r.draft_id AND u.owner_id=%s AND u.state='VALID'
              AND u.id=ANY(%s)""", (draft, owner, [voice, *allowed])).fetchall()
    source = {x["version"]: x for x in doc["assets"]}
    ensure(len(source) == len(doc["assets"]) and len(rows) == len(allowed)+1
           and {v for v, x in source.items() if x["role"] == "NARRATION"}
           == {t["narration"]["version"] for t in doc["targets"]}, "forbidden")
    for asset, uid, role, checksum0, n, hz, size, volume in rows:
        ensure(source.get(str(uid)) == dict(asset=str(asset), version=str(uid), role=role,
               sha256=checksum0, samples=n, rate=hz, size=size, volume=str(volume)), "forbidden")

    def read(ref, role):
        x = source[ref["version"]]
        ensure(ref["asset"] == x["asset"] and x["role"] == role, "forbidden")
        return dict(asset=x["asset"], version=x["version"], sha256=x["sha256"])

    narration = read(goal["narration"], "NARRATION")
    ensure((source[str(voice)]["samples"], source[str(voice)]["rate"]) == (samples, rate), "forbidden")
    pool = [read(ref, "VISUAL") for ref in goal["allowed"]]
    context = dict(account=str(owner), batch=str(batch), output=str(plan), plan=str(plan),
                   task=str(task), attempt=str(attempt), execution=version, allowlist=fingerprint(pool))
    scope = dict(schema="cut.input.1", context=context, snapshot=checksum,
                 voice=dict(narration, samples=samples, rate=rate), pool=pool)
    validate(scope)
    ensure(grant_valid(db, attempt), "stale")
    return (scope, doc) if render else scope


def available_menu(scope, raw, used):
    """Mask occupied anchors without changing order, truth, score or existing exclusions."""
    _, facts, options = observations(scope, raw)
    ensure(facts["schema"] == "fixed-observations.1", "forbidden")
    for asset, item, candidate in options.values():
        if candidate["usable"]:
            ensure(candidate["anchor"] < len(item["proxy"]), "stale")
            index = item["proxy"][candidate["anchor"]]
            if (asset["sha256"], index) in used:
                candidate["usable"] = False
    return pack(facts)


def check_contributions(scope, timeline, used):
    """Post-K1 check. Include both sides even when only a borrowed frame collides."""
    identities = {p["version"]: p["sha256"] for p in scope["pool"]}
    for frame in timeline:
        ensure(frame and all(v in identities and (identities[v], i) not in used
                             for v, i in frame), "conflict")


def prior_contributions(doc, ctx, rows):
    """Skip only terminal, fully released renders with no candidate or publication.
    A delivered film keeps its frame ledger even after the file is deleted.
    """
    used = set()
    for state, registration, key, event, ordinal, plan, empty_failure in rows:
        if (state == "WAITING" and empty_failure is True and registration is None
                and key is None and event is None):
            continue
        ensure(state == "VERIFIED" and registration and registration == key and event
               and event["batch"] == ctx["batch"] and event["owner"] == ctx["account"]
               and event["target"] == str(plan) and event["frames"], "stale")
        prior = frame_keys(doc, ordinal, event["frames"])
        ensure(used.isdisjoint(prior), "conflict")
        used.update(prior)
    return used


def occupied_before(db, doc, ctx):
    """Read committed contributions for a target in a previously authenticated snapshot."""
    # No dependency on the continued existence of the old MP4 or its transfer.
    rows = db.execute("""SELECT t.state,t.registration,p.id,e.facts,t.ordinal,t.plan_id,
            (t.pending_boot IS NULL AND t.registered_version IS NULL AND t.original_expiry IS NULL
             AND (EXISTS (
                SELECT 1 FROM studio.stages s JOIN studio.attempts a
                  ON a.task_id=s.id AND a.version=s.version
                WHERE s.batch_id=t.batch_id AND s.role='render' AND s.ordinal=t.ordinal
                  AND s.voice=t.voice AND s.state='FAILED' AND s.retry_at IS NULL
                  AND a.state='FAILED' AND a.released
                  AND NOT EXISTS (SELECT 1 FROM studio.attempts h
                                  WHERE h.task_id=s.id AND NOT h.released))
                 OR EXISTS (SELECT FROM studio.stages s JOIN studio.queue_events q
                    ON q.batch_id=s.batch_id AND q.task_id=s.id AND q.ordinal=s.ordinal
                    AND q.event='cache_rejected' AND q.error_code='cache_capacity'
                    AND q.artifact_id=t.plan_id AND q.execute_version=0 AND q.attempt_id IS NULL
                    WHERE s.batch_id=t.batch_id AND s.ordinal=t.ordinal AND s.voice=t.voice
                      AND s.role='render' AND s.state='FAILED' AND s.version=0
                      AND s.progress=0 AND s.retry_at IS NULL
                      AND NOT EXISTS(SELECT FROM studio.attempts a WHERE a.task_id=s.id)
                      AND NOT EXISTS(SELECT FROM studio.candidates c WHERE c.task=s.id)))
             AND NOT EXISTS (SELECT 1 FROM studio.candidates c WHERE c.batch_id=t.batch_id
                             AND (c.ordinal=t.ordinal OR c.target=t.plan_id))
             AND NOT EXISTS (SELECT 1 FROM studio.publications f WHERE f.target=t.plan_id))
        FROM studio.targets t LEFT JOIN studio.publications p
          ON p.id=t.registration AND p.target=t.plan_id AND p.owner_id=%s
        LEFT JOIN studio.delivery_events e ON e.run=p.run AND e.object_id=p.id
          AND e.event='published'
        WHERE t.batch_id=%s AND t.ordinal < (SELECT ordinal FROM studio.targets
            WHERE batch_id=t.batch_id AND plan_id=%s) ORDER BY t.ordinal""",
        (identifier(ctx["account"]), identifier(ctx["batch"]), identifier(ctx["output"]))).fetchall()
    used = prior_contributions(doc, ctx, rows)
    return used


def _live_target(core, instance, grant, original, raw):
    observations(original, raw)
    with core.transaction() as (db, mode):
        core.gate(db, mode)
        scope, doc = _scope(db, instance, grant, render=True)
        ctx = scope["context"]
        ensure(all(scope[k] == original[k] for k in ("snapshot", "voice", "pool")) and
               all(ctx[k] == original["context"][k] for k in ("account", "batch")), "forbidden")
        used = occupied_before(db, doc, ctx)
    return scope, used


def verify_voice_target(core, instance, grant, original, raw):
    """Check reuse of a *completed* analysis without issuing another attempt for it."""
    ensure(unpack(raw)["schema"] == "display-observations.1", "forbidden")
    live, used = _live_target(core, instance, grant, original, raw)
    ctx = original["context"]
    ensure(all(live["context"][k] == ctx[k] for k in ("output", "plan", "allowlist")), "forbidden")
    with core.transaction() as (db, mode):
        core.gate(db, mode)
        ensure(_scope(db, instance, grant, render=True)[0] == live, "stale")
        ensure(db.execute("""SELECT 1 FROM studio.stages s JOIN studio.attempts a
            ON a.task_id=s.id AND a.version=s.version JOIN studio.stages m
            ON m.batch_id=s.batch_id AND m.voice=s.voice AND m.role='music'
            WHERE s.id=%s AND s.batch_id=%s AND s.role='analysis' AND s.voice=%s
            AND s.state='DONE' AND a.state='DONE' AND a.released AND a.id=%s AND a.version=%s
            AND m.state='DONE' AND m.version=0 AND EXISTS (SELECT 1 FROM studio.queue_events e
                WHERE e.task_id=m.id AND e.batch_id=s.batch_id AND e.event='music_none')""",
            (identifier(ctx["task"]), identifier(ctx["batch"]), identifier(original["voice"]["version"]),
             identifier(ctx["attempt"]), ctx["execution"])).fetchone(), "stale")
    return frozenset(used)


def target_menu(core, instance, grant, original, raw):
    """Trusted Core only. Rebind the same isolated numbered observations on a live render grant."""
    scope, used = _live_target(core, instance, grant, original, raw)
    facts = unpack(raw)
    facts["input"] = fingerprint(scope)
    full = pack(facts)
    return scope, full, available_menu(scope, full, used), frozenset(used)


class IsolatedAnalysis:
    """One private Core channel per authenticated instance and claim.

    The Core supplies trusted scoped replay bytes. Only reference and body come
    back over the bound pipe. Never restore acceptance authority from a file.
    """
    def __init__(self, core, instance, grant):
        self.core, self.instance, self.grant = core, instance, dict(grant)
        self.lock = Lock()
        self.bound = self.packet = self.visual = None
        self.proof = uuid4()

    def scope(self):
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            return _scope(db, self.instance, self.grant)

    def prepare(self, raw, *, visual=None):
        scope = self.scope()
        _, facts, _ = observations(scope, raw)
        bind(scope, raw, facts, visual)
        with self.lock:
            pair = (pack(scope), raw)
            ensure(self.bound is None or (self.bound == pair and visual is self.visual), "conflict")
            self.visual = visual
            self.bound = pair
        return pair

    def receive(self, descriptor, body):
        ensure(self.bound is not None and type(descriptor) is bytes and len(descriptor) <= 2048)
        encoded, facts = self.bound
        scope = unpack(encoded)
        try:
            result, _ = consume(scope, facts, unpack(descriptor), body, visual=self.visual)
        except (ValueError, TypeError, KeyError, IndexError, OverflowError):
            raise InvalidCut("k1_rejected") from None
        # Re-lock after costly parsing. Work on an old grant cannot occupy a successor's slot.
        with self.core.transaction() as (db, mode):
            self.core.gate(db, mode)
            ensure(_scope(db, self.instance, self.grant) == scope, "stale")
            with self.lock:
                packet = (descriptor, body, pack(result))
                ensure(self.packet is None or self.packet == packet, "conflict")
                self.packet = packet
        return str(self.proof)

    def verify(self, db, task, attempt, version, op, value, evidence):
        """Execution callback, inside its locked, deadline-checked transaction."""
        if (evidence != self.proof or not self.packet or
                (str(task), str(attempt), version) != tuple(self.grant[k] for k in (
                    "task", "attempt", "version"))):
            return False
        return ((op, value) in (("progress", 90), ("finish", "ok"))
                and pack(_scope(db, self.instance, self.grant)) == self.bound[0])

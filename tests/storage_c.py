"""Real synthetic inputs on the verified, disposable NTFS binding only."""

import io
import json
from fractions import Fraction
from uuid import UUID, uuid4

from auth_client import request
from barlink_studio.capacity import Capacity
from barlink_studio.drafts import Drafts
from barlink_studio.reclaim import claim, expire
from barlink_studio.submission import preview, freeze
from storage_client import call, descriptor, initiate, login, ok, png, restart, send, sha, snapshot, wav
from storage_fixture import race, outcome


def exercise(config, connect, db, vol, check, close, directory, evidence, record):
    block = 65536
    app, auth, users, calls = initiate(config, connect, db, vol, directory, check, block)
    service, probe = app.service, app.service.probe
    name, value, a, owner = users[0]
    b, admin = users[1][2], users[2][2]

    def query(sql, *args):
        return db.execute(sql, args).fetchone()[0]

    def new(pair):
        return ok(app, pair, "create")["draft"]

    def fixture(data):
        key = uuid4()
        vol.create(key, io.BytesIO(data).read, len(data), sha(data))
        return key

    def put(draft, data, role="VISUAL", suffix="png", previous=None, pair=None):
        return send(app, pair or a, draft, data, role, suffix, previous)["version"]

    def plan(draft, voices, visuals, n=1):
        return dict(draft=draft, plan=dict(count=n, groups=[dict(voices=voices, visuals=visuals)], rules=[]))

    def timing(version):
        return db.execute("SELECT samples,rate FROM studio.uploads WHERE id=%s", (version,)).fetchone()

    def reject_media(label, draft, data, suffix, reason=None):
        item = send(app, a, draft, data, "NARRATION", suffix, finish=False)
        code, result = call(app, a, "finish", item)
        check(label, code == 409 and (not reason or result.get("error") == reason)
              and query("SELECT state FROM studio.uploads WHERE id=%s", item["upload"]) == "INVALID",
              "real-media", rc=code, reason=result.get("error"))

    d0 = new(a)
    exact = wav(480000)
    voice = put(d0, exact, "NARRATION", "wav")
    check("exact60", timing(voice) == (480000, 8000), "real-media", samples=480000, rate=8000)
    reject_media("one_sample_over", d0, wav(480001), "wav", "duration")
    reject_media("corrupt", d0, b"not wave", "wav")
    reject_media("empty_timeline", d0, wav(0), "wav")
    reject_media("false_suffix", d0, png(90), "wav")
    # A real picture track together with audio must never be extracted as narration.
    movie = probe.call("ffmpeg", ["-nostdin", "-f", "lavfi", "-i", "color=s=32x32:r=5:d=0.4",
        "-f", "lavfi", "-i", "anullsrc=r=8000:cl=mono:d=0.4", "-c:v", "mpeg4", "-threads", "1",
        "-c:a", "aac", "-movflags", "frag_keyframe+empty_moov", "-f", "mp4", "pipe:1"])
    with vol.target(fixture(movie)) as path:
        check("picture_track", outcome(lambda: probe.inspect(path, "NARRATION", "mp4", 60))[0]
              == "audio_only", "real-media")
    reject_media("movie_disguised", d0, movie, "wav")
    # A seekable MP3 carries an explicit skip and end padding. Include a tagged PNG cover.
    with vol.target(fixture(exact)) as src, vol.target(fixture(png(18))) as image, vol.target(uuid4()) as dest:
        try:
            probe.call("ffmpeg", ["-nostdin", "-n", "-protocol_whitelist", "file", "-i", str(src),
                "-protocol_whitelist", "file", "-i", str(image), "-map", "0:a", "-map", "1:v",
                "-c:a", "libmp3lame", "-b:a", "32k", "-c:v", "copy", "-disposition:v", "attached_pic",
                "-threads", "1", "-id3v2_version", "3", "-f", "mp3", str(dest)])
        finally:
            if dest.is_file():
                record(dest)
        encoded = dest.read_bytes()
        info = json.loads(probe.call("ffprobe", ["-protocol_whitelist", "file", "-i", str(dest),
            "-show_entries", "stream=codec_type,time_base:stream_disposition=attached_pic",
            "-of", "json"]))["streams"]
        check("embedded_cover", any(t["codec_type"] == "video" and t["disposition"]["attached_pic"]
                                    for t in info), "real-media")
        packets = json.loads(probe.call("ffprobe", ["-protocol_whitelist", "file", "-i", str(dest),
            "-select_streams", "a:0", "-show_packets", "-show_entries",
            "packet=duration:packet_side_data=skip_samples,discard_padding", "-of", "json"],
            2097152))["packets"]
        raw = sum(int(p["duration"]) for p in packets)*Fraction(info[0]["time_base"])*8000
        def count(field):
            return sum(int(x.get(field, 0)) for p in packets for x in p.get("side_data_list", []))
        skip, pad = count("skip_samples"), count("discard_padding")
        check("gapless_evidence", raw - skip - pad == 480000 and pad > 0 and skip > 0,
              "real-media", raw=int(raw), delay=skip, padding=pad, effective=480000)
    compressed = put(d0, encoded, "NARRATION", "mp3")
    check("compressed60", timing(compressed) == (480000, 8000), "real-media")
    sample = wav(187360)
    d = new(a)
    draft = UUID(d)
    item = descriptor(d, sample, "NARRATION", "wav")
    up = ok(app, a, "open", item)["upload"]
    obj = dict(draft=d, upload=up)
    ok(app, a, "chunk", dict(obj, offset=0), sample[:block])
    assert request(auth, "logout", token=a[0], csrf=a[1])[0] == 200
    a = login(auth, name, value)
    state = restart(directory, config, a[0], vol, d, up)
    check("resume_after_relogin", state == ["RECEIVING", block], "fresh-process", offset=state[1])
    for i in range(block, len(sample), block):
        ok(app, a, "chunk", dict(obj, offset=i), sample[i:i+block])
    ok(app, a, "finish", obj)
    check("decimal_duration", timing(up) == (187360, 8000), "real-media", samples=187360, rate=8000)
    old = put(d, png(20))
    ok(app, a, "plan", plan(d, [up], [old]))
    first = preview(service, a[0], draft)

    def submit(expected, session=None):
        with service.transaction() as tx:
            return freeze(tx, service, (session or a)[0], draft, expected)

    pic = put(d, png(21), previous=old)
    check("replace_invalidates", outcome(lambda: submit(first))[0] != "ok", "PG")
    current = plan(d, [up], [pic])
    ok(app, a, "plan", current)
    p = preview(service, a[0], draft)
    ok(app, a, "edit", dict(draft=d, title="changed"))
    check("edit_invalidates", outcome(lambda: submit(p))[0] == "stale", "PG")
    p = preview(service, a[0], draft)
    check("one_one", p == preview(service, a[0], draft) and
          json.loads(p.payload)["targets"][0]["samples"] == 187360, "PG", digest=p.checksum)
    ok(app, a, "plan", plan(d, [up], [pic], 20))
    check("one_twenty", len(ok(app, a, "preview", dict(draft=d))["targets"]) == 20, "WSGI")
    for n in (0, 21):
        check("invalid_target_" + str(n), call(app, a, "plan", plan(d, [up], [pic], n))[0] == 409, "WSGI")
    ok(app, a, "plan", current)
    p = preview(service, a[0], draft)
    for actor, sess in (("other", b), ("admin", admin), ("anonymous", (None, None))):
        for op, payload in (("plan", current), ("preview", dict(draft=d))):
            before = snapshot(db, vol)
            code, _ = call(app, sess, op, payload)
            check(actor+"_"+op, code in (401, 403) and snapshot(db, vol) == before,
                  "real-objects", http=code, dbDelta=0, fileDelta=0)
    check("checksum_not_permission", outcome(lambda: submit(p, b))[0] == "denied", "PG")
    check("no_accept_endpoint", call(app, a, "freeze", dict(draft=d))[0] == 409, "WSGI")
    try:
        with service.transaction() as tx:
            freeze(tx, service, a[0], draft, p)
            assert tx.execute("SELECT count(*) FROM studio.input_refs").fetchone() == (2,)
            raise ArithmeticError()
    except ArithmeticError:
        check("atomic_rollback", query("SELECT count(*) FROM studio.snapshots") == 0
              and query("SELECT count(*) FROM studio.input_refs") == 0
              and preview(service, a[0], draft) == p, "PG")
    for mode in ("STOP", "MAINTENANCE", "DRAINING"):
        db.execute("UPDATE studio.runtime SET mode=%s,revision=revision+1", (mode,))
        before = snapshot(db, vol)
        check("closed_"+mode, call(app, a, "open", descriptor(d, png(7), "VISUAL", "png"))[0] == 503
              and call(app, a, "preview", dict(draft=d))[0] == 503 and snapshot(db, vol) == before,
              "PG")
    db.execute("UPDATE studio.runtime SET mode='NORMAL',revision=revision+1")
    check("mode_revision", outcome(lambda: submit(p))[0] == "stale", "PG")
    fresh = preview(service, a[0], draft)

    def accept(factory):
        svc = Drafts(config, factory, vol, service.limits, probe)
        with svc.transaction() as tx:
            return freeze(tx, svc, a[0], draft, fresh)

    def cleanup(factory):
        with Capacity(config, factory).transaction() as tx:
            expire(tx, owner, draft)

    race(connect, close, db, "accept_vs_expiry", [accept, cleanup],
         "FROM studio.drafts", check, ["ok", "closed"])
    db.execute("UPDATE studio.drafts SET activity=clock_timestamp()-interval '13 hours' WHERE id=%s", (draft,))
    check("protected_13h", outcome(lambda: cleanup(connect))[0] == "closed"
          and query("SELECT count(*) FROM studio.input_refs") == 2 and
          query("SELECT payload FROM studio.snapshots") == fresh.payload, "PG", digest=fresh.checksum)
    obj_id = query("SELECT key FROM studio.objects WHERE upload_id=%s AND position=-1", pic)
    with service.transaction() as tx:
        check("protected_claim", outcome(lambda: claim(tx, vol, owner, draft, obj_id))[0] == "protected",
              "PG")
    # Revoke individual members, then exercise an independent large draft.
    group = new(a)
    second_voice = put(group, wav(1200), "NARRATION", "wav")
    x, y = put(group, png(122)), put(group, png(123))
    options = plan(group, [second_voice], [x, y])
    ok(app, a, "plan", options)
    old_preview = preview(service, a[0], UUID(group))
    options["plan"]["groups"].append(dict(voices=[second_voice], visuals=[x]))
    options["plan"]["rules"] = [dict(voice=second_voice, add=[x], exclude=[x])]
    answer = ok(app, a, "plan", options)
    with service.transaction() as tx:
        check("revoke", answer["allowed"][second_voice] == [y] and
              outcome(lambda: freeze(tx, service, a[0], UUID(group), old_preview))[0] == "stale", "PG")
    options["plan"]["rules"][0]["exclude"].append(y)
    check("empty_pool", call(app, a, "plan", options)[0] == 409, "WSGI")
    another = put(new(b), png(124), pair=b)
    ok(app, a, "remove", dict(draft=group, versions=[x]))
    for label, bad in (("removed", x), ("foreign", another), ("cross_draft", pic)):
        check("invalid_"+label, call(app, a, "plan", plan(group, [second_voice], [y, bad]))[0]
              == 403, "real-objects")
    item = descriptor(group, png(14), "VISUAL", "png")
    pending = ok(app, a, "open", item)["upload"]
    check("unfinished", call(app, a, "plan", plan(group, [second_voice], [pending]))[0] == 409, "WSGI")
    ok(app, a, "cancel", dict(draft=group, upload=pending))
    ok(app, a, "plan", plan(group, [second_voice], [y]))
    before = preview(service, a[0], UUID(group))
    db.execute("UPDATE studio.drafts SET activity=clock_timestamp()-interval '13 hours' WHERE id=%s", (group,))

    def collect(factory):
        with Capacity(config, factory).transaction() as tx:
            expire(tx, owner, UUID(group))

    def stale(factory):
        svc = Drafts(config, factory, vol, service.limits, probe)
        with svc.transaction() as tx:
            return freeze(tx, svc, a[0], UUID(group), before)
    race(connect, close, db, "expiry_vs_accept", [collect, stale], "FROM studio.drafts", check,
         ["ok", "closed"])

    many = new(a)
    visuals = [put(many, png(0))]
    check("no_narration", call(app, a, "plan", plan(many, [], visuals))[0] == 409, "WSGI")
    voices = [put(many, wav(900+i), "NARRATION", "wav") for i in range(2)]
    ok(app, a, "plan", plan(many, voices, visuals, 2))
    check("two_two", len(ok(app, a, "preview", dict(draft=many))["targets"]) == 2, "WSGI")
    check("two_three", call(app, a, "plan", plan(many, voices, visuals, 3))[0] == 409, "WSGI")
    for i in range(2, 20):
        voices.append(put(many, wav(900+i), "NARRATION", "wav"))
    check("voice_21", call(app, a, "open", descriptor(many, wav(), "NARRATION", "wav"))[1]
          == {"error": "count_limit"}, "WSGI")
    for role in ("REFERENCE", "BGM", "SFX"):
        put(many, wav(500), role, "wav")
    for i in range(1, 99):
        visuals.append(put(many, png(i)))
        if i in (24, 49, 74, 98):
            check("actual_" + str(i+1), len(set(visuals)) == i+1, "real-media", uploaded=len(visuals))
    def compete(factory, index):
        desc = descriptor(UUID(many), png(index), "VISUAL", "png")
        return Capacity(config, factory, vol, service.limits).reserve(a[0], **desc)

    winner, loser = race(connect, close, db, "last_visual", [lambda f: compete(f, 99),
        lambda f: compete(f, 100)], "FOR UPDATE OF a", check, ["ok", "count_limit"])
    obj = dict(draft=many, upload=winner)
    ok(app, a, "chunk", dict(obj, offset=0), png(99))
    visuals.append(ok(app, a, "finish", obj)["version"])
    totals = db.execute("""SELECT count(*),count(DISTINCT expected) FILTER(WHERE role='VISUAL'),
                 count(*) FILTER(WHERE role='NARRATION') FROM studio.uploads
                 WHERE draft_id=%s AND state='VALID'""", (many,)).fetchone()
    check("real_counts", totals == (123, 100, 20), "real-media", counts=totals)
    check("visual_101", call(app, a, "open", descriptor(many, png(101), "VISUAL", "png"))[1]
          == {"error": "count_limit"}, "WSGI")
    options = plan(many, voices, visuals[:60], 20)
    options["plan"]["groups"].append(dict(voices=voices[:10], visuals=visuals[40:]))
    options["plan"]["rules"] = [dict(voice=voices[0], add=[], exclude=[visuals[50]]),
                               dict(voice=voices[-1], add=[visuals[-1]], exclude=[])]
    results = ok(app, a, "plan", options)["allowed"]
    check("overlap", len(results[voices[0]]) == 99 and visuals[50] not in results[voices[0]]
          and len(results[voices[-1]]) == 61 and len(results[voices[1]]) == 100, "WSGI")
    exposed = ok(app, a, "preview", dict(draft=many))
    frozen = preview(service, a[0], UUID(many))
    body = json.loads(frozen.payload)
    check("twenty_twenty", len(body["assets"]) == 123 and len(body["targets"]) == 20
          and body["targets"] == exposed["targets"] and "sha256" not in str(exposed)
          and "groups" not in body and sha(frozen.payload) == frozen.checksum
          and all(t["samples"] == timing(t["narration"]["version"])[0] and
                  sorted(i["version"] for i in t["allowed"]) == results[t["narration"]["version"]]
                  for t in body["targets"]), "PG", digest=frozen.checksum, targets=20)
    with service.transaction() as tx:
        freeze(tx, service, a[0], UUID(many), frozen)
    check("immutable", query("SELECT count(*) FROM studio.input_refs WHERE draft_id=%s", many) == 123
          and query("SELECT payload FROM studio.snapshots WHERE draft_id=%s", many) == frozen.payload
          and call(app, a, "edit", dict(draft=many, title="new"))[0] == 409, "PG")
    check("tool_exits", all(type(c) is int for _, c, _ in calls), "native-tool",
          exits=[c for _, c, _ in calls], outputBytes=sum(n for _, _, n in calls))

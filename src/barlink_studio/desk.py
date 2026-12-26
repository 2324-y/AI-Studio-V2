"""Session-scoped workspace queries and text correspondence. No media handles."""
from collections import Counter

from .accounts import administrator, session_owner, record_activity
from .admission import ensure, identifier
from .preview import eligible, position
from .auth_api import AuthAPI, request_body


WORKSPACE = ("操作体验", "上传与下载", "速度与稳定性", "账号", "功能建议", "其他")
PICTURE = ("画面重复", "画质不清", "镜头选择", "节奏", "转场", "字幕内容", "字幕同步", "音乐", "音效", "其他")
FIELDS = {
    "feed": set(), "inbox": set(), "read": {"message"},
    "feedback": {"request", "categories", "body"},
    "film": {"request", "categories", "body", "batch", "target", "film", "generation"},
    "moment": {"request", "categories", "body", "batch", "target", "film", "generation", "position_ms"},
    "reply": {"request", "ticket", "body"},
    "announce": {"request", "title", "body"}, "withdraw": {"notice"},
}


def clean(value, limit=500):
    ensure(type(value) is str and 0 < len(value) <= limit and value.strip() and "\0" not in value)
    ensure(all(not 0xD800 <= ord(char) <= 0xDFFF for char in value))
    return value.strip()


def classify(value, film):
    tags = value.split("|")
    allowed = PICTURE if film else WORKSPACE
    ensure(len(tags) == len(set(tags)) and all(tag in allowed for tag in tags))
    ensure(film or len(tags) == 1)
    return sorted(tags)


def progress(db, uid):
    # One statement, one MVCC snapshot. Return only counts for earlier live orders.
    rows = db.execute("""WITH clock AS (SELECT statement_timestamp() AS checked),
        live AS (SELECT b.number, b.state, EXISTS(
          SELECT FROM studio.stages s JOIN studio.attempts a ON a.task_id=s.id
          WHERE s.batch_id=b.id AND s.state='ACTIVE' AND a.state='ACTIVE' AND NOT a.released
            AND a.version=s.version AND least(a.until_at,a.budget_end)>clock.checked
        ) AS working FROM studio.batches b CROSS JOIN clock WHERE b.closed IS NULL)
        SELECT b.id,b.number,b.state,b.quantity,d.title,b.draft_id,b.accepted,b.closed,
               q.first_at,clock.checked,prior.n,prior.active,prior.finishing,
               (SELECT count(*) FROM studio.targets t JOIN studio.publications p
                ON p.id=t.registration AND p.target=t.plan_id AND p.owner_id=b.owner_id
                WHERE t.batch_id=b.id)
        FROM studio.batches b JOIN studio.drafts d ON d.id=b.draft_id AND d.owner_id=b.owner_id
        CROSS JOIN clock CROSS JOIN LATERAL (
          SELECT min(recorded) first_at FROM studio.queue_events
          WHERE batch_id=b.id AND event='claimed' AND attempt_id IS NOT NULL) q
        CROSS JOIN LATERAL (SELECT count(*) n,
          count(*) FILTER (WHERE working AND state='RUNNING') active,
          count(*) FILTER (WHERE state IN ('CANCELLING','VERIFY')) finishing
          FROM live WHERE number<b.number AND b.closed IS NULL) prior
        WHERE b.owner_id=%s ORDER BY b.number DESC""", (uid,)).fetchall()
    return [dict(batch=k, number=n, state=s, count=q, title=t, draft=d,
                 accepted=a, closed=c, started=f, checked=at, ahead=before if not c else None,
                 active=active, finishing=finishing, published=pub)
            for k,n,s,q,t,d,a,c,f,at,before,active,finishing,pub in rows]


def results(db, uid):
    rows = db.execute("""SELECT b.id,b.number,t.plan_id,t.ordinal,p.id,p.generation,
            p.delivered IS NOT NULL,p.expiry<=statement_timestamp(),p.expiry,p.published,
            t.samples,t.rate,d.title
        FROM studio.publications p JOIN studio.targets t ON p.target=t.plan_id AND t.registration=p.id
        JOIN studio.batches b ON b.id=t.batch_id AND b.owner_id=p.owner_id
        JOIN studio.drafts d ON d.id=b.draft_id AND d.owner_id=b.owner_id
        WHERE p.owner_id=%s ORDER BY b.number DESC,t.ordinal""", (uid,)).fetchall()
    return [dict(batch=b, number=n, target=t, ordinal=o, film=f, generation=str(g),
                 saved=done, expired=late, expiry=x, published=at, seconds=s/r, title=name)
            for b,n,t,o,f,g,done,late,x,at,s,r,name in rows]


def feed(db, uid, admin):
    rows = db.execute("""SELECT f.id,f.categories,f.body,f.created,f.reply,f.replied,
                 b.number,t.ordinal,f.generation,f.position_ms
        FROM studio.feedback f LEFT JOIN studio.publications p ON p.id=f.film AND p.owner_id=f.author
        LEFT JOIN studio.targets t ON t.plan_id=p.target
        LEFT JOIN studio.batches b ON b.id=t.batch_id AND b.owner_id=f.author
        WHERE %s OR f.author=%s ORDER BY f.created DESC,f.id""", (admin, uid)).fetchall()
    tickets = [dict(ticket=k, categories=tags, body=v, created=a, reply=r, replied=at,
                    number=b, ordinal=o, generation=g, position_ms=ms) for k,tags,v,a,r,at,b,o,g,ms in rows]
    news = [dict(id=i, title=t, body=v, created=a) for i,t,v,a in db.execute(
        """SELECT id,title,body,created FROM studio.bulletins WHERE withdrawn IS NULL
           ORDER BY created DESC,id""")]
    if admin:
        return dict(tickets=tickets, news=news, pending=sum(t["reply"] is None for t in tickets),
                    counts=dict(Counter(tag for t in tickets for tag in t["categories"])))
    seen = {r[0] for r in db.execute("SELECT message FROM studio.message_reads WHERE recipient=%s", (uid,))}
    items = [dict(key="notice-"+str(n["id"]), title=n["title"], text=n["body"], at=n["created"])
             for n in news]
    for t in tickets:
        if t["reply"]:
            items.append(dict(key="reply-"+str(t["ticket"]), title="反馈已回复", text=t["reply"],
                              at=t["replied"], ticket=t["ticket"]))
    for bid,num,state,accepted,closed in db.execute(
            "SELECT id,number,state,accepted,closed FROM studio.batches WHERE owner_id=%s", (uid,)):
        for kind,at in (("accepted",accepted),(state,closed)):
            if at:
                items.append(dict(key=kind+"-"+str(bid), batch=bid, number=num, state=kind, at=at))
    for f in results(db, uid):
        items.append(dict(key="film-"+str(f["film"]), batch=f["batch"], number=f["number"],
                          ordinal=f["ordinal"], state="published", at=f["published"]))
    return dict(news=news, tickets=tickets, messages=[
        dict(m, unread=m["key"] not in seen) for m in sorted(items,key=lambda i:i["at"],reverse=True)])


def file_ticket(db, uid, data, service=None, mode=None):
    req = identifier(data["request"])
    film = "film" in data
    categories = classify(data["categories"], film)
    body = clean(data["body"])
    key = generation = None
    if film:
        key = identifier(data["film"])
        row = db.execute("""SELECT p.generation FROM studio.publications p JOIN studio.targets t
            ON t.plan_id=p.target AND t.registration=p.id JOIN studio.batches b
            ON b.id=t.batch_id AND b.owner_id=p.owner_id
            WHERE p.id=%s AND b.id=%s AND p.target=%s AND p.owner_id=%s""",
            (key, identifier(data["batch"]), identifier(data["target"]), uid)).fetchone()
        ensure(row and str(row[0]) == data["generation"], "forbidden")
        generation = row[0]
    ms = position(data["position_ms"], 1800) if "position_ms" in data else None
    prior = db.execute("""SELECT id,categories,body,film,generation,position_ms FROM studio.feedback
        WHERE author=%s AND request=%s""", (uid,req)).fetchone()
    if prior:
        ensure(prior[1:] == (categories,body,key,generation,ms), "conflict")
        return dict(ticket=prior[0])
    if ms is not None:
        ensure(db.execute("SELECT id FROM studio.publications WHERE id=%s AND owner_id=%s FOR UPDATE",
                          (key,uid)).fetchone(), "forbidden")
        _, _, frames = eligible(service, db, mode, uid, data)
        position(data["position_ms"], frames)
    ticket = db.execute("""INSERT INTO studio.feedback(author,request,categories,body,film,generation,position_ms)
        VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""", (uid,req,categories,body,key,generation,ms)).fetchone()[0]
    record_activity(db, uid)
    return dict(ticket=ticket)


def manage(db, uid, action, data):
    if action == "withdraw":
        row = db.execute("""UPDATE studio.bulletins SET withdrawn=coalesce(withdrawn,statement_timestamp())
            WHERE id=%s AND author=%s RETURNING id""",(identifier(data["notice"]),uid)).fetchone()
        ensure(row, "forbidden")
        return dict(notice=row[0])
    key,body = identifier(data["request"]),clean(data["body"])
    if action == "announce":
        title = clean(data["title"],36)
        db.execute("""INSERT INTO studio.bulletins(id,author,title,body) VALUES (%s,%s,%s,%s)
            ON CONFLICT DO NOTHING""", (key,uid,title,body))
        ensure(db.execute("SELECT author,title,body FROM studio.bulletins WHERE id=%s",
                          (key,)).fetchone() == (uid,title,body), "conflict")
        return dict(notice=key)
    ticket = identifier(data["ticket"])
    old = db.execute("SELECT id,reply FROM studio.feedback WHERE reply_request=%s", (key,)).fetchone()
    if old:
        ensure(old == (ticket,body), "conflict")
    else:
        ensure(db.execute("""UPDATE studio.feedback SET reply=%s,reply_request=%s,
            replied=statement_timestamp(),responder=%s WHERE id=%s AND reply IS NULL RETURNING id""",
            (body,key,uid,ticket)).fetchone(), "conflict")
    return dict(ticket=ticket)


class DeskAPI(AuthAPI):
    service = None

    def _request(self, env):
        action = env["PATH_INFO"].split(chr(47))[-1]
        ensure(self.check_transport(env) == "POST" and action in FIELDS, "forbidden")
        token = self.session_token(env)
        data = request_body(env, FIELDS[action])
        admin = action in {"announce", "withdraw", "inbox", "reply"}
        actor = administrator if admin else session_owner
        with self.accounts.core.transaction() as (db, mode):
            uid = actor(db, token)
            if action in {"feed","inbox"}:
                value = dict(feed(db,uid,admin),mode=mode.mode)
            else:
                self.accounts.core.gate(db, mode)
                if admin:
                    value = manage(db,uid,action,data)
                elif action == "read":
                    key = data["message"]
                    ensure(any(m["key"] == key for m in feed(db,uid,False)["messages"]), "forbidden")
                    db.execute("""INSERT INTO studio.message_reads(recipient,message)
                        VALUES (%s,%s) ON CONFLICT DO NOTHING""", (uid,key))
                    value = dict(read=key)
                else:
                    value = file_ticket(db,uid,data,self.service,mode)
            ensure(actor(db, token) == uid, "forbidden")
            return 200, value, []

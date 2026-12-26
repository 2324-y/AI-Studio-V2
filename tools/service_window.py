"""Manual operating hours, independent work limits and one-use closed sessions."""
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
import json
import hashlib
from pathlib import Path
import time

BJ = timezone(timedelta(hours=8))


def check(ok, why):
    if not ok:
        raise ValueError(why)


@dataclass(frozen=True)
class Window:
    opens: float
    closes: float
    expires: float
    reserve: int

    def __post_init__(self):
        check(all(type(x) in (float, int) and 0 < x < 10**10
                  for x in (self.opens, self.closes, self.expires)), "无效时刻")
        check(self.opens < self.closes and type(self.reserve) is int and self.reserve >= 88
              and self.opens < self.expires - self.reserve, "启动或收尾余量不足")

    @property
    def cutoff(self):
        return min(self.closes, self.expires - self.reserve)

    def phase(self, wall):
        if wall >= self.expires:
            return "STOP"
        if wall >= self.cutoff:
            return "DRAIN"
        if wall < self.opens:
            return "PREPARE"
        return "ACCEPT"


def business(day, expires, reserve=120):
    """Preview only. A schedule is never a credential or publication permit."""
    at = lambda hour, minute: datetime(day.year, day.month, day.day, hour, minute, tzinfo=BJ).timestamp()
    return Window(at(13, 30), at(18, 0), min(expires, at(18, 30)), reserve)


class Progress:
    """Only a real work transition advances this independent monotonic deadline."""
    def __init__(self):
        self.active = None
        self.last = 0

    def observe(self, now, event=None, batch=None):
        if self.active is not None:
            check(0 <= now-self.last < 120, "任务超过无进展期限")
        if event == "dispatch":
            check(self.active is None and batch, "重复派发")
            self.active, self.last = batch, now
        elif event == "batch_released":
            check(self.active == batch and batch, "结单身份异常")
            self.active = None
        elif self.active is not None and event in (
                "freeze", "target", "analysis_claim", "sample_clocks", "source_measured",
                "live_k1", "live_k2", "published", "intermediate_retired", "renewed",
                "cached", "frames_verified", "analysis_ack", "music", "render_granted", "written", "reviewed", "complete"):
            check(batch is None or self.active == batch, "跨批次进展")
            self.last = now


def digest(path):
    check(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1, "许可路径无效")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validated(config, clock=time.time):
    """Owner, administrator and Core independently check the bounded session."""
    if config.get("profile")=="registered-acceptance/1":
        from registered_service import scoped_window
        return scoped_window(config,clock)
    check(config.get("profile","closed/1")=="closed/1", "未知运行模式")
    base = Path(config["log"])
    slot = config["slot"]
    check(base.is_absolute() and base.resolve() == base and base.name == config["monitor"]
          and base.parent.name == "RELEASE-03" and slot.startswith("pg") and slot[2:].isdecimal(),
          "本轮实例目录错误")
    check(config["production"] is False and config["K2"] == "pending"
          and not config.get("site") and not config.get("relay") and not config.get("approved")
          and not set(config).intersection(("run_cap", "window_pin", "pool_pin", "deny_output",
                                             "pause_encoder", "video_limits")), "封闭身份错误")
    file = base/(slot+".grant")
    raw = file.read_bytes()
    check(digest(file) == hashlib.sha256(raw).hexdigest() == config["permit"], "运行许可已改变")
    grant = json.loads(raw)
    check(grant["scope"] == "closed/1" and grant["action"] in ("start", "recover")
          and all(grant[k] == config[k] for k in ("slot", "monitor", "instance", "run", "binding", "end"))
          and grant["lock"] == config["lock"] == digest(base/"lock.json")
          and not (base/"withdraw").exists() and not (base/(slot+".charge")).exists()
          and not (base/(slot+".receipt")).exists(), "运行许可已失效")
    ticket = json.loads((base/"lock.json").read_bytes())
    from manual_limits import policy, storage
    limits = policy(base, Path(__file__).resolve().parents[2])
    registered = storage(base)
    work = Path(config["work"])
    check(registered["binding"] == config["binding"] and registered["instance"] == config["instance"]
          and work.name == "work" and work.parent.name == registered["id"]
          and work.parent.parent.name == base.parent.name and work.resolve() == work,
          "工作卷未绑定")
    paid = json.loads((base/(slot+".deadline")).read_bytes())
    cap = grant["seconds"]
    expected = limits.available(grant["start"], paid["spent"], cap, True)
    check(paid["action"] == grant["action"] and paid["measured"] == grant["start"]
          and paid["release"] == grant["release"] == digest(Path(__file__).resolve().parents[2]/"release.json")
          and grant["start"] >= (ticket["issued"]-621355968000000000)/10**7
          and paid["until"] == limits.until and paid["slot"] == slot and paid["cap"] == cap
          and paid["grant"] == config["permit"] and grant["cutoff"] == expected.cutoff
          and grant["end"] == expected.expires, "许可与实际窗口不一致")
    check(ticket["run"] == base.name and type(cap) is int and 240 <= cap <= limits.host
          and grant["start"] <= clock() < grant["end"] <= grant["start"]+cap-45
          and grant["end"] <= (ticket["expires"]-621355968000000000)/10**7
          and grant["binding"] and config["cache_mib"] == 1344
          and config["render_lease"] == 50, "授权范围、期限或资源配置错误")
    check(grant["action"] == ("recover" if config.get("previous") else "start")
          if "previous" in config else True, "恢复资格不符")
    return Window(grant["start"], grant["cutoff"], grant["end"], 120)


def day_requested(base, slot, control):
    """A supervisor stop signal alone is not a user-requested end of day."""
    signal = base/(slot + ".request")
    if not signal.exists():
        return False
    record = json.loads(signal.read_bytes())
    actual = json.loads((control/"ready.json").read_bytes())
    check(control.parent == base and control.resolve() == control and
          set(actual) == {"origin", "epoch", "pid"} and
          record == dict(actual, control=control.name) == json.loads((base/(slot+".ready")).read_bytes()),
          "日终停止请求与当前宿主不符")
    return True


def interrupted_stop(base, previous):
    """Recover an explicit stop even when the previous host died before its final transaction."""
    if previous is None:
        return False
    check(previous["closed"] is True and previous["code"] != 0 and previous["active"] == 0,
          "旧代际退出状态未确认")
    records = [p for p in base.glob("pg*.receipt") if json.loads(p.read_bytes()) == previous]
    check(len(records) == 1, "旧代际回执不唯一")
    slot = records[0].stem
    row = json.loads((base/(slot+".ready")).read_bytes())
    control = base/row["control"]
    check(control.parent == base and control.resolve() == control and control.name.startswith("service-")
          and row["pid"] == previous["pid"] and json.loads((control/"exit.json").read_bytes()) == previous,
          "旧代际回执与宿主不符")
    return day_requested(base, slot, control)

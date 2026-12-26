"""Operator binding for a preprovisioned, supervised local station. No database access."""
from pathlib import Path
from hashlib import sha256
import time
from operator_console import check, load


def digest(path):
    check(path.is_file() and path.resolve()==path and path.stat().st_nlink==1,"文件归属不符")
    return sha256(path.read_bytes()).hexdigest()


def code_digest(tree):
    files=[]
    for name in ("tools","web","src"):
        for path in sorted((tree/name).rglob("*")):
            if path.suffix in (".py",".css",".js",".html"):
                files.append(path.relative_to(tree).as_posix()+" "+digest(path))
    return sha256("\n".join(files).encode()).hexdigest()


def authorize(binding, config, now, seconds, *, root=None):
    check(set(binding)=={"version","transport","profile","permit","code","owner","until","provider"}
          and binding["version"]=="operator/2" and binding["transport"] in ("loopback-pair","direct","office-single")
          and binding["provider"]=="private-pipe/1","管理员入口配置错误")
    check((binding["transport"]=="office-single") == (type(config.get("office")) is str),
          "试剪授权与监听范围不一致")
    ceiling=720
    if root is not None and (root/"authority.json").exists():
        from release_window import verify
        ceiling=verify(root,config)["host"]
    check(binding["profile"]==config and type(binding["until"]) is int
          and type(seconds) is int and 0<seconds<=ceiling and now+seconds<binding["until"],
          "运行配置已改变或剩余授权时间不足")


def validate(root, cfg, slot=None):
    root=Path(root)
    check(root.resolve()==root,"运行目录不符")
    permit=load(root/"permit.json")
    policy=load(root/"operator.json")
    approve=digest(root/"operator.json")
    seal=load(root/"activation.json")
    extended=permit["scope"].startswith("RELEASE-02-6R5-")
    if extended:
        from release_window import verify
        verify(root,cfg,slot)
    check((seal.get("sha256")==approve if extended else seal=={"sha256":approve})
          and digest(root/"permit.json")==policy["permit"]
          and permit["instance"]==cfg["instance"] and permit["run"]==root.name
          and permit["version"]=="BOOT-R2/1","运行身份未登记")
    authorize(policy,cfg,time.time(),cfg["seconds"] if slot is None else 1,root=root if extended else None)
    check(policy["until"]<=(permit["expires"]-621355968000000000)//10000000,
          "运行范围超出短测授权")
    check(policy["code"]==code_digest(Path(__file__).resolve().parents[1]),"运行代码已改变，请重新核准")
    for name,expected in policy["owner"].items():
        check(Path(name).name==name and digest(root/name)==expected,"启动组件版本不符")
    if policy["transport"] == "office-single":
        site=load(root/"office-site.json")
        check(permit["scope"]=="RELEASE-02-OFFICE-SITE-20261224"
              and policy["owner"]["office-site.json"]==cfg["office"]==digest(root/"office-site.json")
              and permit["files"]["office-site.json"]==cfg["office"]
              and load(root/"short.json")["driver"]["office-site.json"]==cfg["office"]
              and site["session"]==root.name and site["until"]<=policy["until"]
              and not (root/"withdraw").exists(),"缺少试剪现场授权")
    if slot is not None:
        ticket=load(root/(slot+".json"))
        check(ticket["operator"]==approve and ticket["profile"]==digest(root/"station.json"),
              "启动后配置变更，保持停单")
    return policy

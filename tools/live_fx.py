"""Core-owned, opt-in local audition of fixed resources. Only the sealed two-order listening session can opt in."""
from pathlib import Path
from uuid import UUID

from barlink_studio.cut_contract import pack, require, sha, unpack, fingerprint
from barlink_studio.fixed import Catalogue
from barlink_studio.music_library import Library
from barlink_studio import mix_contract, mix_render, real_mix as rm
from barlink_studio.volume import Refused
from live_io import note, read


def library(site):
    catalog=Catalogue(Path(site["root"]),Path(site["index"]).read_bytes(),rm.CATALOGUE)
    return Library(catalog,Path(site["authority"]).read_bytes(),rm.AUTHORITY)


def assignment(config,delivery,scope):
    site=config["listening"]
    require(config["profile"]=="closed/1" and config["production"] is False and config["K2"]=="pending"
            and delivery.volume.purpose=="test" and config["monitor"]==site["run"]
            and site["schema"]=="listening.1" and site["local"] is True and not config["relay"],"authority")
    with delivery.core.transaction()as(db,mode):
        delivery.gate(db,mode)
        batch,=db.execute("""SELECT b.number FROM studio.batches b
            JOIN studio.targets t ON t.batch_id=b.id
            WHERE b.id=%s AND b.owner_id=%s AND t.plan_id=%s AND t.voice=%s""",
            tuple(UUID(v)for v in (scope["context"]["batch"],scope["context"]["account"],
                  scope["context"]["output"],scope["voice"]["version"]))).fetchone()
    label=site["orders"][str(batch)]
    require(label in ("plain","opening"),"profile")
    return site,label


def choose(site,scope,voice):
    lib=library(site)
    src=rm.normalized(scope,voice)
    decision=lib.select(src,"piano")
    return decision,mix_render.opening(lib.catalogue,decision,src["voice"]["samples"])


def freeze(config,delivery,scope,record,folder):
    if "listening" not in config:
        return
    site,label=assignment(config,delivery,scope)
    facts=dict(mode=label,context=scope["context"],source=record["source"],voice=record["pcm48"],
               authorization=fingerprint(site),selection=None,reason="disabled",production=False)
    if label=="opening":
        try:
            decision,music=choose(site,scope,facts["voice"])
        except (OSError,ValueError,Refused):
            # Optional only before sealing. Never change a selected resource.
            facts.update(mode="plain",reason="optional_resource_unavailable")
        else:
            if music:
                facts.update(selection=unpack(decision),pcm=sha(music),reason="matched")
            else:
                facts.update(mode="plain",reason=unpack(decision)["reason"])
    note(folder/"opening.json",facts)


def stems(config,delivery,folder,scope,record,pcm,permit,current,receipt):
    if "listening" not in config:
        require("opening" not in receipt, "profile")
        return None
    site,label=assignment(config,delivery,scope)
    frozen=read(folder/"opening.json")
    require(fingerprint(frozen)==receipt["opening"] and frozen["production"] is False and
            frozen["authorization"]==fingerprint(site) and frozen["context"]==scope["context"]
            and frozen["source"]==scope["voice"]==record["source"]
            and frozen["voice"]==record["pcm48"]==sha(pcm),"scope")
    if frozen["mode"]=="plain":
        require(frozen["selection"] is None and
                ((label=="plain" and frozen["reason"]=="disabled") or
                 (label=="opening" and frozen["reason"] in ("optional_resource_unavailable","no_match","too_short"))),
                "downgrade")
        return None
    require(label==frozen["mode"]=="opening" and current(permit) is True,"authority")
    decision,music=choose(site,scope,sha(pcm))
    require(decision==pack(frozen["selection"]) and sha(music)==frozen["pcm"],"resource")
    bound=rm.bound(scope,permit,sha(pcm),decision)
    fx=bytes(len(pcm))
    body=mix_contract.plan(bound,pcm,fx,music)
    audio,bed=bytearray(),bytearray()
    for chunk,base in mix_render.blocks(body,pcm,fx,music):
        require(current(permit) is True,"stale")
        audio.extend(chunk)
        bed.extend(base)
    result=rm.Stems(decision,body,pcm,fx,music,bytes(bed),bytes(audio))
    proof=result.verify(scope,permit,sha(pcm))
    note(folder/"mix-plan.json",dict(plan=unpack(body),stems=result.stamp(),independent=proof))
    return result


def revalidate(config,delivery,scope,mix):
    if mix is not None:
        site,label=assignment(config,delivery,scope)
        require(label=="opening" and choose(site,scope,sha(mix.narration))==(mix.decision,mix.music),"revoked")

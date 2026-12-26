"""Local-only fixed opening. No graphic grant, semantic annotations or synthetic scope."""
from dataclasses import asdict, dataclass

from .cut_contract import fingerprint, require, sha, unpack
from .mix_contract import source_key, plan, reference
from .mix_review import reconcile

CATALOGUE = "efa103efc0ca7aaf68866761355f789e78cfd58d9375dff8d37a9ca0b2c7278b"
AUTHORITY = "4145de1c238e52fbdecf567ab7fbd072d1bca30351d9114caad2d83e634f93c2"
TRACK = "737b9c976ba46251b73ff1f6fc557508ae0a988e2c95c895e991a1d51b896f5b"
PCM4 = "2967dfa124c464fadd6dd14a3ecd9efdc85e282de2ec67017e8d734f7c46d7de"
OPENING = "isolated-real-opening-v1"


def normalized(scope, pcm48):
    v=scope["voice"]
    n=(v["samples"]*48000+v["rate"]-1)//v["rate"]
    require(type(pcm48) is str and len(pcm48)==64 and 19200<=n<=2880000, "sample_clock")
    return dict(context=scope["context"], voice=dict(rate=48000,samples=n,sha256=pcm48,
                version=v["version"],native=v))


def bound(scope,permit,pcm48,decision):
    pick=unpack(decision)
    src=normalized(scope,pcm48)
    track=pick["track"]
    require(pick["production"] is False and pick["library"]==CATALOGUE and pick["reason"]=="matched"
            and pick["key"]==dict(access="local",authorization=AUTHORITY,voice=source_key(src),
                                  required=False,style="piano"), "authority")
    require(track["scope"]=="local" and track["id"]=="P009" and track["sha256"]==TRACK
            and track["approved"] is True and track["purpose"]=="opening_music"
            and track["style"]=="piano" and track["qc"]=="pass" and track["start"]==0
            and track["end"]==192000 and track["version"]=="run-20261218-145604-2f4da22c"
            and fingerprint(dict(library=CATALOGUE,revision=1,tracks=[track]))==AUTHORITY, "resource")
    require(permit.input_digest==fingerprint(scope) and permit.batch==scope["context"]["batch"]
            and permit.snapshot==scope["snapshot"], "execution")
    return dict(schema=OPENING,target=scope["context"]["output"],context=fingerprint(scope["context"]),
                permit=asdict(permit),decision=sha(decision),events=[],samples=src["voice"]["samples"],
                native=fingerprint(scope["voice"]),voice=pcm48,production=False)


@dataclass(frozen=True)
class Stems:
    decision: bytes
    body: bytes
    narration: bytes
    fx: bytes
    music: bytes
    bed: bytes
    output: bytes

    def stamp(self):
        return dict(profile=OPENING,decision=sha(self.decision),body=sha(self.body),
                    mix=sha(self.output),bed=sha(self.bed),music=sha(self.music),
                    fx=sha(self.fx),voice=sha(self.narration))

    def verify(self,scope,permit,voice):
        expected=bound(scope,permit,voice,self.decision)
        require((expected["samples"]<192000 or sha(self.music)==PCM4) and
                sha(self.narration)==voice and not any(self.fx) and
                plan(expected,self.narration,self.fx,self.music)==self.body,"original")
        return reconcile(reference(self.body),self.body,expected,self.narration,self.fx,
                         self.music,self.bed,self.output)

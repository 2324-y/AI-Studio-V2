"""Closed FX tests. Synthetic samples are never approvals or source material."""
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from barlink_studio import accepted_inputs, real_mix as rm, real_review, mix_contract, mix_render
from barlink_studio.cut_render import RenderPermit
from barlink_studio.cut_contract import fingerprint, pack, sha, unpack, InvalidCut
import live_fx


class Opening(TestCase):
    def setUp(self):
        self.s=dict(context=dict(account="owner",batch="job",output="film"),
                    snapshot="b"*64,voice=dict(version="test",asset="source",rate=22050,
                    samples=11025,sha256="a"*64))
        self.p=RenderPermit("job","b"*64,fingerprint(self.s),"c"*64,"d"*64,"attempt",1)
        self.voice=b"\1\2"*24000
        self.key=sha(self.voice)
        self.pcm=rm.normalized(self.s,self.key)
        t=dict(approved=True,end=192000,energy="rms_-26dBFS",id="P009",purpose="opening_music",
               qc="pass",scope="local",sha256=rm.TRACK,start=0,style="piano",version="run-20261218-145604-2f4da22c")
        self.decision=pack(dict(key=dict(voice=mix_contract.source_key(self.pcm),authorization=rm.AUTHORITY,
            access="local",style="piano",required=False),reason="matched",track=t,library=rm.CATALOGUE,production=False))
        bound=rm.bound(self.s,self.p,self.key,self.decision)
        f,m=bytes(48000),b"\2\0"*24000
        body=mix_contract.plan(bound,self.voice,f,m)
        [(out,bed)]=mix_render.blocks(body,self.voice,f,m)
        self.stems=rm.Stems(self.decision,body,self.voice,f,m,bed,out)

    def test_preserve_samples_and_reconcile(self):
        self.assertEqual(self.pcm["voice"]["native"],self.s["voice"])
        self.assertEqual(self.stems.verify(self.s,self.p,self.key)["samples"],24000)

    def test_local_only_unchanged_resource(self):
        for k,v in [("id","P008"),("scope","commercial"),("sha256","1"*64),("approved",False)]:
            d=unpack(self.decision)
            d["track"][k]=v
            with self.assertRaises(InvalidCut):rm.bound(self.s,self.p,self.key,pack(d))

    def test_reject_target_and_attempt_swap(self):
        with self.assertRaises(InvalidCut):
            self.stems.verify(dict(self.s,context=dict(self.s["context"],output="another")),self.p,self.key)
        with self.assertRaises(InvalidCut):
            self.stems.verify(self.s,replace(self.p,attempt="other"),self.key)

    def test_reject_replace_trim_shift_and_invisible_sound(self):
        x=self.stems
        for mutant in [replace(x,output=x.output[2:]+x.output[:2]),replace(x,output=x.output[:-2]),
                replace(x,fx=b"xx"+x.fx[2:]),replace(x,music=b"xx"+x.music[2:]),
                replace(x,narration=b"xx"+x.narration[2:])]:
            with self.assertRaises(InvalidCut):mutant.verify(self.s,self.p,self.key)

    def test_voice_qc_does_not_match_opening(self):
        with self.assertRaises(InvalidCut):
            real_review.voice_only(24000,self.key,dict(mix=sha(self.stems.output)),[])
        with self.assertRaises(InvalidCut):
            real_review.opening_only(24000,self.key,dict(mix=self.key),[],self.stems,self.s,self.p)

    def test_off_branch_and_no_match(self):
        self.assertIsNone(live_fx.stems({},None,None,None,None,None,None,None,{}))
        with patch.object(live_fx,"assignment",return_value=({},"opening")),patch.object(
                live_fx,"choose",return_value=(pack(dict(reason="no_match")),b"")),patch.object(live_fx,"note")as log:
            from pathlib import Path
            live_fx.freeze({"listening":{}},None,self.s,dict(source=self.s["voice"],pcm48=self.key),Path("."))
            self.assertEqual(log.call_args.args[1]["mode"],"plain")

    def test_source_schedule_defers_if_download_began_after_first_read(self):
        batch,draft,key,origin=[uuid4()for _ in range(4)]
        db=MagicMock()
        svc=SimpleNamespace(core=SimpleNamespace(transaction=lambda:nullcontext((db,"NORMAL"))),
            gate=MagicMock(),volume=SimpleNamespace(volume_id=uuid4()))
        db.execute.return_value.fetchall.return_value=[(key,origin)]
        db.execute.return_value.fetchone.side_effect=[(draft,),(1,)]
        with patch.object(accepted_inputs,"_facts",return_value=(batch,None,1,{},0)),patch.object(
                accepted_inputs,"pinned",return_value=nullcontext()):
            self.assertEqual(accepted_inputs.schedule_inputs(svc,batch),[])
            self.assertFalse(any("INSERT" in c.args[0] for c in db.execute.call_args_list))

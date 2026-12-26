"""Native file effects and role checks, no service deployment."""
from contextlib import nullcontext
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4
from barlink_studio.accounts import Accounts, Rejected
from barlink_studio.capacity import Capacity, Limits
from barlink_studio.delivery import registered_voice, digest
from barlink_studio.host_checks import Stopped
from barlink_studio.real_candidate import KIND
from barlink_studio.volume import Refused, Volume
from registered_accounts import RegisteredAccounts, account_mode, STAFF


@dataclass(frozen=True)
class Members:
    owners:frozenset

    def check(self, volume):
        return volume


class UserVolume(TestCase):
    def setUp(self):
        self.uid,self.admin,self.new,self.key,self.upload,self.epoch=[uuid4() for _ in range(6)]
        self.data=b"R4 sample"
        self.sha=sha256(self.data).hexdigest()
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name).resolve(strict=True)/self.key.hex
        self.v=Volume(uuid4(),self.path.parent,{},"x","y","z","media")
        object.__setattr__(self.v,"_writer_epoch",self.epoch)
        object.__setattr__(self.v,"_media",Members(frozenset({self.uid})))
        self.records=[]
        for method,fn in (("target",lambda key:nullcontext(self.path)),
                          ("authority",lambda:self.v._media),
                          ("start_file",lambda *v:self.records.append("open")),
                          ("confirm_writer",lambda *v:self.records.append("writer")),
                          ("register_file",lambda *v:self.records.append("closed"))):
            ctx=patch.object(Volume,method,side_effect=fn)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.db=MagicMock()
        self.rows=[(self.uid,"user"),(self.admin,"admin")]
        self.db.execute.return_value.fetchall.return_value=self.rows
        self.svc=NS(core=NS(transaction=lambda:nullcontext((self.db,None))),volume=self.v,gate=MagicMock())

    def write(self,owner):
        return self.v.create(self.key,BytesIO(self.data).read,len(self.data),self.sha,
                             intent=dict(owner=str(owner),upload=str(self.upload),position=0))

    def test_unknown_before_open(self):
        with self.assertRaises(Refused):
            self.write(self.new)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.records,[])

    def test_capacity_before_insert(self):
        cap=Capacity(None,None,self.v,Limits(256<<20,1024<<20,10240<<20,8<<20))
        cap.transaction=lambda:nullcontext(self.db)
        with patch("barlink_studio.capacity.session_owner",return_value=self.new):
            with self.assertRaises(Refused):
                cap.reserve("fake",uuid4(),uuid4(),"VISUAL","mp4",len(self.data),self.sha)
        self.db.execute.assert_not_called()

    def test_revoked_before_create(self):
        with patch.object(Volume,"authority",side_effect=[self.v._media,Members(frozenset())]):
            with self.assertRaises(Refused):
                self.write(self.uid)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.records,[])

    def test_restricted(self):
        accounts=RegisteredAccounts(None,None,self.svc,"restricted",lambda:True)
        with self.assertRaises(Rejected):
            accounts.register("user","test")
        with patch.object(Accounts,"login",return_value=NS(actor=NS(role="admin",user_id=self.admin),token="fake")),patch.object(Accounts,"logout") as logout:
            with self.assertRaises(Rejected):
                accounts.login("user","test")
            logout.assert_called_once()
        self.rows.append((self.new,"user"))
        with self.assertRaises(Stopped):
            accounts.refresh()

    def test_refresh_and_restart(self):
        team=RegisteredAccounts(None,None,self.svc,STAFF,lambda:True)
        with patch.object(Accounts,"register",side_effect=lambda *a:self.rows.append((self.new,"user"))):
            team.register("abc","test")
        self.assertIn(self.new,self.v.authority().owners)
        self.write(self.new)
        self.assertEqual(self.path.read_bytes(),self.data)
        self.assertEqual(self.records,["open","writer","closed"])
        self.rows.remove((self.uid,"user"))
        restarted=RegisteredAccounts(None,None,self.svc,STAFF,lambda:True)
        restarted.refresh(NS(role="admin",user_id=self.admin))
        self.assertEqual(self.v.authority().owners,frozenset({self.new}))

    def test_inactive_and_escalation(self):
        team=RegisteredAccounts(None,None,self.svc,STAFF,lambda:False)
        with self.assertRaises(Rejected):
            team.register("abc","test")
        with self.assertRaises(Rejected):
            team.refresh(NS(role="admin",user_id=self.uid))
        with self.assertRaises(Refused):
            self.write(self.admin)
        self.assertFalse(self.path.exists())

    def test_staff_not_inherited(self):
        self.assertEqual(account_mode({},{},{}),"restricted")
        with self.assertRaises(Stopped):
            account_mode(dict(access=STAFF),{},{})
        a=dict(access=STAFF,plan=dict(release="a"*64))
        with self.assertRaises(Stopped):
            account_mode(a,a,a)

    def test_consistent_gate(self):
        binding=dict(source="registered-acceptance/1",role="render",volume=self.v.binding,
                     owner=str(self.uid),target=str(self.new),reference="a"*64)
        entity=dict(id="test",sha=self.sha,size=len(self.data))
        proof=dict(checker=KIND,qc="PASS",isolated_k2="PASS",K2="pending",production=False,
                   publish=False,download=False,missing=0,faults=0,reference=binding["reference"],
                   challenge=digest([self.key.hex,binding,entity,str(self.upload),9]))
        def check(p):
            return registered_voice(p,binding,self.v,self.uid,self.new,self.key,self.upload,9,entity)
        self.assertTrue(check(proof))
        for name,bad in dict(production=True,K2="PASS",missing=False,isolated_k2="UNKNOWN",qc="FAIL",
                             checker="other",challenge="b"*64,reference="b"*64,download=True).items():
            self.assertFalse(check(dict(proof,**{name:bad})),name)

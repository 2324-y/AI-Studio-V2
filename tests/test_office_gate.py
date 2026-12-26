"""Offline only. No sockets are bound by these tests."""
import ssl
from unittest import TestCase
from unittest.mock import Mock, patch
from barlink_studio.secure_listener import forward_pair, exact_peer, listen
from barlink_studio.host_checks import Stopped
from office_site import approved_site
from station_policy import authorize


class OfficeGate(TestCase):
    def setUp(self):
        self.peer="192.168.0.17"
        self.site=dict(address="192.168.1.12",peer=self.peer,network="192.168.0.0/23",
                       upstream=43002,external=18443,session="trial",since=100,until=900,
                       exe="sample",interface=3,program="a"*64,certificate="b"*64,
                       approval="c"*64,mode="isolated-peer/1")
        self.plan=approved_site(self.site,"trial",150)

    def test_single_peer(self):
        local=self.plan["front"]
        self.assertTrue(exact_peer(self.plan,local,(self.peer,41000),self.peer))
        for peer in ("192.168.0.18","127.0.0.1",local[0]):
            self.assertFalse(exact_peer(self.plan,local,(peer,41000),self.peer))
        self.assertFalse(exact_peer(self.plan,self.plan["upstream"],(self.peer,41000),self.peer))

    def test_wrong_binding(self):
        for change in (dict(external=15884),dict(upstream=15884),dict(peer=self.site["address"]),
                       dict(peer="127.0.0.1"),dict(peer="0.0.0.0"),dict(peer="192.168.0.16/28"),
                       dict(peer="192.168.2.1"),dict(address="0.0.0.0"),dict(peer="::1")):
            with self.assertRaises(ValueError):
                approved_site(dict(self.site,**change),"trial",101)

    def test_station_scope(self):
        for arg in (dict(session="foreign"),dict(since=151),dict(until=150),dict(until=9999),
                    dict(approval=""),dict(mode="production"),dict(interface=True)):
            with self.assertRaises(Stopped):
                approved_site(dict(self.site,**arg),"trial",150)

    def test_no_dial_without_actual_peer(self):
        sock=Mock()
        sock.getsockname.return_value=self.plan["front"]
        sock.getpeername.return_value=("192.168.1.9",51100)
        with patch("socket.create_connection") as connect:
            with self.assertRaises(ValueError):
                forward_pair(sock,self.plan,lambda: True,peer=self.peer)
            sock.getpeername.return_value=(self.peer,51100)
            with self.assertRaises(ValueError):
                forward_pair(sock,self.plan,lambda: False,peer=self.peer)
            connect.assert_not_called()

    def test_revoked_before_bind(self):
        with patch("socket.socket") as sock, self.assertRaises(ValueError):
            with listen(ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER),None,None,None,
                        office=self.plan,access=(self.peer,lambda:False)):
                self.fail()
        sock.assert_not_called()

    def test_pair_one_to_one(self):
        from contextlib import nullcontext
        front=Mock()
        back=Mock()
        front.getpeername.return_value=(self.peer,49200)
        front.getsockname.return_value=self.plan["front"]
        back.getpeername.return_value=self.plan["upstream"]
        back.getsockname.return_value=("127.0.0.1",55201)
        audit=Mock()
        live=lambda:True
        with patch("socket.create_connection",return_value=nullcontext(back)) as dial, \
                patch("barlink_studio.secure_listener.pump") as pump:
            forward_pair(front,self.plan,live,peer=self.peer,connected=audit)
            audit.assert_called_once_with(49200,55201)
            dial.assert_called_once_with(self.plan["upstream"],timeout=4)
            pump.assert_called_once_with(front,back,live)

    def test_old_operator_cannot_open_office(self):
        cfg=dict(office=False)
        rule=dict(version="operator/2",transport="office-single",profile=cfg,permit="a",
                  owner={},until=500,code="b",provider="private-pipe/1")
        with self.assertRaises(ValueError):
            authorize(rule,cfg,100,20)

    def test_direct_and_expired_upstream_refused(self):
        from contextlib import nullcontext
        from barlink_studio.secure_listener import _Upstream
        port=("127.0.0.1",55191)
        address=self.plan["upstream"]
        pairs=_Upstream(address)
        inbound,back=Mock(),Mock()
        inbound.getsockname.return_value=back.getpeername.return_value=address
        inbound.getpeername.return_value=back.getsockname.return_value=port
        self.assertFalse(pairs.paired(port,inbound))
        with patch("socket.socket",return_value=nullcontext(back)):
            with pairs.dial(address,timeout=4):
                self.assertTrue(pairs.paired(port,inbound))
                inbound.getsockname.return_value=("127.0.0.1",55192)
                self.assertFalse(pairs.paired(port,inbound))
            inbound.getsockname.return_value=address
            self.assertFalse(pairs.paired(port,inbound))
            back.connect.side_effect=OSError
            with self.assertRaises(OSError), pairs.dial(address,timeout=4):
                self.fail()
            self.assertEqual(pairs.active,{})

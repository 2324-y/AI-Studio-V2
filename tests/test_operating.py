import unittest
from pathlib import Path
from unittest.mock import patch

from barlink_studio.dispatcher import Lane
from barlink_studio.host_checks import Stopped
from barlink_studio.media_probe import Probe
from barlink_studio.secure_listener import office_plan, peer_allowed
from barlink_studio.word_layout import compose
from barlink_studio.volume import Refused


class Operating(unittest.TestCase):
    def test_resource_stop(self):
        lane = Lane(lambda: False)
        with self.assertRaises(Stopped), lane.take(10):
            self.fail()

    def test_deadline_and_cleanup(self):
        lane = Lane(lambda: True)
        with self.assertRaises(Stopped), lane.take(121):
            self.fail()
        with patch("barlink_studio.dispatcher.monotonic", side_effect=[1, 61]):
            with self.assertRaises(Stopped), lane.take(60):
                pass
        self.assertFalse(lane.lock.locked())
        self.assertIsNone(lane.deadline)

    def test_office_planning_only(self):
        self.assertFalse(office_plan("192.168.1.5", "192.168.0.0/23", 15884, 18443)["enabled"])
        for ip in ("0.0.0.0","127.0.0.1","192.168.0.0","192.168.2.1","192.168.1.255"):
            with self.assertRaises(ValueError):
                office_plan(ip, "192.168.0.0/23", 15884, 18443)

    def test_forward_requires_real_office_peer(self):
        plan = office_plan("192.168.1.5", "192.168.0.0/23", 15884, 18443)
        self.assertTrue(peer_allowed(plan, plan["front"], ("192.168.0.11", 35000)))
        for host in ("203.0.113.2", "127.0.0.1", "192.168.1.255"):
            self.assertFalse(peer_allowed(plan, plan["front"], (host, 35000)))
        self.assertFalse(peer_allowed(plan, plan["upstream"], ("192.168.0.11", 35000)))

    def test_decode_bound_to_observed_track(self):
        import json
        with patch("barlink_studio.media_probe.plain") as plain:
            plain.return_value.st_size = 10
            for codec, w, h, seconds in (("hevc",3840,2160,25),("h264",3840,2160,10),
                                          ("hevc",1920,1080,10), ("hevc",2160,3840,25)):
                seen = []
                class Audit(Probe):
                    def call(self, name, args, budget=0):
                        seen.append(self._deadline(name,args))
                        if name == "ffprobe":
                            return json.dumps(dict(format=dict(format_name="mov"),streams=[
                                dict(index=0,codec_type="video",codec_name=codec,width=w,height=h,
                                     disposition=dict(attached_pic=0),duration_ts=1)]))
                        raise Refused("decode")
                probe = object.__new__(Audit)
                probe.video_threads = 4
                path = Path.cwd()/"input"
                with self.assertRaises(Refused):
                    probe.inspect(path,"VISUAL","mp4",60)
                self.assertEqual(seen,[10,seconds])
                self.assertEqual(probe._mp4_seconds(path),10)


class Words(unittest.TestCase):
    @staticmethod
    def measure(s, n):
        half = len(s)*n//3
        return -half,-40,half,40

    def test_languages(self):
        for text in ("recording continues", "¿Quién lo diría?", "Grüße aus München!",
                     "confiar en él y de", "motivo. Cansada de", "La dejé colocada sin",
                     "Puedes pedirla", "montar dramas sin","¡Sólo 12,30 €!","A  B  2026"):
            rows, size = compose(text, self.measure)
            self.assertEqual("".join(rows),text)
            self.assertTrue(len(rows)==1 or rows[0].endswith(" "))
            self.assertEqual(size,80)

    def test_chinese(self):
        text = "这是保持原有排版的一行中文字幕"
        self.assertEqual(compose(text,self.measure)[0], (text[:12],text[12:]))

    def test_extreme(self):
        text = "W"*24
        rows,size = compose(text,self.measure)
        self.assertEqual("".join(rows),text)
        self.assertLessEqual(max(len(x)*size//3 for x in rows),510)

    def test_size_fallback(self):
        rows,size = compose("W"*24, lambda row,n:(-len(row)*n//2-36,-40,len(row)*n//2+36,40))
        self.assertLess(size,80)
        self.assertEqual("".join(rows),"W"*24)

    def test_forwarding_drains_short_writes_and_closes_both_halves(self):
        import socket
        from barlink_studio.secure_listener import pump

        class Peer:
            def __init__(self, packets):
                self.packets = iter(packets)
                self.output = bytearray()
                self.closed = False

            def setblocking(self, flag):
                if flag:
                    raise AssertionError("blocking socket")

            def recv(self, ignored):
                return next(self.packets)

            def send(self, block):
                if self.closed:
                    raise AssertionError("write after shutdown")
                n = min(len(block), 3)
                self.output.extend(block[:n])
                return n

            def shutdown(self, mode):
                if self.closed or mode != socket.SHUT_WR:
                    raise AssertionError("invalid shutdown")
                self.closed = True

        client = Peer([b"opaque-a", b"opaque-b", b""])
        server = Peer([b"reverse", b""])
        with patch("select.select", side_effect=lambda r, w, *_: (r, w, [])):
            pump(client, server, lambda: True)
        self.assertTrue(client.closed and server.closed)
        self.assertEqual(client.output, b"reverse")
        self.assertEqual(server.output, b"opaque-aopaque-b")

    def test_breaks_at_reported_words(self):
        for text, token in [
            ("confiar en él y de", "él"), ("montar dramas sin", "dramas"),
            ("motivo. Cansada de", "Cansada"), ("La dejé colocada sin", "colocada"),
            ("la conecté al móvil por", "al"), ("OTG y todo lo que él", "lo"),
            ("Ya no hace falta", "falta"), ("discutir quién tiene", "quién"),
            ("razón. La verdad habla", "verdad"), ("Puedes pedirla", "pedirla"),
        ]:
            lines, _ = compose(text, lambda row, n: (-len(row)*n//4, -32, len(row)*n//4, 32))
            self.assertIn(token, [w for row in lines for w in row.split()])
            self.assertEqual("".join(lines), text)

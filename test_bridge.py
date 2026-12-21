import asyncio
import json
import unittest
from unittest.mock import patch

import tally_bridge as b


class Bridge(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        b.state = self.s = b.AppState()
        self.p = b.OseeProtocol()

    def feed(self, bus, value, ip="127.0.0.2"):
        packet = json.dumps({"id": bus + "Tally", "value": value}).encode()
        self.p.datagram_received(packet, (ip, 19018))

    def test_discovery(self):
        for msg in (b'bad', b'{}', b'{"type":"get","id":"pgmTally","value":[]}'):
            self.p.datagram_received(msg, ("127.0.0.1", 1))
        self.assertIsNone(self.s.osee_ip)
        self.feed("pgm", [1])
        self.feed("pgm", [3], "127.0.0.3")
        self.assertEqual(self.s.pgm_list, [1])
        self.p.expire(self.s.fresh["pgm"] + 1.01)
        self.assertFalse(self.s.osee_connected_state)
        self.feed("pgm", [2], "127.0.0.3")
        self.assertEqual(self.s.osee_ip, "127.0.0.3")

    def test_aux(self):
        with patch.object(b, "AUX_CHANNEL", 7):
            for bus in ("pgm", "pvw"):
                for value, expected in [([1], [1]), (["AUX"], [7]), (["?", 2], [2]),
                                        ([99], []), ({"unknown": 1}, []), ("3", [3])]:
                    self.feed(bus, value)
                    self.assertEqual(getattr(self.s, bus + "_list"), expected)

    def test_combined(self):
        self.p.datagram_received(b'{"id":"pgmTally","value":[1]} {"id":"pvwTally","value":[1,2]}', ("localhost",1))
        self.assertEqual(b.get_emulator_tally_string(), "TALLY OK 12" + "0"*14 + "\r\n")
        self.s.test_mode = True
        self.s.test_pgm, self.s.test_pvw = 2, 1
        self.assertTrue(b.get_emulator_tally_string().startswith("TALLY OK 21"))

    async def test_tcp(self):
        async with await asyncio.start_server(b.vmix_tcp_dispatcher, "127.0.0.1", 0) as server:
            r,w = await asyncio.open_connection(*server.sockets[0].getsockname())
            self.addCleanup(w.close)
            w.write(b"SUBSCRIBE TALLY\r\n")
            for prefix in (b"VERSION", b"SUBSCRIBE OK", b"TALLY OK 00"):
                self.assertTrue((await asyncio.wait_for(r.readline(), 1)).startswith(prefix))
            for bus, value, expected in [("pgm", [1], "10"), ("pvw", [2], "12"),
                                         ("pgm", ["unmapped"], "02"), ("pgm", [1], "12")]:
                self.feed(bus, value)
                line = await asyncio.wait_for(r.readline(), .08)
                self.assertTrue(line.startswith(("TALLY OK "+expected).encode()))
            self.s.fresh["pgm"] -= 2
            self.p.expire(b.time.monotonic())
            self.assertTrue((await asyncio.wait_for(r.readline(), .08)).startswith(b"TALLY OK 02"))
            w.close()
            await w.wait_closed()

    async def test_proxy(self):
        class Writer:
            data = b""
            def write(self, data):
                self.data += data
            async def drain(self):
                pass
            def close(self):
                pass
        r,w = asyncio.StreamReader(), Writer()
        with patch.object(b, "log_packet"):
            task = asyncio.create_task(b.proxy_pipe(r,w,"VM->HL"))
            r.feed_data(b"TALLY OK 1")
            await asyncio.sleep(0)
            r.feed_data(b"2\r\n")
            r.feed_eof()
            await task
            self.assertEqual(w.data, b"TALLY OK 12" + b"0"*14 + b"\r\n")

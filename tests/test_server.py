import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from wifimon import server

GOOD = {"name": "note-sala", "ssid": "Casa", "bssid": "AA:BB:CC:00:00:02",
        "dbm": -61, "channel": 44, "time": "2026-11-29T10:00:00"}


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.store = server.ReadingStore()
        self.server = server.ReadingServer(
            0, self.store, lambda: ["resumo <b>"], host="127.0.0.1", key="segredo123")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.open = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def request(self, path, body=None, content_type="application/json", **headers):
        if content_type and body is not None:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(self.base + path, data=body, headers=headers)
        try:
            with self.open(request, timeout=5) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, ""

    def post(self, data, **options):
        options.setdefault("X-Chave", "segredo123")
        return self.request("/leituras", json.dumps(data).encode(), **options)[0]

    def test_post_and_read_back(self):
        self.assertEqual(self.post(GOOD), 204)
        status, text = self.request("/leituras")
        [reading] = json.loads(text)
        self.assertEqual((status, reading["name"], reading["bssid"], reading["dbm"]),
                         (200, "note-sala", "aa:bb:cc:00:00:02", -61))

    def test_page_is_escaped(self):
        status, text = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("resumo &lt;b&gt;", text)

    def test_rejects_bad_requests(self):
        self.assertEqual(self.post(dict(GOOD, dbm="forte")), 400)
        self.assertEqual(self.post(dict(GOOD, name="")), 400)
        self.assertEqual(self.post([1]), 400)
        self.assertEqual(self.request("/leituras", b"{", "application/json",
                                      **{"X-Chave": "segredo123"})[0], 400)
        self.assertEqual(self.post(GOOD, content_type="text/plain"), 415)
        self.assertEqual(self.post(dict(GOOD, time="x" * 5000)), 413)
        self.assertEqual(self.request("/outra")[0], 404)
        self.assertEqual(self.request("/", Host="exemplo.com")[0], 403)
        self.assertEqual(self.store.list(), [])

    def test_sender_delivers(self):
        sender = server.Sender(self.base.removeprefix("http://"), lambda: 5, "segredo123")
        self.assertTrue(sender.send(GOOD))
        self.assertEqual(self.store.list()[0]["name"], "note-sala")

    def test_post_needs_the_key(self):
        for key in ("", "errado", "segredo12"):
            self.assertEqual(self.post(GOOD, **{"X-Chave": key}), 401)
        self.server.key = ""
        self.assertEqual(self.post(GOOD, **{"X-Chave": ""}), 401)
        self.assertEqual(self.store.list(), [])
        sender = server.Sender(self.base.removeprefix("http://"), lambda: 5, "errado")
        self.assertFalse(sender.send(GOOD))
        self.assertIn("código recusado", sender.status)

    def test_other_machines_cannot_read(self):
        with mock.patch.object(server, "is_loopback", return_value=False):
            for path in ("/", "/leituras", "/estado"):
                self.assertEqual(self.request(path)[0], 403, path)
            self.assertEqual(self.post(GOOD), 204)

    def phone(self, store, ip="192.168.137.20", **extra):
        data = dict({"name": "iPhone", "battery": 50}, **extra)
        store.add(server.validate_reading(data), ip)

    def test_phone_battery_is_kept_across_restarts(self):
        now = [1000]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "baterias.json"
            store = server.ReadingStore(path=path, wall=lambda: now[0])
            self.phone(store, battery=65)
            self.assertEqual(store.list(), [])
            store.battery("192.168.137.20", "aa")
            now[0] += 7200
            again = server.ReadingStore(path=path, wall=lambda: now[0])
            # Preso ao MAC: continua valendo mesmo com outro IP.
            item = again.battery("192.168.137.99", "aa")
            self.assertEqual((item["battery"], item["age"]), (65, 7200))
            now[0] += server.PHONE_EXPIRE_S
            self.assertIsNone(again.battery("192.168.137.99", "aa"))

    def test_phones_with_the_same_name_do_not_share_a_battery(self):
        store = server.ReadingStore()
        self.phone(store)
        self.assertIsNone(store.battery("192.168.137.21", "bb"))
        self.assertEqual(store.battery("192.168.137.20", "aa")["battery"], 50)

    def test_old_unbound_send_is_not_given_to_whoever_has_the_ip(self):
        now = [1000]
        store = server.ReadingStore(wall=lambda: now[0])
        self.phone(store)
        now[0] += server.BIND_S + 1
        self.assertIsNone(store.battery("192.168.137.20", "bb"))

    def test_phone_keeps_the_last_charger_notice(self):
        store = server.ReadingStore()
        for ip, extra, expected in (
                ("192.168.137.20", {"plugged": True}, True),
                ("192.168.137.20", {}, True),
                ("192.168.137.30", {}, True),  # mudou de IP, mesmo MAC
                ("192.168.137.30", {"plugged": False}, False),
                ("192.168.137.30", {}, False)):
            self.phone(store, ip, **extra)
            self.assertEqual(store.battery(ip, "aa")["plugged"], expected)

    def test_sender_survives_server_down(self):
        sender = server.Sender("127.0.0.1:1", lambda: 5)
        self.assertFalse(sender.send(GOOD))
        self.assertIn("indisponível", sender.status)

    def test_old_readings_expire_and_store_is_bounded(self):
        now = [0]
        store = server.ReadingStore(clock=lambda: now[0])
        for index in range(60):
            now[0] = index
            store.add({"name": f"n{index:02}"}, "192.168.1.2")
        self.assertEqual(len(store.list()), server.MAX_DEVICES)
        now[0] = 59 + server.EXPIRE_S + 1
        self.assertEqual(store.list(), [])

    def test_only_local_addresses(self):
        for address in ("192.168.1.7", "192.168.137.1", "127.0.0.1", "fe80::1%4"):
            self.assertTrue(server.is_local(address), address)
        for address in ("8.8.8.8", "2001:4860:4860::8888", "x"):
            self.assertFalse(server.is_local(address), address)


if __name__ == "__main__":
    unittest.main()

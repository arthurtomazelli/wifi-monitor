import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from wifimon import config as configuration
from wifimon import hostmode, logs, server, tether, ui, vendors

REPLY = json.dumps({
    "state": "On", "ssid": "Casa", "band": "FiveGigahertz", "max": 8,
    "clients": [{"mac": "DC-21-5C-00-00-01",
                 "names": ["DESKTOP-X", "192.168.137.250"]}]})


class TetherTests(unittest.TestCase):
    def test_parse(self):
        state = tether.parse_reply(REPLY)
        self.assertEqual((state["on"], state["band"]), (True, "5 GHz"))
        self.assertEqual(state["clients"], [
            {"mac": "dc:21:5c:00:00:01", "name": "DESKTOP-X", "ip": "192.168.137.250"}])

    def test_errors(self):
        for text in ('{"error": "sem acesso"}', "lixo", "{}", "[]"):
            with self.subTest(text), self.assertRaises(tether.TetherError):
                tether.parse_reply(text)

    def session(self, code, timeout=10):
        session = tether.TetherSession(timeout=timeout)
        session.command = [sys.executable, "-u", "-c", code]
        self.addCleanup(session.close)
        return session

    def test_one_process_is_reused(self):
        session = self.session(
            f"import sys\nfor line in sys.stdin: print({REPLY!r}, flush=True)")
        session.query()
        first = session.pid
        session.query()
        self.assertEqual(session.pid, first)

    def test_silent_or_dead_process(self):
        for code in ("import time; time.sleep(30)", "pass"):
            with self.subTest(code), self.assertRaises(tether.TetherError):
                self.session(code, timeout=1).query()


class FakeTether:
    def __init__(self):
        self.reply = REPLY

    def query(self):
        if self.reply is None:
            raise tether.TetherError("falhou")
        return tether.parse_reply(self.reply)


class MonitorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.tether = FakeTether()
        self.adapters = ("Hotspot", "b2:00:00:00:00:01", "Ethernet")
        self.bytes = {"Hotspot": [0, 0], "Ethernet": [0, 0]}
        self.latency = 12
        config = configuration.load(self.folder / "none.json")
        self.monitor = hostmode.HotspotMonitor(
            config, self.folder, self.tether, server.ReadingStore(),
            vendors.Vendors(self.folder / "oui.csv"),
            adapters=lambda: self.adapters,
            counters=lambda: {k: SimpleNamespace(bytes_sent=s, bytes_recv=r)
                              for k, (s, r) in self.bytes.items()},
            arp=lambda: [("192.168.137.9", "aa:00:00:00:00:09"),
                         ("192.168.137.255", "ff:ff:ff:ff:ff:ff"),
                         ("192.168.1.1", "aa:00:00:00:00:01")],
            ping=lambda host: self.latency, gateway=lambda host: "192.168.1.1",
            battery=lambda: False, power_warnings=lambda battery: ["vai suspender"])
        self.addCleanup(logs.close, self.monitor.log)

    def screen(self, now=100):
        return "\n".join(self.monitor.lines(now, 120) and self.monitor.snapshot)

    def log(self):
        return (self.folder / "hotspot.log").read_text(encoding="utf-8")

    def test_clients_and_warnings(self):
        self.monitor.refresh_hotspot(10)
        self.monitor.refresh_hotspot(130)
        text = self.screen(130)
        for part in ("LIGADO", "DESKTOP-X", "192.168.137.250", "visto há 2min",
                     "vai suspender", "b2:00:00:00:00:01"):
            self.assertIn(part, text)

    def test_hotspot_drop_is_alerted_and_logged(self):
        self.monitor.refresh_hotspot(0)
        self.tether.reply = REPLY.replace('"On"', '"Off"')
        self.monitor.refresh_hotspot(5)
        self.assertIn("HOTSPOT CAIU", self.screen(15))
        self.assertEqual(self.monitor.clients, [])
        self.tether.reply = REPLY
        self.monitor.refresh_hotspot(65)
        self.assertIn("ficou desligado por 1min", self.log())

    def test_arp_fallback_when_powershell_fails(self):
        self.tether.reply = None
        self.monitor.refresh_hotspot(0)
        self.assertEqual([c["ip"] for c in self.monitor.clients], ["192.168.137.9"])
        self.assertIn("tabela ARP", self.screen())

    def test_speed_from_counters(self):
        self.monitor.refresh_hotspot(0)
        self.monitor.sample_speed(0)
        self.bytes = {"Hotspot": [2_500_000, 250_000], "Ethernet": [125_000, 5_000_000]}
        self.monitor.sample_speed(2)
        # Hotspot: "enviado" é o download dos aparelhos.
        self.assertEqual(self.monitor.rates["hotspot"], (10.0, 1.0))
        self.assertEqual(self.monitor.rates["internet"], (20.0, 0.5))

    def test_outage_start_and_duration(self):
        self.monitor.check_quality(0)
        self.latency = None
        for now in (5, 10, 15):
            self.monitor.check_quality(now)
        self.assertEqual(self.monitor.internet.down_since, 5)
        self.assertIn("sem resposta", self.screen(15))
        self.latency = 20
        self.monitor.check_quality(65)
        self.assertIn("duração=1min", self.log())
        self.assertEqual((self.monitor.internet.outages, self.monitor.internet.loss),
                         (1, 60.0))

    def test_single_lost_ping_is_not_an_outage(self):
        quality = hostmode.Quality("x")
        for now, value in enumerate((10, None, 10)):
            self.assertIsNone(quality.record(now, value))
        self.assertEqual(quality.outages, 0)

    def test_notebook_readings(self):
        self.monitor.store.add(server.validate_reading(
            {"name": "note", "ssid": "Casa", "bssid": "b2:00:00:00:00:01",
             "dbm": -55, "channel": 44}), "192.168.137.250")
        self.monitor.refresh_hotspot(0)
        text = self.screen()
        self.assertIn("canal 44", text)
        self.assertRegex(text, r"note\s+-55 dBm\s+hotspot")
        self.assertTrue(ui.format_screen(self.monitor.lines(1, 80), 80, 40))



    def reading(self, **extra):
        data = {"name": "note", "ssid": "Casa", "bssid": "b2:00:00:00:00:01", "dbm": -56}
        self.monitor.store.add(server.validate_reading(dict(data, **extra)),
                               "192.168.137.250")

    def test_reading_joins_the_hotspot_client(self):
        self.reading(name="DESKTOP-X", battery=15, plugged=False)
        self.monitor.refresh_hotspot(0)
        hotspot, device = self.monitor.overlay_rows()
        self.assertEqual(hotspot["details"][1]["text"], "1 device")
        self.assertEqual((device["id"], device["label"]),
                         ("device:desktop-x", "desktop-x"))
        self.assertNotIn("value", device)
        self.assertEqual(device["details"], [{"text": "connected"},
                                             {"text": "15%", "hot": True}])
        json.dumps([hotspot, device])

    def test_client_without_reading_is_listed(self):
        self.monitor.refresh_hotspot(0)
        device = self.monitor.overlay_rows()[1]
        self.assertEqual(device["details"], [{"text": "connected"}])
        self.assertNotIn("value", device)

    def test_only_devices_on_the_hotspot_get_a_row(self):
        self.monitor.store.add(server.validate_reading(
            {"name": "other", "ssid": "Casa", "dbm": -60}), "192.168.1.20")
        self.monitor.refresh_hotspot(0)
        rows = self.monitor.overlay_rows()
        self.assertEqual([row["label"] for row in rows], ["hotspot", "desktop-x"])
        self.assertTrue(rows[1]["child"])

    def test_phone_battery_shows_on_its_client(self):
        self.monitor.store.add(server.validate_reading(
            {"name": "iPhone", "battery": 15}), "192.168.137.250")
        self.monitor.refresh_hotspot(0)
        device = self.monitor.overlay_rows()[1]
        self.assertEqual(device["details"], [{"text": "connected"},
                                             {"text": "15%", "hot": True}])

    def test_iphone_id_does_not_depend_on_who_else_is_connected(self):
        self.tether.reply = REPLY.replace("DESKTOP-X", "iPhone")
        self.monitor.refresh_hotspot(0)
        self.assertEqual(self.monitor.overlay_rows()[1]["id"],
                         "device:iphone dc:21:5c:00:00:01")

    def test_charging_shows_a_bolt(self):
        self.reading(name="DESKTOP-X", battery=15, plugged=True)
        self.monitor.refresh_hotspot(0)
        self.assertEqual(self.monitor.overlay_rows()[1]["details"][-1],
                         {"text": "15% ⚡", "hot": False})

    def test_bad_battery_is_rejected(self):
        for extra in ({"battery": 101}, {"plugged": "sim"}):
            with self.assertRaises(ValueError):
                self.reading(**extra)


class VendorTests(unittest.TestCase):
    def test_lookup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "oui.csv"
            table = vendors.Vendors(path)
            self.assertEqual(table.lookup("dc:21:5c:00:00:01"), "?")
            path.write_text('Registry,Assignment,Organization Name,Address\n'
                            'MA-L,DC215C,"Fabricante, Inc",rua\n', encoding="utf-8")
            self.assertEqual(table.lookup("dc:21:5c:00:00:01"), "Fabricante, Inc")
            self.assertEqual(table.lookup("00:11:22:00:00:01"), "desconhecido")
            self.assertIn("privado", table.lookup("e6:4c:66:00:00:01"))


if __name__ == "__main__":
    unittest.main()

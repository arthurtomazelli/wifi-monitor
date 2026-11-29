import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from wifimon import config as configuration
from wifimon import background, logs, model, notebook, ui
from wifimon.model import Bss, Link, WifiError, role_of
from wifimon.sources import FallbackSource

MAIN_AP, HOT_AP = "aa:bb:cc:00:00:01", "aa:bb:cc:00:00:02"


class FakeSource:
    name = "falsa"
    signal_events = 0

    def __init__(self):
        self.bssid, self.dbm = MAIN_AP, -90
        self.error = None
        self.obey_bssid = True
        self.connects, self.scans = [], 0

    def read(self):
        if self.error:
            raise WifiError(self.error)
        if self.bssid is None:
            return Link("Wi-Fi")
        return Link("Wi-Fi", True, "Casa", self.bssid, 20, self.dbm, 44, "5 GHz", 100, 100)

    def networks(self):
        return [Bss("Casa", MAIN_AP, self.dbm), Bss("Casa", HOT_AP, -50)]

    def request_scan(self):
        self.scans += 1

    def connect(self, profile, ssid, bssid=None):
        self.connects.append(bssid)
        if self.obey_bssid and bssid:
            self.bssid, self.dbm = bssid, -50
        return bool(bssid)


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = FakeSource()
        self.config = configuration.load(self.folder / "none.json")
        self.config["hotspot"]["bssids"] = [HOT_AP]

    def monitor(self, **options):
        monitor = notebook.NotebookMonitor(
            self.config, self.source, self.folder, battery=lambda: False, **options)
        self.addCleanup(logs.close, monitor.log)
        return monitor

    def run_ticks(self, monitor, start, end):
        for now in range(start, end + 1):
            monitor.tick(now)

    def log(self):
        path = self.folder / "notebook.log"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def screen(self, monitor, now=100):
        return "\n".join(ui.plain(monitor.lines(now, 100)))


class MonitorTests(Base):
    def test_read_only_by_default(self):
        self.run_ticks(self.monitor(), 0, 30)
        self.assertEqual((self.source.connects, self.source.scans, self.log()), ([], 0, ""))

    def test_auto_switches_to_the_hotspot_bssid_and_logs(self):
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 5)
        self.assertEqual(self.source.connects, [HOT_AP])
        for part in ("TROCA", f"[{MAIN_AP}]", f"[{HOT_AP}]", "muito fraco", "conectado em"):
            self.assertIn(part, self.log())
        self.assertIn("(hotspot)", self.screen(monitor))

    def test_active_scan_is_rate_limited(self):
        self.source.obey_bssid = False
        self.config["intervals"]["scan_min_s"] = 30
        self.run_ticks(self.monitor(dry_run=True), 0, 29)
        self.assertEqual(self.source.scans, 1)

    def test_dry_run_never_connects(self):
        monitor = self.monitor(auto=True, dry_run=True)
        self.run_ticks(monitor, 0, 30)
        self.assertEqual(self.source.connects, [])
        self.assertIn("DRY-RUN", self.log())
        self.assertIn("trocaria para", self.screen(monitor))

    def test_same_ssid_without_hotspot_bssid_disables_switching(self):
        self.config["hotspot"]["bssids"] = []
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 30)
        self.assertEqual(self.source.connects, [])
        self.assertIn("hotspot.bssids", self.screen(monitor))

    def test_driver_ignoring_bssid_suspends_switching(self):
        self.source.obey_bssid = False
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 200)
        self.assertTrue(monitor.suspended)
        # Duas tentativas por BSSID, cada uma seguida da recuperação por perfil.
        self.assertEqual(self.source.connects, [HOT_AP, None, HOT_AP, None])
        self.assertIn("SUSPENSA", self.screen(monitor))

    def test_driver_ignoring_bssid_with_distinct_ssids_falls_back_to_profile(self):
        self.config["hotspot"].update(ssid="Casa-PC", profile="Casa-PC")
        self.config["hotspot"]["bssids"] = []
        self.source.networks = lambda: [Bss("Casa-PC", HOT_AP, -50)]
        self.source.obey_bssid = False
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 200)
        self.assertFalse(monitor.suspended)
        self.assertIsNone(self.source.connects[-1])
        self.assertIn("usando perfil/SSID", self.screen(monitor))

    def test_missing_profile_is_not_blamed_on_the_driver(self):
        def refuse(profile, ssid, bssid=None):
            raise WifiError("código 87")
        self.source.connect = refuse
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 100)
        self.assertEqual((monitor.bssid_failures, monitor.suspended), (0, False))
        self.assertIn("recusou o perfil", self.screen(monitor))

    def test_connect_error_only_with_bssid_counts_against_the_driver(self):
        connect = self.source.connect

        def refuse_bssid(profile, ssid, bssid=None):
            if bssid:
                raise WifiError("não suportado")
            return connect(profile, ssid)
        self.source.connect = refuse_bssid
        monitor = self.monitor(auto=True)
        self.run_ticks(monitor, 0, 100)
        self.assertTrue(monitor.suspended)

    def test_errors_and_disconnection_are_shown(self):
        monitor = self.monitor(auto=True)
        self.source.error = "nenhum adaptador Wi-Fi encontrado"
        monitor.tick(0)
        self.assertIn("nenhum adaptador", self.screen(monitor))
        self.source.error, self.source.bssid = None, None
        monitor.tick(1)
        self.assertIn("desconectado", self.screen(monitor))

    def test_interval_follows_signal(self):
        monitor = self.monitor()
        self.assertEqual(monitor.tick(0), 1)
        self.source.dbm = -50
        self.assertEqual(monitor.tick(1), 5)

    def test_redraws_only_on_change_and_at_most_twice_a_second(self):
        out = io.StringIO()
        screen = ui.Screen(out, lambda: os.terminal_size((80, 30)))
        self.assertIsNone(screen.show([("a", None)], 0))
        self.assertIsNone(screen.show([("a", None)], 5))
        self.assertEqual(screen.writes, 1)
        self.assertIsNone(screen.show([("b", None)], 6))
        self.assertAlmostEqual(screen.show([("c", None)], 6.2), 0.3)
        self.assertEqual(screen.writes, 2)

    def test_screen_fits_terminal(self):
        monitor = self.monitor()
        self.run_ticks(monitor, 0, 100)
        frame = ui.format_screen(monitor.lines(100, 40), 40, 12, use_color=False)
        self.assertLessEqual(frame.count("\n"), 11)
        for line in frame.removeprefix("\x1b[H").split("\n")[:-1]:
            self.assertLess(len(line.removesuffix("\x1b[K")), 40, line)

    def test_history_holds_last_value(self):
        history = ui.History(seconds=10, hold_s=3)
        history.add(0, -50)
        history.add(5, -70)
        self.assertEqual(history.columns(9),
                         [-50, -50, -50, -50, None, -70, -70, -70, -70, None])


class ModelTests(unittest.TestCase):
    def test_roles_with_same_ssid(self):
        config = copy.deepcopy(configuration.DEFAULTS)
        config["hotspot"]["bssids"] = [HOT_AP]
        self.assertEqual(role_of(config, "Casa", HOT_AP), "hotspot")
        self.assertEqual(role_of(config, "Casa", MAIN_AP), "main")
        self.assertIsNone(role_of(config, "Vizinho", MAIN_AP))

    def test_channel_and_band(self):
        cases = {2412000: (1, "2.4 GHz"), 2484000: (14, "2.4 GHz"),
                 5805000: (161, "5 GHz"), 5955000: (1, "6 GHz")}
        for khz, expected in cases.items():
            self.assertEqual((model.channel_from_khz(khz), model.band_from_khz(khz)),
                             expected)


class FallbackTests(unittest.TestCase):
    def test_uses_emergency_source_and_returns_later(self):
        primary, fallback, now = FakeSource(), FakeSource(), [0]
        fallback.name = "netsh"
        source = FallbackSource(primary, fallback, clock=lambda: now[0])
        primary.error = "falha"
        self.assertTrue(source.read().connected)
        self.assertEqual(source.name, "netsh")
        primary.error = None
        now[0] = 61
        source.read()
        self.assertEqual(source.name, "falsa")

    def test_both_failing_reports_both(self):
        primary, fallback = FakeSource(), FakeSource()
        primary.error, fallback.error = "api ruim", "netsh ruim"
        with self.assertRaisesRegex(WifiError, "netsh ruim.*api ruim"):
            FallbackSource(primary, fallback).read()


class ConfigTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(text, encoding="utf-8-sig")
            return configuration.load(path)

    def test_partial_file_keeps_defaults(self):
        config = self.load(json.dumps(
            {"main": {"ssid": "Sala"}, "hotspot": {"bssids": ["AA-BB-CC-00-00-02"]}}))
        self.assertEqual(config["main"]["profile"], "Casa")
        self.assertEqual(config["hotspot"]["bssids"], [HOT_AP])
        self.assertTrue(config["device_name"])
        self.assertEqual(configuration.DEFAULTS["main"]["ssid"], "Casa")

    def test_shipped_file_is_valid(self):
        configuration.load(Path(__file__).parent.parent / "config.json")

    def test_invalid_files(self):
        for text in ("{", "[]", '{"limit": {}}', '{"server": {"port": "80"}}',
                     '{"server": {"port": 0}}', '{"limits": {"weak_dbm": -90}}',
                     '{"timings": {"weak_s": -1}}', '{"intervals": {"scan_min_s": 1}}',
                     '{"hotspot": {"bssids": ["x"]}}'):
            with self.subTest(text), self.assertRaises(configuration.ConfigError):
                self.load(text)


class BackgroundTests(unittest.TestCase):
    def test_finds_only_this_app_while_monitoring(self):
        app = Path("C:/x/app.py")
        self.assertTrue(background.is_monitor(
            ["pythonw.exe", "C:\\x\\app.py", "--modo", "hotspot"], app))
        for cmdline in (None, [], ["python", "C:\\x\\app.py", "--parar"],
                        ["python", "C:\\outro\\app.py", "--modo", "hotspot"]):
            self.assertFalse(background.is_monitor(cmdline, app))

    def test_second_instance_is_refused(self):
        name = f"teste-{os.getpid()}"
        self.assertIsNotNone(background.claim(name))
        self.assertIsNone(background.claim(name))


class ConsoleTests(unittest.TestCase):
    def test_quick_edit_is_turned_off_and_other_flags_kept(self):
        mode = ui.without_quick_edit(0x0001 | 0x0002 | 0x0040)
        self.assertEqual(mode, 0x0001 | 0x0002 | 0x0080)


if __name__ == "__main__":
    unittest.main()

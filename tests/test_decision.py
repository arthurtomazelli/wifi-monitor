import unittest

from wifimon.config import DEFAULTS
from wifimon.decision import HOTSPOT, MAIN, Candidate, Decider, poll_interval

LABELS = {MAIN: "rede principal", HOTSPOT: "hotspot"}


class Base(unittest.TestCase):
    def setUp(self):
        self.decider = Decider(LABELS)
        self.visible = {MAIN: Candidate(-50, "m"), HOTSPOT: Candidate(-55, "h")}
        self.scans = 0

    def scan(self):
        self.scans += 1
        return self.visible

    def feed(self, start, end, role, dbm):
        """Uma leitura por segundo; devolve (instante, resultado) da 1ª troca."""
        result = None
        for now in range(start, end + 1):
            result = self.decider.update(now, role, dbm, self.scan)
            if result.switch_to:
                return now, result
        return None, result


class LeaveMainTests(Base):
    def test_very_weak_switches_after_3s(self):
        when, result = self.feed(0, 20, MAIN, -85)
        self.assertEqual((when, result.switch_to, result.target.bssid), (3, HOTSPOT, "h"))
        self.assertIn("muito fraco", result.reason)

    def test_weak_switches_after_8s(self):
        self.assertEqual(self.feed(0, 20, MAIN, -77)[0], 8)

    def test_boundaries(self):
        # -75 e -80 são "fraco"; "muito fraco" é só pior que -80.
        for dbm in (-75, -80):
            self.setUp()
            self.assertEqual(self.feed(0, 20, MAIN, dbm)[0], 8, dbm)
        self.setUp()
        self.assertIsNone(self.feed(0, 60, MAIN, -74.5)[0])
        self.assertEqual(self.scans, 0)

    def test_recovery_restarts_the_count(self):
        self.feed(0, 7, MAIN, -77)
        self.feed(8, 8, MAIN, -60)
        self.assertEqual(self.feed(9, 30, MAIN, -77)[0], 17)

    def test_very_weak_time_must_be_consecutive(self):
        self.feed(0, 2, MAIN, -85)
        self.feed(3, 3, MAIN, -78)
        # "Muito fraco" recomeça em 4 (vence em 7); "fraco" segue contando desde 0.
        self.assertEqual(self.feed(4, 30, MAIN, -85)[0], 7)

    def test_gap_in_readings_restarts_the_count(self):
        self.feed(0, 2, MAIN, -85)
        self.assertEqual(self.feed(100, 130, MAIN, -85)[0], 103)

    def test_disconnection_restarts_the_count(self):
        self.feed(0, 2, MAIN, -85)
        self.feed(3, 3, None, None)
        self.assertEqual(self.feed(4, 30, MAIN, -85)[0], 7)

    def test_other_network_is_ignored(self):
        self.assertIsNone(self.feed(0, 60, None, -90)[0])
        self.assertEqual(self.scans, 0)

    def test_active_scan_only_when_weak(self):
        self.assertFalse(self.decider.update(0, MAIN, -60, self.scan).want_scan)
        self.assertTrue(self.decider.update(1, MAIN, -78, self.scan).want_scan)
        self.assertFalse(self.decider.update(2, HOTSPOT, -50, self.scan).want_scan)


class TargetTests(Base):
    def assert_blocked(self, expected):
        when, result = self.feed(0, 30, MAIN, -85)
        self.assertIsNone(when)
        self.assertIn(expected, result.warning)

    def test_target_not_visible(self):
        self.visible = {MAIN: Candidate(-85)}
        self.assert_blocked("não está visível")

    def test_target_not_better(self):
        for dbm in (-90, -85):
            self.setUp()
            self.visible = {HOTSPOT: Candidate(dbm)}
            self.assert_blocked("não está melhor")

    def test_scan_failure(self):
        self.visible = None
        self.assert_blocked("não foi possível listar")

    def test_checks_are_spaced_and_target_can_reappear(self):
        self.visible = {}
        self.feed(0, 12, MAIN, -85)
        self.assertEqual(self.scans, 5)  # em 3, 5, 7, 9 e 11
        self.visible = {HOTSPOT: Candidate(-55)}
        self.assertEqual(self.feed(13, 30, MAIN, -85)[0], 13)

    def test_warning_clears_when_signal_recovers(self):
        self.visible = {}
        self.feed(0, 10, MAIN, -85)
        self.assertEqual(self.feed(11, 11, MAIN, -50)[1].warning, "")


class ReturnTests(Base):
    def test_returns_after_30s_of_good_main(self):
        when, result = self.feed(0, 60, HOTSPOT, -70)
        self.assertEqual((when, result.switch_to, result.target.bssid), (30, MAIN, "m"))

    def test_main_must_be_strictly_better_than_threshold(self):
        self.visible = {MAIN: Candidate(-65)}
        self.assertIsNone(self.feed(0, 90, HOTSPOT, -70)[0])

    def test_dip_restarts_the_30s(self):
        self.feed(0, 19, HOTSPOT, -70)
        self.visible = {MAIN: Candidate(-70)}
        self.feed(20, 21, HOTSPOT, -70)
        self.visible = {MAIN: Candidate(-50)}
        self.assertEqual(self.feed(22, 90, HOTSPOT, -70)[0], 52)

    def test_does_not_return_if_hotspot_is_better(self):
        when, result = self.feed(0, 60, HOTSPOT, -40)
        self.assertIsNone(when)
        self.assertIn("não está melhor", result.warning)

    def test_needs_the_margin_over_the_hotspot(self):
        self.visible = {MAIN: Candidate(-61)}
        when, result = self.feed(0, 60, HOTSPOT, -68)  # só 7 dB melhor
        self.assertIsNone(when)
        self.assertIn("margem de 8 dB", result.warning)
        self.assertEqual(self.feed(61, 70, HOTSPOT, -69)[1].switch_to, MAIN)

    def test_zero_margin_still_requires_a_better_main(self):
        self.decider.limits.return_margin_db = 0
        self.visible = {MAIN: Candidate(-60)}
        self.assertIsNone(self.feed(0, 40, HOTSPOT, -60)[0])
        self.assertEqual(self.feed(41, 45, HOTSPOT, -61)[1].switch_to, MAIN)

    def test_weak_hotspot_still_requires_good_main(self):
        self.visible = {MAIN: Candidate(-70)}
        when, result = self.feed(0, 90, HOTSPOT, -90)
        self.assertIsNone(when)
        self.assertIn("hotspot fraco", result.warning)


class CooldownTests(Base):
    def test_no_decision_for_20s_after_switch(self):
        self.assertEqual(self.feed(0, 10, MAIN, -85)[0], 3)
        self.decider.switched(3)
        # Espera até 23 e então conta os 3s de novo.
        self.assertEqual(self.feed(4, 60, MAIN, -85)[0], 26)

    def test_cooldown_also_delays_the_return(self):
        self.decider.switched(0)
        self.assertEqual(self.feed(1, 90, HOTSPOT, -70)[0], 50)


class PollIntervalTests(unittest.TestCase):
    def test_adaptive_by_signal(self):
        intervals = DEFAULTS["intervals"]
        self.assertEqual(
            [poll_interval(v, intervals) for v in (-50, -64.9, -65, -75, -76, None)],
            [5, 5, 2, 2, 1, 2])

    def test_battery_reduces_frequency(self):
        intervals = DEFAULTS["intervals"]
        self.assertEqual(poll_interval(-50, intervals, on_battery=True), 10)
        self.assertEqual(poll_interval(-90, intervals, on_battery=True), 2)


if __name__ == "__main__":
    unittest.main()

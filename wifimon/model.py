"""Dados lidos do Wi-Fi e a classificação das redes da casa."""

from dataclasses import dataclass

from .decision import HOTSPOT, MAIN, Candidate


class WifiError(Exception):
    pass


@dataclass
class Link:
    interface: str
    connected: bool = False
    ssid: str = None
    bssid: str = None
    signal: int = None       # %
    dbm: float = None
    channel: int = None
    band: str = None
    rx_mbps: float = None
    tx_mbps: float = None
    phy: str = None


@dataclass
class Bss:
    ssid: str
    bssid: str
    dbm: float
    channel: int = None


def role_of(config, ssid, bssid):
    """"main", "hotspot" ou None.

    Com o mesmo SSID nas duas redes, só o BSSID do hotspot as distingue.
    """
    hotspot, main = config["hotspot"], config["main"]
    same_ssid = hotspot["ssid"] == main["ssid"]
    if ssid == hotspot["ssid"]:
        if bssid in hotspot["bssids"] or (not same_ssid and not hotspot["bssids"]):
            return HOTSPOT
    if ssid == main["ssid"]:
        if same_ssid and not hotspot["bssids"]:
            return None
        if not main["bssids"] or bssid in main["bssids"]:
            return MAIN
    return None


def best_by_role(config, networks):
    best = {}
    for bss in networks:
        role = role_of(config, bss.ssid, bss.bssid)
        if role and (role not in best or bss.dbm > best[role].dbm):
            best[role] = Candidate(bss.dbm, bss.bssid)
    return best


def channel_from_khz(khz):
    mhz = khz // 1000
    if mhz == 2484:
        return 14
    if 2412 <= mhz <= 2472:
        return (mhz - 2407) // 5
    if mhz == 5935:
        return 2
    if 5955 <= mhz <= 7115:
        return (mhz - 5950) // 5
    if 5000 <= mhz < 5935:
        return (mhz - 5000) // 5
    return None


def band_from_khz(khz):
    mhz = khz // 1000
    if 2400 <= mhz < 2500:
        return "2.4 GHz"
    if 4900 <= mhz < 5925:
        return "5 GHz"
    if 5925 <= mhz <= 7125:
        return "6 GHz"
    return None

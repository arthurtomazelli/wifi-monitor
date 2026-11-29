"""Origem das leituras: WlanAPI, com netsh só como emergência."""

import time

from . import netsh
from .model import Bss, Link, WifiError
from .wlanapi import WlanSource

RETRY_PRIMARY_S = 60


class NetshSource:
    name = "netsh (emergência)"
    signal_events = 0

    def __init__(self):
        self.interface = None

    def read(self):
        try:
            interfaces = netsh.read_interfaces()
        except netsh.NetshError as error:
            raise WifiError(str(error)) from None
        chosen = next((i for i in interfaces if i.connected), interfaces[0])
        self.interface = chosen.name if len(interfaces) > 1 else None
        if not chosen.connected:
            return Link(chosen.name)
        return Link(chosen.name, True, chosen.ssid, chosen.bssid, chosen.signal,
                    chosen.dbm, chosen.channel, chosen.band, chosen.rx_mbps,
                    chosen.tx_mbps)

    def networks(self):
        try:
            found = netsh.scan_networks()
        except netsh.NetshError as error:
            raise WifiError(str(error)) from None
        return [Bss(n.ssid, n.bssid, netsh.signal_to_dbm(n.signal), n.channel)
                for n in found]

    def request_scan(self):
        pass  # o netsh não sabe forçar busca

    def connect(self, profile, ssid, bssid=None):
        try:
            netsh.connect(profile, ssid, self.interface)
        except netsh.NetshError as error:
            raise WifiError(str(error)) from None
        return False  # o netsh não aceita BSSID

    def subscribe(self, on_event):
        pass

    def close(self):
        pass


class FallbackSource:
    """Usa a WlanAPI; se falhar, usa o netsh e tenta a WlanAPI de novo depois."""

    def __init__(self, primary=None, fallback=None, clock=time.monotonic):
        self.clock = clock
        self.fallback = fallback or NetshSource()
        self.primary_error = ""
        self._retry_at = 0
        try:
            self.primary = primary or WlanSource()
        except WifiError as error:
            self.primary = None
            self.primary_error = str(error)
        self.name = self.primary.name if self.primary else self.fallback.name

    @property
    def signal_events(self):
        return getattr(self.primary, "signal_events", 0)

    def _do(self, method, *args):
        if self.primary and self.clock() >= self._retry_at:
            try:
                result = getattr(self.primary, method)(*args)
                self.name, self.primary_error = self.primary.name, ""
                return result
            except (WifiError, OSError) as error:
                self.primary_error = str(error)
                self._retry_at = self.clock() + RETRY_PRIMARY_S
        self.name = self.fallback.name
        try:
            return getattr(self.fallback, method)(*args)
        except WifiError as error:
            detail = f" (WlanAPI: {self.primary_error})" if self.primary_error else ""
            raise WifiError(f"{error}{detail}") from None

    def read(self):
        return self._do("read")

    def networks(self):
        return self._do("networks")

    def request_scan(self):
        return self._do("request_scan")

    def connect(self, profile, ssid, bssid=None):
        return self._do("connect", profile, ssid, bssid)

    def subscribe(self, on_event):
        if self.primary:
            try:
                self.primary.subscribe(on_event)
            except (WifiError, OSError) as error:
                self.primary_error = str(error)

    def close(self):
        if self.primary:
            self.primary.close()

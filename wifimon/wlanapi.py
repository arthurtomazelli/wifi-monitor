"""WlanAPI nativa (wlanapi.dll) via ctypes: leitura, eventos, busca e conexão."""

import ctypes as c
import time
from ctypes import wintypes as w

from .model import Bss, Link, WifiError, band_from_khz, channel_from_khz

ERROR_ACCESS_DENIED = 5
ERROR_INVALID_STATE = 5023

OPCODE_CURRENT_CONNECTION = 7
OPCODE_CHANNEL = 8
OPCODE_RSSI = 0x10000102

SOURCE_ACM, SOURCE_MSM = 0x08, 0x10
# Só eventos que mudam o que a tela mostra (listas de busca são ignoradas).
WAKE_EVENTS = {
    SOURCE_ACM: {10, 11, 21},        # conexão concluída, falhou, desconectado
    SOURCE_MSM: {4, 6, 8, 10},       # conectado, fim de roaming, sinal, desconectado
}
SIGNAL_QUALITY_CHANGE = (SOURCE_MSM, 8)

PHY_NAMES = {4: "802.11a", 5: "802.11b", 6: "802.11g", 7: "802.11n",
             8: "802.11ac", 10: "802.11ax", 11: "802.11be"}

BSS_MAX_AGE_S = 150  # o Windows busca por conta própria a cada ~60 s
FILETIME_EPOCH_OFFSET = 11644473600


class GUID(c.Structure):
    _fields_ = [("d1", w.DWORD), ("d2", w.WORD), ("d3", w.WORD),
                ("d4", c.c_ubyte * 8)]


class InterfaceInfo(c.Structure):
    _fields_ = [("guid", GUID), ("description", c.c_wchar * 256), ("state", c.c_int)]


class Ssid(c.Structure):
    _fields_ = [("length", w.ULONG), ("data", c.c_ubyte * 32)]

    def text(self):
        return bytes(self.data[:min(self.length, 32)]).decode("utf-8", "replace")


class AssociationAttributes(c.Structure):
    _fields_ = [("ssid", Ssid), ("bss_type", c.c_int), ("bssid", c.c_ubyte * 6),
                ("phy_type", c.c_int), ("phy_index", w.ULONG),
                ("quality", w.ULONG), ("rx_rate", w.ULONG), ("tx_rate", w.ULONG)]


class SecurityAttributes(c.Structure):
    _fields_ = [("enabled", w.BOOL), ("onex", w.BOOL), ("auth", c.c_int),
                ("cipher", c.c_int)]


class ConnectionAttributes(c.Structure):
    _fields_ = [("state", c.c_int), ("mode", c.c_int), ("profile", c.c_wchar * 256),
                ("association", AssociationAttributes),
                ("security", SecurityAttributes)]


class RateSet(c.Structure):
    _fields_ = [("length", w.ULONG), ("rates", w.USHORT * 126)]


class BssEntry(c.Structure):
    _fields_ = [("ssid", Ssid), ("phy_id", w.ULONG), ("bssid", c.c_ubyte * 6),
                ("bss_type", c.c_int), ("phy_type", c.c_int), ("rssi", w.LONG),
                ("quality", w.ULONG), ("in_reg_domain", c.c_ubyte),
                ("beacon_period", w.USHORT), ("timestamp", c.c_ulonglong),
                ("host_timestamp", c.c_ulonglong), ("capability", w.USHORT),
                ("center_khz", w.ULONG), ("rate_set", RateSet),
                ("ie_offset", w.ULONG), ("ie_size", w.ULONG)]


class NotificationData(c.Structure):
    _fields_ = [("source", w.DWORD), ("code", w.DWORD), ("guid", GUID),
                ("size", w.DWORD), ("data", c.c_void_p)]


class BssidList(c.Structure):
    _fields_ = [("type", c.c_ubyte), ("revision", c.c_ubyte), ("size", w.USHORT),
                ("entries", w.ULONG), ("total", w.ULONG),
                ("bssids", (c.c_ubyte * 6) * 1)]


class ConnectionParameters(c.Structure):
    _fields_ = [("mode", c.c_int), ("profile", w.LPCWSTR),
                ("ssid", c.POINTER(Ssid)), ("bssid_list", c.POINTER(BssidList)),
                ("bss_type", c.c_int), ("flags", w.DWORD)]


def mac_text(raw):
    return ":".join(f"{b:02x}" for b in raw)


def bssid_list(bssid):
    result = BssidList(type=0x80, revision=1, size=c.sizeof(BssidList),
                       entries=1, total=1)
    result.bssids[0][:] = bytes.fromhex(bssid.replace(":", ""))
    return result


class WlanError(WifiError):
    def __init__(self, call, code):
        self.code = code
        if code == ERROR_ACCESS_DENIED:
            text = (f"{call}: acesso negado. No Windows 11, ligue a permissão de "
                    "localização (Privacidade e segurança > Localização)")
        else:
            text = f"{call} falhou (código {code}: {c.FormatError(code).strip()})"
        super().__init__(text)


class WlanSource:
    name = "WlanAPI"

    def __init__(self):
        try:
            self.api = c.WinDLL("wlanapi")
        except (OSError, AttributeError) as error:
            raise WifiError(f"wlanapi.dll indisponível: {error}") from None
        self.api.WlanFreeMemory.argtypes = [c.c_void_p]
        self.api.WlanFreeMemory.restype = None
        self.handle = None
        self.guid = None
        self.interface = None
        self._callback = None
        self._on_event = None
        self._band_cache = {}
        self.signal_events = 0

    # --- sessão ------------------------------------------------------------

    def _call(self, name, *args):
        code = getattr(self.api, name)(*args)
        if code:
            if code not in (ERROR_INVALID_STATE, ERROR_ACCESS_DENIED):
                self.close()  # serviço reiniciado etc.: reabre na próxima
            raise WlanError(name, code)

    def _open(self):
        if self.handle is None:
            handle, version = w.HANDLE(), w.DWORD()
            code = self.api.WlanOpenHandle(2, None, c.byref(version), c.byref(handle))
            if code:
                raise WlanError("WlanOpenHandle", code)
            self.handle = handle
            if self._on_event:
                self._register()

    def close(self):
        if self.handle is not None:
            self.api.WlanCloseHandle(self.handle, None)  # remove o aviso também
            self.handle = None

    def _select_interface(self):
        self._open()
        pointer = c.c_void_p()
        self._call("WlanEnumInterfaces", self.handle, None, c.byref(pointer))
        try:
            count = w.DWORD.from_address(pointer.value).value
            if not count:
                raise WifiError("nenhum adaptador Wi-Fi encontrado")
            entries = (InterfaceInfo * count).from_address(pointer.value + 8)
            chosen = next((e for e in entries if e.state == 1), entries[0])
            self.guid = GUID.from_buffer_copy(chosen.guid)
            self.interface = chosen.description
        finally:
            self.api.WlanFreeMemory(pointer)

    def _query(self, opcode, ctype):
        size, data = w.DWORD(), c.c_void_p()
        self._call("WlanQueryInterface", self.handle, c.byref(self.guid),
                   w.DWORD(opcode), None, c.byref(size), c.byref(data), None)
        try:
            if size.value < c.sizeof(ctype):
                raise WifiError("resposta curta da WlanAPI")
            return ctype.from_buffer_copy(c.string_at(data, c.sizeof(ctype)))
        finally:
            self.api.WlanFreeMemory(data)

    # --- eventos -----------------------------------------------------------

    def subscribe(self, on_event):
        """Chama on_event() quando a conexão ou o sinal mudar."""
        self._on_event = on_event
        if self.handle is None:
            self._open()
        else:
            self._register()

    def _register(self):
        def callback(pointer, _context):
            data = pointer.contents
            if data.code in WAKE_EVENTS.get(data.source, ()):
                if (data.source, data.code) == SIGNAL_QUALITY_CHANGE:
                    self.signal_events += 1
                self._on_event()

        callback_type = c.WINFUNCTYPE(None, c.POINTER(NotificationData), c.c_void_p)
        self._callback = callback_type(callback)
        previous = w.DWORD()
        code = self.api.WlanRegisterNotification(
            self.handle, SOURCE_ACM | SOURCE_MSM, False, self._callback,
            None, None, c.byref(previous))
        if code:  # sem eventos, a consulta adaptativa continua funcionando
            self._callback = None

    # --- leitura -----------------------------------------------------------

    def read(self):
        self._select_interface()
        link = Link(self.interface)
        try:
            attributes = self._query(OPCODE_CURRENT_CONNECTION, ConnectionAttributes)
        except WlanError as error:
            if error.code == ERROR_INVALID_STATE:
                return link  # desconectado
            raise
        if attributes.state != 1:
            return link
        association = attributes.association
        link.connected = True
        link.ssid = association.ssid.text()
        link.bssid = mac_text(association.bssid)
        link.signal = int(association.quality)
        link.rx_mbps = association.rx_rate / 1000
        link.tx_mbps = association.tx_rate / 1000
        link.phy = PHY_NAMES.get(association.phy_type)
        try:
            rssi = self._query(OPCODE_RSSI, w.LONG).value
        except WifiError:
            rssi = 0
        link.dbm = rssi if -120 <= rssi < 0 else link.signal / 2 - 100
        try:
            link.channel = self._query(OPCODE_CHANNEL, w.ULONG).value
        except WifiError:
            pass
        link.band = self._band(link.bssid)
        return link

    def _band(self, bssid):
        if bssid not in self._band_cache:
            try:
                for entry in self._entries():
                    self._band_cache[mac_text(entry.bssid)] = \
                        band_from_khz(entry.center_khz)
            except WifiError:
                return None
        return self._band_cache.get(bssid)

    def _entries(self):
        pointer = c.c_void_p()
        self._call("WlanGetNetworkBssList", self.handle, c.byref(self.guid), None,
                   3, False, None, c.byref(pointer))
        try:
            count = w.DWORD.from_address(pointer.value + 4).value
            raw = c.string_at(pointer.value + 8, count * c.sizeof(BssEntry))
            return list((BssEntry * count).from_buffer_copy(raw))
        finally:
            self.api.WlanFreeMemory(pointer)

    def networks(self):
        """Lista em cache do driver; não força busca."""
        self._select_interface()
        now = (time.time() + FILETIME_EPOCH_OFFSET) * 1e7
        result = []
        for entry in self._entries():
            seen = entry.host_timestamp
            if seen and now - seen > BSS_MAX_AGE_S * 1e7:
                continue
            result.append(Bss(entry.ssid.text(), mac_text(entry.bssid), entry.rssi,
                              channel_from_khz(entry.center_khz)))
        return result

    # --- ações -------------------------------------------------------------

    def request_scan(self):
        self._select_interface()
        self._call("WlanScan", self.handle, c.byref(self.guid), None, None, None)

    def connect(self, profile, ssid, bssid=None):
        """Pede a conexão. Devolve True se o BSSID foi indicado ao driver."""
        self._select_interface()
        desired = bssid_list(bssid) if bssid else None
        parameters = ConnectionParameters(
            mode=0,  # wlan_connection_mode_profile
            profile=profile,
            bss_type=1,  # infraestrutura
            flags=0)
        if desired:
            parameters.bssid_list = c.pointer(desired)
        self._call("WlanConnect", self.handle, c.byref(self.guid),
                   c.byref(parameters), None)
        return bool(desired)

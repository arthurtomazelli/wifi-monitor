"""Chamadas nativas do Windows: energia, prioridade, ICMP, rotas, ARP."""

import ctypes as c
import socket
import struct
from ctypes import wintypes as w
from uuid import UUID

import psutil


class PowerStatus(c.Structure):
    _fields_ = [("ac_line", c.c_ubyte), ("battery_flag", c.c_ubyte),
                ("percent", c.c_ubyte), ("saver", c.c_ubyte),
                ("life", w.DWORD), ("full_life", w.DWORD)]


def on_battery():
    status = PowerStatus()
    if not c.windll.kernel32.GetSystemPowerStatus(c.byref(status)):
        return False
    return status.ac_line == 0


def battery_status():
    """(porcentagem, ligado na tomada), ou (None, None) sem bateria."""
    battery = psutil.sensors_battery()
    if battery is None:
        return None, None
    return round(battery.percent), battery.power_plugged


def lower_priority():
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)


def process_cpu_seconds(handle):
    times = [w.FILETIME() for _ in range(4)]
    kernel32 = c.WinDLL("kernel32")
    kernel32.GetProcessTimes.argtypes = [w.HANDLE] + [c.POINTER(w.FILETIME)] * 4
    if not kernel32.GetProcessTimes(handle, *[c.byref(t) for t in times]):
        return 0.0
    kernel, user = times[2], times[3]
    return sum((t.dwHighDateTime << 32 | t.dwLowDateTime) for t in (kernel, user)) / 1e7


# --- rede -------------------------------------------------------------------

class IpOptions(c.Structure):
    _fields_ = [("ttl", c.c_ubyte), ("tos", c.c_ubyte), ("flags", c.c_ubyte),
                ("size", c.c_ubyte), ("data", c.c_void_p)]


class EchoReply(c.Structure):
    _fields_ = [("address", w.ULONG), ("status", w.ULONG), ("rtt", w.ULONG),
                ("data_size", w.USHORT), ("reserved", w.USHORT),
                ("data", c.c_void_p), ("options", IpOptions)]


def _address(host):
    return struct.unpack("<I", socket.inet_aton(socket.gethostbyname(host)))[0]


def ping(host, timeout_ms=1000):
    """Latência em ms por ICMP nativo, ou None se não houver resposta."""
    api = c.WinDLL("iphlpapi")
    api.IcmpCreateFile.restype = w.HANDLE
    api.IcmpCloseHandle.argtypes = [w.HANDLE]
    api.IcmpSendEcho.argtypes = [w.HANDLE, w.ULONG, c.c_void_p, w.WORD, c.c_void_p,
                                 c.c_void_p, w.DWORD, w.DWORD]
    try:
        address = _address(host)
    except OSError:
        return None
    handle = api.IcmpCreateFile()
    if handle in (None, w.HANDLE(-1).value):
        return None
    try:
        payload = b"wifimon" * 4
        reply = c.create_string_buffer(c.sizeof(EchoReply) + len(payload) + 8)
        count = api.IcmpSendEcho(handle, address, payload, len(payload), None,
                                 reply, len(reply), timeout_ms)
        if not count:
            return None
        parsed = EchoReply.from_buffer_copy(reply)
        return parsed.rtt if parsed.status == 0 else None
    finally:
        api.IcmpCloseHandle(handle)


class ForwardRow(c.Structure):
    _fields_ = [(name, w.DWORD) for name in (
        "dest", "mask", "policy", "next_hop", "if_index", "type", "proto", "age",
        "next_hop_as", "m1", "m2", "m3", "m4", "m5")]


def default_gateway(toward="1.1.1.1"):
    row = ForwardRow()
    try:
        address = _address(toward)
    except OSError:
        return None
    if c.windll.iphlpapi.GetBestRoute(w.ULONG(address), 0, c.byref(row)):
        return None
    if not row.next_hop:
        return None
    return socket.inet_ntoa(struct.pack("<I", row.next_hop))


def local_address(toward="1.1.1.1"):
    """IP usado para sair à internet. Um connect UDP não envia pacotes."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect((toward, 53))
        except OSError:
            return None
        return sock.getsockname()[0]


class ArpRow(c.Structure):
    _fields_ = [("index", w.DWORD), ("length", w.DWORD), ("mac", c.c_ubyte * 8),
                ("address", w.DWORD), ("type", w.DWORD)]


def arp_table():
    """[(ip, mac)] da tabela ARP IPv4."""
    api = c.windll.iphlpapi
    size = w.ULONG(0)
    api.GetIpNetTable(None, c.byref(size), False)
    if not size.value:
        return []
    buffer = c.create_string_buffer(size.value)
    if api.GetIpNetTable(buffer, c.byref(size), False):
        return []
    count = w.DWORD.from_buffer(buffer).value
    rows = (ArpRow * count).from_buffer(buffer, c.sizeof(w.DWORD))
    return [(socket.inet_ntoa(struct.pack("<I", r.address)),
             ":".join(f"{b:02x}" for b in r.mac[:6]))
            for r in rows if r.length == 6]


# --- energia e hotspot ------------------------------------------------------

SLEEP_GROUP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
STANDBY_IDLE = "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
HIBERNATE_IDLE = "9d7815a6-7ee4-497e-8888-515a05f02364"
WIRELESS_GROUP = "19cbb8fa-5279-450e-9fac-8a3d5fedd0c1"
WIRELESS_SAVING = "12bbebe6-58d6-4636-95bb-3217ef867c1a"


def _guid(text):
    return (c.c_ubyte * 16).from_buffer_copy(UUID(text).bytes_le)


def power_setting(group, setting, battery=False):
    """Valor do plano de energia ativo, ou None."""
    api = c.WinDLL("powrprof")
    scheme = c.c_void_p()
    if api.PowerGetActiveScheme(None, c.byref(scheme)):
        return None
    try:
        read = api.PowerReadDCValueIndex if battery else api.PowerReadACValueIndex
        value = w.DWORD()
        if read(None, scheme, _guid(group), _guid(setting), c.byref(value)):
            return None
        return value.value
    finally:
        kernel32 = c.WinDLL("kernel32")
        kernel32.LocalFree.argtypes = [c.c_void_p]
        kernel32.LocalFree(scheme)


def hotspot_auto_off():
    """True se o Windows desliga o hotspot quando não há aparelhos."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Services\icssvc\Settings") as key:
            return winreg.QueryValueEx(key, "PeerlessTimeoutEnabled")[0] == 1
    except OSError:
        return None


def power_warnings(battery=False):
    warnings = []
    for setting, name in ((STANDBY_IDLE, "suspender"), (HIBERNATE_IDLE, "hibernar")):
        seconds = power_setting(SLEEP_GROUP, setting, battery)
        if seconds:
            warnings.append(f"o PC está configurado para {name} após "
                            f"{seconds // 60} min; isso derruba o hotspot")
    if power_setting(WIRELESS_GROUP, WIRELESS_SAVING, battery):
        warnings.append("o Wi-Fi deste PC está em economia de energia "
                        "(Opções de energia > Adaptador sem fio)")
    if hotspot_auto_off():
        warnings.append("o hotspot está configurado para desligar sozinho sem aparelhos")
    return warnings

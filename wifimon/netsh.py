"""Leitura e interpretação do `netsh wlan`, sem depender do idioma do Windows.

Os rótulos mudam conforme o idioma, então os campos são identificados pelo
formato do valor (GUID, MAC, %, número, GHz) e pela posição.
"""

import re
import subprocess
from dataclasses import dataclass

GUID_RE = re.compile(r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", re.I)
MAC_RE = re.compile(r"^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$", re.I)
PERCENT_RE = re.compile(r"^(\d{1,3})\s*%$")
INTEGER_RE = re.compile(r"^\d{1,3}$")
NUMBER_RE = re.compile(r"^\d+([.,]\d+)?$")
BAND_RE = re.compile(r"^\d+([.,]\d+)?\s*GHz$", re.I)
NUMBERED_LABEL_RE = re.compile(r"\s\d+$")

NETSH_TIMEOUT = 10


class NetshError(Exception):
    pass


@dataclass
class Interface:
    name: str
    ssid: str = None
    bssid: str = None
    channel: int = None
    band: str = None
    signal: int = None
    rx_mbps: float = None
    tx_mbps: float = None

    @property
    def connected(self):
        return self.ssid is not None and self.signal is not None

    @property
    def dbm(self):
        return None if self.signal is None else signal_to_dbm(self.signal)


@dataclass
class Network:
    ssid: str
    bssid: str
    signal: int
    channel: int = None


def signal_to_dbm(percent):
    return percent / 2 - 100


def band_from_channel(channel):
    # Os canais de 6 GHz repetem a numeração; só o campo "Band" os distingue.
    if channel is None:
        return None
    return "2.4 GHz" if channel <= 14 else "5 GHz"


def fix_ssid(text):
    """Desfaz a dupla codificação que o netsh aplica a SSIDs com acento."""
    try:
        return text.encode("cp1252").decode("utf-8")
    except UnicodeError:
        return text


def _split(line):
    label, sep, value = line.partition(":")
    return (label.strip(), value.strip()) if sep else None


def _first(values, pattern, start=0):
    for index in range(start, len(values)):
        if pattern.match(values[index]):
            return index
    return None


def parse_interfaces(text):
    """Devolve uma Interface por adaptador. Lista vazia = nenhum adaptador."""
    fields = [f for f in map(_split, text.splitlines()) if f]
    values = [value for _, value in fields]
    guids = [i for i, value in enumerate(values) if GUID_RE.match(value)]
    # Cada bloco é: nome, descrição, GUID, endereço físico, ...
    starts = [max(i - 2, 0) for i in guids]
    ends = starts[1:] + [len(values)]
    return [_parse_block(values[start:end]) for start, end in zip(starts, ends)]


def _parse_block(values):
    iface = Interface(name=values[0])
    macs = [i for i, value in enumerate(values) if MAC_RE.match(value)]
    if len(macs) < 2:  # só o MAC do adaptador: desconectado
        return iface

    at = macs[1]
    iface.bssid = values[at].lower()
    iface.ssid = fix_ssid(values[at - 1])
    rest = values[at + 1:]

    signal = _first(rest, PERCENT_RE)
    if signal is not None:
        iface.signal = int(PERCENT_RE.match(rest[signal]).group(1))

    channel = _first(rest, INTEGER_RE)
    if channel is not None:
        iface.channel = int(rest[channel])
        rates = [float(v.replace(",", ".")) for v in rest[channel + 1:]
                 if NUMBER_RE.match(v)]
        if len(rates) >= 2:
            iface.rx_mbps, iface.tx_mbps = rates[0], rates[1]

    band = _first(rest, BAND_RE)
    iface.band = rest[band] if band is not None else band_from_channel(iface.channel)
    return iface


def parse_networks(text):
    """Devolve uma Network por BSSID de `show networks mode=bssid`."""
    networks = []
    ssid = None
    current = None
    for line in text.splitlines():
        field = _split(line)
        if not field:
            continue
        label, value = field
        # Cabeçalho de rede: sem recuo e com número no rótulo ("SSID 3 : nome").
        if not line[0].isspace() and NUMBERED_LABEL_RE.search(label):
            ssid, current = fix_ssid(value), None
        elif ssid is None:
            continue
        elif MAC_RE.match(value):
            current = Network(ssid=ssid, bssid=value.lower(), signal=None)
            networks.append(current)
        elif current is None:
            continue
        elif current.signal is None:
            match = PERCENT_RE.match(value)
            if match:
                current.signal = int(match.group(1))
        elif current.channel is None and INTEGER_RE.match(value):
            current.channel = int(value)
    return [n for n in networks if n.signal is not None]


def best_dbm_by_ssid(networks):
    best = {}
    for network in networks:
        dbm = signal_to_dbm(network.signal)
        if network.ssid not in best or dbm > best[network.ssid]:
            best[network.ssid] = dbm
    return best


def decode(raw):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp850", errors="replace")


child_cpu_seconds = 0.0  # CPU gasta pelos processos netsh (para o --perf)
processes_started = 0


def _count_cpu(process):
    global child_cpu_seconds
    try:
        from . import winsys
        child_cpu_seconds += winsys.process_cpu_seconds(int(process._handle))
    except (AttributeError, OSError, TypeError, ValueError):
        pass


def run(args):
    global processes_started
    try:
        with subprocess.Popen(
                ["netsh", "wlan"] + args, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            processes_started += 1
            try:
                stdout, stderr = process.communicate(timeout=NETSH_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                raise NetshError("netsh não respondeu a tempo") from None
            _count_cpu(process)
    except OSError as error:
        raise NetshError(f"não foi possível executar o netsh: {error}") from None
    output = decode(stdout)
    if process.returncode != 0:
        message = " ".join((output or decode(stderr)).split())
        raise NetshError(message or f"netsh terminou com código {process.returncode}")
    return output


def read_interfaces():
    output = run(["show", "interfaces"])
    interfaces = parse_interfaces(output)
    if not interfaces:
        message = " ".join(output.split())[:200]
        raise NetshError(f"nenhum adaptador Wi-Fi encontrado ({message})")
    return interfaces


def scan_networks():
    return parse_networks(run(["show", "networks", "mode=bssid"]))


def connect(profile, ssid, interface=None):
    args = ["connect", f"name={profile}", f"ssid={ssid}"]
    if interface:
        args.append(f"interface={interface}")
    run(args)

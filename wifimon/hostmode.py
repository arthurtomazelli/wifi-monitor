"""Modo hotspot: estado, clientes, velocidade, qualidade, notebooks e avisos."""

import math
import socket
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime

import psutil

from . import keys, logs, ui, winsys
from .server import ReadingServer, ReadingStore
from .tether import TetherError, TetherSession
from .vendors import Vendors

HOTSPOT_IP = "192.168.137.1"
HOTSPOT_PREFIX = "192.168.137."
OUTAGE_AFTER = 2          # falhas seguidas para registrar uma queda
SPEED_TEST_SECONDS = 10
STALE_S = 30              # leitura de notebook mais velha que isto: sumiu
LOW_BATTERY = 20
UPLOAD_BYTES = 5_000_000


class Quality:
    """Latência, perda e quedas de um destino."""

    def __init__(self, label):
        self.label = label
        self.samples = deque(maxlen=30)
        self.failures = 0
        self.first_failure = None
        self.down_since = None
        self.outages = 0

    def record(self, now, latency):
        """Devolve (início, duração) quando uma queda termina."""
        self.samples.append(latency)
        if latency is None:
            if not self.failures:
                self.first_failure = now
            self.failures += 1
            if self.failures >= OUTAGE_AFTER and self.down_since is None:
                self.down_since = self.first_failure
                self.outages += 1
            return None
        self.failures = 0
        if self.down_since is None:
            return None
        start, self.down_since = self.down_since, None
        return start, now - start

    @property
    def loss(self):
        if not self.samples:
            return 0
        return 100 * sum(s is None for s in self.samples) / len(self.samples)

    @property
    def latency(self):
        good = [s for s in self.samples if s is not None]
        return sum(good) / len(good) if good else None


def find_adapters():
    """(adaptador do hotspot, MAC dele, adaptador da internet)."""
    addresses = psutil.net_if_addrs()
    internet_ip = winsys.local_address()
    hotspot = mac = internet = None
    for name, items in addresses.items():
        ips = {item.address for item in items if item.family == socket.AF_INET}
        if HOTSPOT_IP in ips:
            hotspot = name
            mac = next((i.address.lower().replace("-", ":") for i in items
                        if i.family == psutil.AF_LINK), None)
        if internet_ip in ips:
            internet = name
    return hotspot, mac, internet


def measure_speed(download_url, upload_url, seconds=SPEED_TEST_SECONDS):
    """(download, upload) em Mbps. Gera tráfego: só sob demanda."""
    headers = {"User-Agent": "Mozilla/5.0"}
    start = time.monotonic()
    received = 0
    request = urllib.request.Request(download_url, headers=headers)
    with urllib.request.urlopen(request, timeout=15) as response:
        while time.monotonic() - start < seconds:
            chunk = response.read(65536)
            if not chunk:
                break
            received += len(chunk)
    download = received * 8 / max(time.monotonic() - start, 0.001) / 1e6

    upload = None
    if upload_url:
        request = urllib.request.Request(
            upload_url, data=bytes(UPLOAD_BYTES), method="POST",
            headers=dict(headers, **{"Content-Type": "application/octet-stream"}))
        start = time.monotonic()
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
        upload = UPLOAD_BYTES * 8 / max(time.monotonic() - start, 0.001) / 1e6
    return download, upload


def duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}min"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}"


class HotspotMonitor:
    def __init__(self, config, log_dir, tether, store, vendors,
                 adapters=find_adapters, counters=None, arp=winsys.arp_table,
                 ping=winsys.ping, gateway=winsys.default_gateway,
                 battery=winsys.on_battery, power_warnings=winsys.power_warnings):
        self.config = config
        self.log = logs.get_logger(log_dir, "hotspot")
        self.tether, self.store, self.vendors = tether, store, vendors
        self.adapters = adapters
        self.counters = counters or (lambda: psutil.net_io_counters(pernic=True))
        self.arp, self.ping, self.gateway = arp, ping, gateway
        self.battery, self.power_warnings = battery, power_warnings
        self.lock = threading.RLock()

        self.state = None          # dict do tethering, ou None
        self.on = None             # True/False/None (ainda não sei)
        self.tether_error = ""
        self.down_since = None
        self.first_seen = {}
        self.clients = []
        self.clients_from_arp = False
        self.hotspot_iface = self.hotspot_mac = self.internet_iface = None
        self.rates = {}            # chave -> (download, upload) em Mbps
        self._previous = {}        # chave -> (instante, enviados, recebidos)
        self.history = {"hotspot": ui.History(), "internet": ui.History()}
        self.router = Quality("Roteador")
        self.internet = Quality("Internet")
        self.router_ip = None
        self.warnings = []
        self.speed_status = "pressione T para testar (gasta dados)"
        self.server_status = "desligado na configuração"
        self.key = ""
        self.on_battery = False
        self.snapshot = ["iniciando..."]
        self._testing = False

    # --- coleta -----------------------------------------------------------

    def refresh_hotspot(self, now):
        battery = self.battery()
        warnings = self.power_warnings(battery)
        hotspot, mac, internet = self.adapters()
        try:
            state, error = self.tether.query(), ""
        except TetherError as failure:
            state, error = None, str(failure)
        arp_clients = []
        if state is None:
            arp_clients = [
                {"mac": m, "ip": ip, "name": None} for ip, m in self.arp()
                if ip.startswith(HOTSPOT_PREFIX) and ip != HOTSPOT_IP
                and not ip.endswith(".255")]

        with self.lock:
            self.on_battery, self.warnings = battery, warnings
            self.hotspot_iface, self.hotspot_mac = hotspot, mac
            self.internet_iface = internet
            self.state, self.tether_error = state, error
            on = state["on"] if state else hotspot is not None
            self._track_state(on, now)
            self.clients_from_arp = state is None
            clients = state["clients"] if state else arp_clients
            if not on:
                clients = []
            self.first_seen = {c["mac"]: self.first_seen.get(c["mac"], now)
                               for c in clients}
            self.clients = [dict(c, vendor=self.vendors.lookup(c["mac"]))
                            for c in clients]

    def _track_state(self, on, now):
        if on == self.on:
            return
        if on:
            if self.down_since is not None:
                self.log.info("hotspot voltou; ficou desligado por %s",
                              duration(now - self.down_since))
            else:
                self.log.info("hotspot ligado")
            self.down_since = None
        elif self.on:
            self.down_since = now
            self.log.info("HOTSPOT CAIU")
        else:
            self.log.info("hotspot desligado")
        self.on = on

    def sample_speed(self, now):
        try:
            counters = self.counters()
        except OSError:
            return
        with self.lock:
            # No adaptador do hotspot, "enviado" é o download dos aparelhos.
            for key, name, down_field, up_field in (
                    ("hotspot", self.hotspot_iface, "bytes_sent", "bytes_recv"),
                    ("internet", self.internet_iface, "bytes_recv", "bytes_sent")):
                item = counters.get(name)
                if item is None:
                    self.rates.pop(key, None)
                    self._previous.pop(key, None)
                    self.history[key].add(now, None)
                    continue
                current = (now, name, getattr(item, down_field), getattr(item, up_field))
                previous = self._previous.get(key)
                self._previous[key] = current
                if not previous or previous[1] != name or now <= previous[0]:
                    continue
                elapsed = now - previous[0]
                down, up = (max(0, current[i] - previous[i]) * 8 / elapsed / 1e6
                            for i in (2, 3))
                self.rates[key] = (down, up)
                self.history[key].add(now, down)

    def check_quality(self, now):
        router_ip = self.gateway(self.config["internet_host"])
        router = self.ping(router_ip) if router_ip else None
        internet = self.ping(self.config["internet_host"])
        with self.lock:
            self.router_ip = router_ip or self.router_ip
            for quality, latency in ((self.router, router), (self.internet, internet)):
                was_down = quality.down_since
                ended = quality.record(now, latency)
                if quality.down_since is not None and was_down is None:
                    self.log.info("queda: %s sem resposta", quality.label)
                if ended:
                    start = datetime.fromtimestamp(time.time() - (now - ended[0]))
                    self.log.info("fim da queda: %s | início=%s | duração=%s",
                                  quality.label, f"{start:%Y-%m-%d %H:%M:%S}",
                                  duration(ended[1]))

    def start_speed_test(self):
        with self.lock:
            if self._testing:
                return
            self._testing = True
            self.speed_status = "testando..."

        def work():
            settings = self.config["speedtest"]
            try:
                down, up = measure_speed(settings["download_url"], settings["upload_url"])
                text = f"download {down:.1f} Mbps"
                if up is not None:
                    text += f", upload {up:.1f} Mbps"
                text += f" ({datetime.now():%H:%M})"
                self.log.info("teste de velocidade: %s", text)
            except Exception as error:
                text = f"falhou: {error}"
            with self.lock:
                self.speed_status, self._testing = text, False

        threading.Thread(target=work, daemon=True).start()

    def _network_name(self, reading):
        bssid = reading["bssid"]
        if bssid in (self.config["hotspot"]["bssids"] or [self.hotspot_mac]):
            return "hotspot"
        if bssid in self.config["ap_names"]:
            return self.config["ap_names"][bssid]
        if reading["ssid"] == self.config["main"]["ssid"]:
            return "main"
        return reading["ssid"] or "?"

    def _devices(self):
        """[(nome, mac, cliente, leitura)]: aparelhos do hotspot e quem envia leituras."""
        readings = self.store.list()
        devices = []
        for client in self.clients:
            name = (client["name"] or "").split(".")[0]
            reading = next((r for r in readings
                            if r["name"].lower() == name.lower()
                            or r["address"] == client["ip"]), None)
            if reading:
                readings.remove(reading)
                name = name or reading["name"]
            devices.append((name, client["mac"], client, reading))
        devices += [(r["name"], None, None, r) for r in readings]
        # Quem está no hotspot vem primeiro: são os ramos da linha dele.
        return sorted(devices, key=lambda d: (d[2] is None, d[0].lower(), d[1] or ""))

    def _device_row(self, name, mac, client, reading):
        """Presença e bateria; o sinal em dBm fica só no painel completo."""
        row = {"id": "device:" + (name.lower() or mac), "child": client is not None,
               "label": name[:14].lower() or "dev " + mac[-5:]}
        fresh = reading is not None and reading["age"] <= STALE_S
        if not client and not fresh:
            row["details"] = [{"text": f"no signal for {duration(reading['age'])}",
                               "hot": True}]
            return row
        # A tabela ARP pode guardar quem já saiu.
        details = [{"text": "seen" if self.clients_from_arp else "connected"}]             if client else []
        battery = reading if fresh and reading.get("battery") is not None             else self.store.battery(name) if name else None
        if battery:
            text = f"{battery['battery']:.0f}%"
            if battery.get("plugged"):
                text += " ⚡"
            # Só o celular fica tempo sem enviar; mostra de quando é o número.
            if battery is not reading and battery["age"] >= 3600:
                text += f" ({duration(battery['age'])})"
            low = battery["battery"] <= LOW_BATTERY and not battery.get("plugged")
            details.append({"text": text, "hot": low})
        row["details"] = details or [{"text": self._network_name(reading)}]
        return row

    def overlay_rows(self):
        """Linhas para o overlay da área de trabalho (formato em /estado)."""
        with self.lock:
            count = len(self.clients)
            rows = []
            if self.on:
                down, up = self.rates.get("hotspot") or (0, 0)
                rows.append({
                    "id": "hotspot", "label": "hotspot",
                    "details": [{"text": f"{down:.0f} Mbps"},
                                {"text": f"{count} device{'' if count == 1 else 's'}"}],
                    "spark": round(down + up, 2)})
            elif self.on is not None:
                rows.append({"id": "hotspot", "label": "hotspot",
                             "details": [{"text": "off", "hot": True}]})

            seen = set()
            for device in self._devices():
                row = self._device_row(*device)
                if row["id"] in seen:  # dois aparelhos com o mesmo nome
                    row["id"] += " " + (device[1] or "?")
                seen.add(row["id"])
                rows.append(row)
            return rows

    # --- tela -------------------------------------------------------------

    def lines(self, now, width):
        with self.lock:
            out = self._lines(now, width)
        self.snapshot = ui.plain(out)
        return out

    def _lines(self, now, width):
        power = "bateria" if self.on_battery else "tomada"
        out = [(f"PC do hotspot ({self.config['device_name']}) | {power} | "
                "T testa velocidade | Q sai", ui.BOLD)]

        state = self.state
        if self.on is None:
            out.append(("Hotspot: consultando...", ui.DIM))
        elif not self.on:
            since = f" há {duration(now - self.down_since)}" if self.down_since is not None else ""
            alert = "ALERTA: HOTSPOT CAIU" if self.down_since is not None else "Hotspot: DESLIGADO"
            out.append((alert + since, ui.RED))
        else:
            channels = {r["channel"] for r in self.store.list()
                        if r["bssid"] and r["channel"]
                        and r["bssid"] in (self.config["hotspot"]["bssids"]
                                           or [self.hotspot_mac])}
            channel = ", ".join(map(str, sorted(channels))) or \
                "não informado pelo Windows"
            ssid = state["ssid"] if state else "?"
            band = state["band"] if state else "?"
            out.append((f"Hotspot: LIGADO | SSID {ssid} | banda {band} | canal {channel}",
                        ui.GREEN))
            if self.hotspot_mac:
                out.append((f"BSSID provável (para o config dos notebooks): "
                            f"{self.hotspot_mac}", ui.DIM))
        if self.tether_error:
            out.append((f"API do hotspot falhou: {self.tether_error}", ui.YELLOW))

        for quality in (self.router, self.internet):
            if quality.down_since is not None:
                out.append((f"AVISO: {quality.label.lower()} sem resposta há "
                            f"{duration(now - quality.down_since)}", ui.RED))
        out += [(f"AVISO: {text}", ui.YELLOW) for text in self.warnings]

        source = " (tabela ARP; pode incluir quem já saiu)" if self.clients_from_arp else ""
        out += [("", None), (f"Conectados: {len(self.clients)}{source}", ui.BOLD)]
        for client in self.clients:
            out.append((
                f"  {(client['name'] or '?')[:22]:<22} {client['ip'] or '?':<15} "
                f"{client['mac']}  {client['vendor'][:24]:<24} "
                f"visto há {duration(now - self.first_seen.get(client['mac'], now))}", None))

        out += [("", None), ("Velocidade agora (Mbps)", ui.BOLD)]
        for key, label in (("hotspot", "Hotspot "), ("internet", "Internet")):
            rate = self.rates.get(key)
            text = (f"download {rate[0]:7.1f}   upload {rate[1]:7.1f}"
                    if rate else "sem contadores")
            out.append((f"  {label}: {text}", None))
        columns = self.history["hotspot"].columns(int(now) + 1, max(1, min(60, width - 10)))
        peak = max([v for v in columns if v is not None] + [1])
        high = 10 ** math.ceil(math.log10(peak)) if peak > 1 else 1
        if peak <= high / 2:
            high /= 2
        out.append(("Download do hotspot, últimos 60s", ui.DIM))
        out += ui.bar_chart(columns, 0, high, 4)

        out += [("", None), ("Qualidade", ui.BOLD)]
        for quality in (self.router, self.internet):
            latency = quality.latency
            where = (self.router_ip or "?") if quality is self.router \
                else self.config["internet_host"]
            value = "sem resposta" if latency is None else f"{latency:.0f} ms"
            out.append((f"  {quality.label:<9} {where:<15} {value:>12}   "
                        f"perda {quality.loss:.0f}%   quedas {quality.outages}",
                        ui.RED if quality.down_since is not None else None))
        out.append((f"  Teste de velocidade: {self.speed_status}", None))

        readings = self.store.list()
        out += [("", None), (f"Notebooks que enviaram leituras: {len(readings)}", ui.BOLD)]
        for reading in readings:
            bssid = reading["bssid"]
            hotspot_bssids = self.config["hotspot"]["bssids"] or [self.hotspot_mac]
            if bssid in hotspot_bssids:
                network = "hotspot"
            elif reading["ssid"] == self.config["main"]["ssid"]:
                network = "principal"
            else:
                network = reading["ssid"] or "?"
            ap = self.config["ap_names"].get(bssid, bssid or "?")
            dbm = reading["dbm"]
            out.append((
                f"  {reading['name'][:20]:<20} "
                f"{'?' if dbm is None else f'{dbm:.0f} dBm':>8}  {network:<10} AP {ap}  "
                f"há {duration(reading['age'])}",
                None if dbm is None else ui.color_for(dbm)))
        out.append((f"Página web: {self.server_status}", ui.DIM))
        if self.key:
            out.append((f"Código para o celular e os notebooks: {self.key}", ui.DIM))
        return out


def _every(stop, seconds, work, monitor):
    def loop():
        while not stop.is_set():
            try:
                work(time.monotonic())
            except Exception as error:  # uma coleta ruim não derruba o painel
                monitor.log.info("erro inesperado: %r", error)
            factor = monitor.config["intervals"]["battery_factor"]
            stop.wait(seconds * (factor if monitor.on_battery else 1))

    threading.Thread(target=loop, daemon=True).start()


def _keys(stop, monitor):
    import msvcrt

    def loop():
        while not stop.is_set():
            key = msvcrt.getwch()  # bloqueia sem gastar CPU
            if key in ("q", "Q", "\x03"):
                stop.set()
            elif key in ("t", "T"):
                monitor.start_speed_test()

    threading.Thread(target=loop, daemon=True).start()


class Session:
    """Liga as threads de coleta e o servidor; usada pelo painel e pelo --perf."""

    def __init__(self, config, log_dir, serve=True):
        self.config = config
        self.stop_event = threading.Event()
        self.tether = TetherSession()
        store = ReadingStore(path=log_dir / "baterias.json")
        self.monitor = HotspotMonitor(config, log_dir, self.tether, store,
                                      Vendors(log_dir / "oui.csv"))
        self.server = None
        if serve and config["server"]["enabled"]:
            port = config["server"]["port"]
            self.monitor.key = keys.load_or_create(log_dir.parent)
            try:
                self.server = ReadingServer(port, self.monitor.store,
                                            lambda: self.monitor.snapshot,
                                            rows=self.monitor.overlay_rows,
                                            key=self.monitor.key).start()
                self.monitor.server_status = f"http://127.0.0.1:{port}/ (só neste PC)"
            except OSError as error:
                self.monitor.server_status = f"não abriu a porta {port}: {error}"
        intervals = config["intervals"]
        monitor, stop = self.monitor, self.stop_event
        _every(stop, intervals["hotspot_s"], monitor.refresh_hotspot, monitor)
        _every(stop, intervals["ping_s"], monitor.check_quality, monitor)
        _every(stop, intervals["speed_s"], monitor.sample_speed, monitor)
        hours = config["speedtest"]["every_hours"]
        if hours:
            def periodic():
                while not stop.wait(hours * 3600):
                    monitor.start_speed_test()
            threading.Thread(target=periodic, daemon=True).start()

    def step(self, screen):
        now = time.monotonic()
        retry = screen.show(self.monitor.lines(now, screen.width()), now)
        self.stop_event.wait(retry or 1.0)

    def close(self):
        self.stop_event.set()
        if self.server:
            self.server.stop()
        self.tether.close()


def run_headless(config, log_dir):
    """Sem painel: coleta e atende a página local até o processo ser encerrado."""
    session = Session(config, log_dir)
    monitor = session.monitor
    try:
        if config["server"]["enabled"] and session.server is None:
            monitor.log.info("segundo plano não iniciou: %s", monitor.server_status)
            return 1
        while not session.stop_event.is_set():
            monitor.lines(time.monotonic(), 100)  # atualiza a página local
            session.stop_event.wait(4 if monitor.on_battery else 2)
    finally:
        session.close()
    return 0


def run(config, log_dir):
    session = Session(config, log_dir)
    try:
        with ui.Screen() as screen:
            _keys(session.stop_event, session.monitor)
            while not session.stop_event.is_set():
                session.step(screen)
    finally:
        session.close()

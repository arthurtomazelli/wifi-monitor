"""Modo notebook: lê o Wi-Fi, mostra o painel e (opcionalmente) troca de rede."""

import contextlib
import threading
import time
from datetime import datetime

from . import keys, logs, ui, winsys
from .decision import HOTSPOT, MAIN, Decider, Limits, Timings, poll_interval
from .model import WifiError, best_by_role, role_of
from .server import Sender
from .sources import FallbackSource

CONNECT_TIMEOUT_S = 15
MIN_TICK_GAP_S = 0.5
GRAPH_ROWS = 8
ROLE_NAMES = {MAIN: "rede principal", HOTSPOT: "hotspot"}


class NotebookMonitor:
    def __init__(self, config, source, log_dir, auto=False, dry_run=False,
                 sender=None, battery=winsys.on_battery,
                 charge=winsys.battery_status):
        self.config = config
        self.source = source
        self.active = auto or dry_run
        self.dry_run = dry_run
        self.sender = sender
        self.battery = battery
        self.charge = charge
        self.log = logs.get_logger(log_dir, "notebook")
        self.history = ui.History()
        self.decider = Decider(ROLE_NAMES, Limits(**config["limits"]),
                               Timings(**config["timings"]))
        self.same_ssid = config["main"]["ssid"] == config["hotspot"]["ssid"]
        self.setup_problem = ""
        if self.same_ssid and not config["hotspot"]["bssids"]:
            self.setup_problem = ("as redes têm o mesmo SSID: preencha hotspot.bssids "
                                  "no config.json (o painel do hotspot mostra o BSSID)")
        self.link = None
        self.error = ""
        self.result = None
        self.pending = None
        self.last_event = ""
        self.connect_warning = ""
        self.bssid_failures = 0
        self.suspended = False
        self.on_battery = False
        self.interval = 1
        self._next_scan = 0

    # --- ciclo ------------------------------------------------------------

    def tick(self, now):
        """Faz uma leitura e devolve em quantos segundos fazer a próxima."""
        self.error, self.result = "", None
        self.on_battery = self.battery()
        try:
            self.link = self.source.read()
        except (WifiError, OSError) as error:
            self.link, self.error = None, str(error)

        link = self.link
        connected = link is not None and link.connected
        dbm = link.dbm if connected else None
        role = role_of(self.config, link.ssid, link.bssid) if connected else None
        self.history.add(now, dbm)
        self._check_pending(now, link, role)

        if self.active and not self.setup_problem and not self.suspended \
                and not self.pending:
            # A tolerância a lacunas acompanha o intervalo de consulta.
            self.decider.max_gap_s = max(5, 2 * self.interval + 2)
            self.result = self.decider.update(now, role, dbm, self._visible)
            if self.result.want_scan:
                self._request_scan(now)
            if self.result.switch_to:
                self._switch(now, self.result)

        if self.sender and connected:
            percent, plugged = self.charge()
            self.sender.update({
                "battery": percent, "plugged": plugged,
                "name": self.config["device_name"], "ssid": link.ssid,
                "bssid": link.bssid, "dbm": dbm, "channel": link.channel or None,
                "time": datetime.now().isoformat(timespec="seconds")})

        self.interval = poll_interval(dbm, self.config["intervals"], self.on_battery)
        if self.pending:
            self.interval = min(self.interval, 1)
        return self.interval

    def _visible(self):
        try:
            return best_by_role(self.config, self.source.networks())
        except (WifiError, OSError):
            return None

    def _request_scan(self, now):
        """Busca ativa só com sinal fraco, e com intervalo mínimo."""
        if now < self._next_scan:
            return
        self._next_scan = now + self.config["intervals"]["scan_min_s"]
        try:
            self.source.request_scan()
        except (WifiError, OSError) as error:
            self.log.info("busca de redes falhou: %s", error)

    # --- troca ------------------------------------------------------------

    def _event(self, text, log_text=None):
        self.last_event = f"{datetime.now():%H:%M:%S} {text}"
        self.log.info("%s", log_text or text)

    def _describe(self, role, bssid):
        name = self.config["ap_names"].get(bssid) or ROLE_NAMES.get(role, "outra rede")
        return f"{name} [{bssid}]"

    def _switch(self, now, result):
        role = result.switch_to
        network = self.config[role]
        origin = self._describe(
            role_of(self.config, self.link.ssid, self.link.bssid), self.link.bssid)
        destination = self._describe(role, result.target.bssid)
        details = (f"de={origin} {self.link.dbm:.0f} dBm | para={destination} | "
                   f"motivo={result.reason}")
        self.decider.switched(now)
        if self.dry_run:
            self._event(f"[dry-run] trocaria para {destination}", f"DRY-RUN | {details}")
            return

        # Depois de falhas repetidas, deixa de indicar BSSID.
        bssid = None if self.bssid_failures >= 2 else result.target.bssid
        try:
            used = self.source.connect(network["profile"], network["ssid"], bssid)
        except (WifiError, OSError) as error:
            self._event(f"falha ao trocar: {error}", f"FALHA | {details} | erro={error}")
            # Só culpa o BSSID se o mesmo perfil conectar sem ele.
            if self._by_profile(network) and bssid:
                self._bssid_failed(network, recover=False)
            else:
                self.connect_warning = (f"o Windows recusou o perfil "
                                        f"'{network['profile']}'; confira o nome com "
                                        "netsh wlan show profiles")
            return
        if bssid and not used:
            self.connect_warning = "o método de conexão atual não aceita BSSID"
        self.pending = {"role": role, "bssid": bssid if used else None,
                        "deadline": now + CONNECT_TIMEOUT_S}
        self._event(f"troca pedida para {destination}", f"TROCA | {details}")

    def _check_pending(self, now, link, role):
        """A conexão é assíncrona; confirma pelo que o adaptador reporta."""
        pending = self.pending
        if not pending:
            return
        connected = link is not None and link.connected
        wanted = pending["bssid"]
        expired = now >= pending["deadline"]
        reached = connected and (link.bssid == wanted if wanted
                                 else role == pending["role"])
        if not reached and expired and wanted and connected and role == pending["role"]:
            reached = True  # outro AP da mesma rede
        if reached:
            if wanted and link.bssid == wanted:
                self.bssid_failures, self.connect_warning = 0, ""
            self._event(f"conectado em {self._describe(role, link.bssid)}")
            self.pending = None
            self.decider.switched(now)
        elif expired:
            self.pending = None
            self.decider.switched(now)
            target = ROLE_NAMES[pending["role"]]
            self._event(f"a troca para {target} não se completou",
                        f"FALHA | para={target} | motivo=não conectou em "
                        f"{CONNECT_TIMEOUT_S}s")
            network = self.config[pending["role"]]
            if wanted:
                self._bssid_failed(network)
            elif not connected:
                self._by_profile(network)

    def _by_profile(self, network):
        try:
            self.source.connect(network["profile"], network["ssid"], None)
        except (WifiError, OSError) as error:
            self.log.info("conexão por perfil falhou: %s", error)
            return False
        return True

    def _bssid_failed(self, network, recover=True):
        self.bssid_failures += 1
        if self.same_ssid:
            self.connect_warning = (
                "a conexão por BSSID falhou; com o mesmo SSID, o perfil não escolhe "
                "o AP")
            if self.bssid_failures >= 2:
                self.suspended = True
                self.connect_warning += (". Troca automática SUSPENSA: dê um SSID "
                                         "diferente ao hotspot")
        else:
            self.connect_warning = "a conexão por BSSID falhou; usando perfil/SSID"
        self.log.info("AVISO | %s", self.connect_warning)
        if recover:  # recupera a conexão mesmo sem escolher o AP
            self._by_profile(network)

    # --- tela -------------------------------------------------------------

    def lines(self, now, width):
        if self.dry_run:
            mode = "DRY-RUN (não troca)"
        else:
            mode = "AUTO" if self.active else "somente leitura"
        power = "bateria" if self.on_battery else "tomada"
        out = [(f"Wi-Fi do notebook | {mode} | {power} | via {self.source.name} | "
                "Ctrl+C sai", ui.BOLD), ("", None)]

        link = self.link
        if link is None:
            out.append((f"Sem leitura: {self.error}", ui.RED))
        elif not link.connected:
            out.append((f"{link.interface}: desconectado", ui.RED))
        else:
            role = role_of(self.config, link.ssid, link.bssid)
            where = ROLE_NAMES.get(role, "outra rede")
            ap = self.config["ap_names"].get(link.bssid)
            phy = f" ({link.phy})" if link.phy else ""
            out += [
                (f"Rede:   {link.ssid}  ({where}{', ' + ap if ap else ''})", ui.BOLD),
                (f"BSSID:  {link.bssid}", None),
                (f"Canal:  {_text(link.channel)}   Banda: {_text(link.band)}{phy}", None),
                (f"Sinal:  {link.signal}%  ({link.dbm:.0f} dBm)", ui.color_for(link.dbm)),
                (f"Link:   recepção {_text(link.rx_mbps)} Mbps, "
                 f"transmissão {_text(link.tx_mbps)} Mbps", None),
            ]

        out.append(("", None))
        if self.setup_problem and self.active:
            out.append((f"AVISO: {self.setup_problem}", ui.YELLOW))
        if self.result:
            out.append((f"Decisão: {self.result.status}", None))
            if self.result.warning:
                out.append((f"AVISO: {self.result.warning}", ui.YELLOW))
        if self.connect_warning:
            out.append((f"AVISO: {self.connect_warning}", ui.YELLOW))
        if self.last_event:
            out.append((f"Último evento: {self.last_event}", None))
        if self.sender:
            out.append((f"Envio ao hotspot: {self.sender.status}", None))

        out += [("", None), ("Últimos 60s (dBm)", ui.DIM)]
        columns = self.history.columns(int(now) + 1, max(1, width - 10))
        out += ui.bar_chart(columns, -100, -30, GRAPH_ROWS, ui.color_for)
        return out


def _text(value):
    if value is None or value == 0:
        return "?"
    return f"{value:g}" if isinstance(value, float) else str(value)


class Runner:
    """Dorme até o próximo intervalo ou até a WlanAPI avisar de uma mudança."""

    def __init__(self, monitor, screen, events=True, clock=time.monotonic):
        self.monitor, self.screen, self.clock = monitor, screen, clock
        self.wake = threading.Event()
        self.next_tick = 0
        self.last_tick = float("-inf")
        self.redraw_at = None
        if events:
            monitor.source.subscribe(self.wake.set)

    def step(self, max_wait=1.0):
        now = self.clock()
        if self.wake.is_set():
            self.wake.clear()
            self.next_tick = min(self.next_tick, self.last_tick + MIN_TICK_GAP_S)
        ticked = now >= self.next_tick
        if ticked:
            try:
                interval = self.monitor.tick(now)
            except Exception as error:  # o painel não pode cair
                self.monitor.log.info("erro inesperado: %r", error)
                self.monitor.error, self.monitor.link = repr(error), None
                interval = 5
            self.last_tick, self.next_tick = now, now + interval
        if ticked or (self.redraw_at is not None and now >= self.redraw_at):
            retry = self.screen.show(
                self.monitor.lines(now, self.screen.width()), now)
            self.redraw_at = None if retry is None else now + retry
        deadline = min(self.next_tick, self.redraw_at or float("inf"))
        # Esperas curtas mantêm o Ctrl+C responsivo no Windows.
        self.wake.wait(max(0.0, min(max_wait, deadline - self.clock())))


class NoScreen:
    """Usado sem janela: o monitor decide, registra e envia, mas não desenha."""

    def width(self):
        return 80

    def show(self, lines, now):
        return None


def run(config, log_dir, auto=False, dry_run=False, server=None, headless=False):
    source = FallbackSource()
    sender = None
    if server:
        send_s = config["intervals"]["send_s"]
        factor = config["intervals"]["battery_factor"]
        sender = Sender(server, lambda: send_s * (factor if winsys.on_battery() else 1),
                        keys.read(log_dir.parent))
        sender.start()
    monitor = NotebookMonitor(config, source, log_dir, auto, dry_run, sender)
    try:
        with contextlib.nullcontext(NoScreen()) if headless else ui.Screen() as screen:
            runner = Runner(monitor, screen)
            while True:
                runner.step(10 if headless else 1.0)
    finally:
        if sender:
            sender.stop()
        source.close()

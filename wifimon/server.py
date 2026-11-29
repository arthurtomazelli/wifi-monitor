"""Servidor das leituras (PC do hotspot) e envio (notebook)."""

import hmac
import html
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MAX_BODY = 4096
MAX_DEVICES = 50
EXPIRE_S = 600
KEY_HEADER = "X-Chave"
MAX_PHONES = 20
PHONE_EXPIRE_S = 24 * 3600
BIND_S = 600  # depois disso o IP do envio pode já ser de outro aparelho
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")


def validate_reading(data):
    """Devolve uma leitura limpa ou levanta ValueError."""
    if not isinstance(data, dict):
        raise ValueError("esperado um objeto")

    def text(key, limit, required=False):
        value = data.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or (required and not value.strip()):
            raise ValueError(f"campo inválido: {key}")
        return "".join(ch for ch in value if ch.isprintable())[:limit]

    def number(key, low, high):
        value = data.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not low <= value <= high:
            raise ValueError(f"campo inválido: {key}")
        return value

    bssid = text("bssid", 17)
    if bssid is not None and not MAC_RE.match(bssid.lower()):
        raise ValueError("campo inválido: bssid")
    plugged = data.get("plugged")
    if plugged is not None and not isinstance(plugged, bool):
        raise ValueError("campo inválido: plugged")
    return {"battery": number("battery", 0, 100), "plugged": plugged,
            "name": text("name", 64, required=True), "ssid": text("ssid", 32),
            "bssid": bssid.lower() if bssid else None,
            "dbm": number("dbm", -120, 0), "channel": number("channel", 1, 233),
            "time": text("time", 32)}


class ReadingStore:
    def __init__(self, clock=time.monotonic, path=None, wall=time.time):
        self.clock = clock
        self.wall = wall
        self.path = Path(path) if path else None
        self._items = {}
        self._phones = self._load()
        self._lock = threading.Lock()

    def _load(self):
        """Baterias salvas: o celular só envia quando o nível muda."""
        if not self.path:
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return {ip: {"battery": float(item["battery"]), "plugged": item["plugged"],
                         "at": float(item["at"]), "mac": item["mac"]}
                    for ip, item in data.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _add_phone(self, reading, address):
        # Vários iPhones se chamam "iPhone": quem identifica é a origem do envio.
        previous = self._phones.get(address, {})
        plugged = reading.get("plugged")
        if plugged is None:  # envios de nível não dizem; vale o último aviso
            plugged = previous.get("plugged")
        self._phones[address] = {"battery": reading["battery"], "plugged": plugged,
                                 "at": self.wall(), "mac": previous.get("mac")}
        while len(self._phones) > MAX_PHONES:
            del self._phones[min(self._phones, key=lambda k: self._phones[k]["at"])]
        self._save()

    def _save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self._phones), encoding="utf-8")
        except OSError:
            pass  # continua valendo até reiniciar

    def battery(self, ip, mac):
        """Última bateria enviada por este aparelho, com a idade.

        O envio só traz o IP; na primeira consulta ele é preso ao MAC.
        """
        with self._lock:
            now = self.wall()
            item = self._phones.get(ip)
            if item and item["mac"] != mac and now - item["at"] <= BIND_S:
                for other in [k for k, v in self._phones.items() if v["mac"] == mac]:
                    old = self._phones.pop(other)
                    if item["plugged"] is None:
                        item["plugged"] = old["plugged"]
                item["mac"] = mac
                self._save()
            mine = [v for v in self._phones.values() if v["mac"] == mac]
            if not mine:
                return None
            item = max(mine, key=lambda v: v["at"])
            age = max(0, now - item["at"])
            return dict(item, age=age) if age <= PHONE_EXPIRE_S else None

    def add(self, reading, address):
        with self._lock:
            # Só bateria (celular): vale até o próximo envio, não por minutos.
            if reading.get("battery") is not None and reading.get("dbm") is None \
                    and reading.get("ssid") is None:
                self._add_phone(reading, address)
                return
            self._items[reading["name"]] = dict(reading, address=address,
                                                received=self.clock())
            while len(self._items) > MAX_DEVICES:
                oldest = min(self._items, key=lambda k: self._items[k]["received"])
                del self._items[oldest]

    def list(self):
        """Leituras recentes, com a idade em segundos."""
        now = self.clock()
        with self._lock:
            for name in [n for n, r in self._items.items()
                         if now - r["received"] > EXPIRE_S]:
                del self._items[name]
            return [dict(r, age=now - r["received"])
                    for _, r in sorted(self._items.items())]


def is_local(address):
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def host_allowed(header):
    """Recusa nomes de domínio externos (proteção contra DNS rebinding)."""
    host = (header or "").rsplit(":", 1)[0].lower()
    return host in ("localhost", socket.gethostname().lower()) or is_local(host)


def is_loopback(address):
    try:
        return ipaddress.ip_address(address.split("%")[0]).is_loopback
    except ValueError:
        return False


def render_page(lines):
    body = html.escape("\n".join(lines))
    return ("<!doctype html><html lang='pt-BR'><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<meta http-equiv='refresh' content='5'><title>Monitor do hotspot</title>"
            "<body style='background:#111;color:#ddd;font-size:14px'>"
            f"<pre>{body}</pre></body></html>")


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    server_version = "wifimon"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _reply(self, code, body=b"", content_type="text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Ver o painel e as leituras é só neste PC; a rede apenas envia.
        if not is_loopback(self.client_address[0]) \
                or not host_allowed(self.headers.get("Host")):
            return self._reply(403)
        if self.path == "/":
            page = render_page(self.server.summary())
            return self._reply(200, page.encode(), "text/html; charset=utf-8")
        if self.path == "/estado":
            data = json.dumps({"rows": self.server.rows()}).encode()
            return self._reply(200, data, "application/json")
        if self.path == "/leituras":
            data = json.dumps(self.server.store.list()).encode()
            return self._reply(200, data, "application/json")
        self._reply(404)

    def do_POST(self):
        if self.path != "/leituras":
            return self._reply(404)
        sent = self.headers.get(KEY_HEADER, "").strip().encode("utf-8", "replace")
        if not self.server.key or not hmac.compare_digest(sent, self.server.key.encode()):
            return self._reply(401)
        # Exigir JSON impede que uma página web qualquer poste aqui sem preflight.
        if self.headers.get_content_type() != "application/json":
            return self._reply(415)
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._reply(411)
        if not 0 < length <= MAX_BODY:
            return self._reply(413)
        try:
            reading = validate_reading(json.loads(self.rfile.read(length)))
        except (ValueError, OSError, RecursionError):
            return self._reply(400)
        self.server.store.add(reading, self.client_address[0])
        self._reply(204)


class ReadingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # no Windows, reuso permitiria "roubar" a porta

    def __init__(self, port, store, summary, host="0.0.0.0", rows=list, key=""):
        super().__init__((host, port), Handler)
        self.store = store
        self.summary = summary
        self.rows = rows
        self.key = key  # sem código, nenhum envio é aceito

    def verify_request(self, request, client_address):
        return is_local(client_address[0])

    def handle_error(self, request, client_address):
        pass  # cliente que desconectou não deve sujar o painel

    def start(self):
        threading.Thread(target=self.serve_forever, args=(2,), daemon=True).start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()


class Sender:
    """Envia a leitura mais recente de tempos em tempos, sem atrasar o painel."""

    def __init__(self, address, interval, key=""):
        self.url = f"http://{address}/leituras"
        self.key = key
        self.interval = interval  # função: segundos até o próximo envio
        self.status = "aguardando primeira leitura"
        self._latest = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        # Sem proxy: o servidor está na rede local.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def update(self, reading):
        self._latest = reading
        self._ready.set()

    def send(self, reading):
        request = urllib.request.Request(
            self.url, data=json.dumps(reading).encode(),
            headers={"Content-Type": "application/json", KEY_HEADER: self.key},
            method="POST")
        try:
            with self._opener.open(request, timeout=3):
                pass
        except urllib.error.HTTPError as error:
            self.status = ("código recusado: confira o código do PC do hotspot"
                           if error.code == 401 else f"recusado ({error.code})")
            return False
        except Exception as error:  # servidor fora do ar não afeta o resto
            self.status = f"servidor indisponível ({type(error).__name__})"
            return False
        self.status = "enviando"
        return True

    def _loop(self):
        self._ready.wait()
        while not self._stop.is_set():
            self.send(self._latest)
            self._stop.wait(self.interval())

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        self._ready.set()

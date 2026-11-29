"""Estado e clientes do Hotspot Móvel, por uma única sessão do PowerShell."""

import ipaddress
import json
import queue
import subprocess
import threading
from pathlib import Path

SCRIPT = Path(__file__).with_name("tether.ps1")
TIMEOUT_S = 20
BANDS = {"Auto": "automática", "TwoPointFourGigahertz": "2.4 GHz",
         "FiveGigahertz": "5 GHz", "SixGigahertz": "6 GHz"}


class TetherError(Exception):
    pass


def parse_reply(line):
    try:
        data = json.loads(line)
        if "error" in data:
            raise TetherError(" ".join(str(data["error"]).split())[:200])
        clients = []
        for client in data.get("clients") or []:
            ip, name = None, None
            for host in client.get("names") or []:
                try:
                    if ipaddress.ip_address(host.split("%")[0]).version == 4:
                        ip = host
                except ValueError:
                    name = name or host
            clients.append({"mac": client["mac"].lower().replace("-", ":"),
                            "name": name, "ip": ip})
        return {"on": data["state"] == "On", "state": data["state"],
                "ssid": data.get("ssid"),
                "band": BANDS.get(data.get("band"), data.get("band")),
                "max": data.get("max"), "clients": clients}
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise TetherError(f"resposta inesperada do PowerShell: {error}") from None


class TetherSession:
    command = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
               "-ExecutionPolicy", "Bypass", "-File", str(SCRIPT)]

    def __init__(self, timeout=TIMEOUT_S):
        self.timeout = timeout
        self.process = None
        self._lines = None

    @property
    def pid(self):
        return self.process.pid if self.process else None

    def _start(self):
        try:
            self.process = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            raise TetherError(f"PowerShell indisponível: {error}") from None
        self._lines = queue.Queue()

        def reader(stream, lines):
            try:
                with stream:
                    for line in stream:
                        lines.put(line)
            except (OSError, ValueError):
                pass
            lines.put(None)

        threading.Thread(target=reader, args=(self.process.stdout, self._lines),
                         daemon=True).start()

    def query(self):
        if self.process is None or self.process.poll() is not None:
            self.close()
            self._start()
        try:
            self.process.stdin.write("q\n")
            self.process.stdin.flush()
            line = self._lines.get(timeout=self.timeout)
        except (OSError, ValueError, queue.Empty):
            line = None
        if line is None:
            self.close()
            raise TetherError("o PowerShell não respondeu")
        return parse_reply(line)

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.stdin.close()
            process.wait(timeout=3)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()

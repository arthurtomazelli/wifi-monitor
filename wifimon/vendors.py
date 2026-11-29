"""Fabricante pelo prefixo do MAC, usando a lista pública do IEEE em cache local."""

import csv
import io
import os
import urllib.request
from pathlib import Path

URL = "https://standards-oui.ieee.org/oui/oui.csv"


def download(path, url=URL):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    rows = sum(1 for _ in csv.reader(io.StringIO(data.decode("utf-8", "replace")))) - 1
    if rows < 1000:
        raise ValueError("o arquivo recebido não parece a lista do IEEE")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return rows


class Vendors:
    def __init__(self, path):
        self.path = Path(path)
        self._cache = {}

    def lookup(self, mac):
        digits = mac.replace(":", "").replace("-", "").upper()
        if len(digits) != 12:
            return "?"
        # Bit "administrado localmente": MAC aleatório de celulares e notebooks.
        if int(digits[:2], 16) & 2:
            return "MAC privado (aleatório)"
        prefix = digits[:6]
        if prefix not in self._cache:
            try:
                with open(self.path, encoding="utf-8", errors="replace",
                          newline="") as file:
                    self._cache[prefix] = next(
                        (row[2] for row in csv.reader(file)
                         if len(row) > 2 and row[1] == prefix), "desconhecido")
            except (OSError, csv.Error):
                return "?"  # sem a lista; tenta de novo quando ela existir
        return self._cache[prefix]

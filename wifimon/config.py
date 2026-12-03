"""config.json (+ config.local.json): padrões, mesclagem e validação."""

import copy
import json
import re
import socket
from dataclasses import asdict
from pathlib import Path

from .decision import Limits, Timings

MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")

DEFAULTS = {
    "device_name": "",
    "main": {"ssid": "Casa", "profile": "Casa", "bssids": []},
    "hotspot": {"ssid": "Casa", "profile": "Casa", "bssids": []},
    "ap_names": {},
    "limits": asdict(Limits()),
    "timings": asdict(Timings()),
    "intervals": {
        "good_s": 5, "medium_s": 2, "weak_s": 1, "battery_factor": 2,
        "scan_min_s": 30, "send_s": 5, "ping_s": 5, "hotspot_s": 5,
        "speed_s": 2,
    },
    "server": {"enabled": True, "port": 8765},
    "internet_host": "1.1.1.1",
    "speedtest": {
        "every_hours": 0,
        "download_url": "https://speed.cloudflare.com/__down?bytes=25000000",
        "upload_url": "https://speed.cloudflare.com/__up",
    },
}


class ConfigError(Exception):
    pass


def normalize_mac(text):
    return text.strip().lower().replace("-", ":")


def load(path):
    """Lê config.json e, por cima, config.local.json (dados do PC, fora do git)."""
    config = copy.deepcopy(DEFAULTS)
    path = Path(path)
    for file in (path, path.with_suffix(".local.json")):
        if file.exists():
            try:
                user = json.loads(file.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as error:
                raise ConfigError(f"não consegui ler {file}: {error}") from None
            _merge(config, user, "")
    _validate(config)
    config["device_name"] = config["device_name"] or socket.gethostname()
    return config


def _merge(base, user, prefix):
    if not isinstance(user, dict):
        raise ConfigError(f"'{prefix or 'config'}' deve ser um objeto JSON")
    for key, value in user.items():
        name = f"{prefix}.{key}" if prefix else key
        if key not in base:
            raise ConfigError(f"chave desconhecida: '{name}'")
        default = base[key]
        if key == "ap_names":
            if not (isinstance(value, dict)
                    and all(isinstance(v, str) for v in value.values())):
                raise ConfigError("'ap_names' deve mapear BSSID para um nome")
            base[key] = {normalize_mac(k): v for k, v in value.items()}
            continue
        if isinstance(default, dict):
            _merge(default, value, name)
            continue
        if isinstance(default, bool):
            valid = isinstance(value, bool)
        elif isinstance(default, str):
            valid = isinstance(value, str)
        elif isinstance(default, list):
            valid = isinstance(value, list) and all(isinstance(v, str) for v in value)
        else:
            valid = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not valid:
            raise ConfigError(f"valor inválido em '{name}': {value!r}")
        base[key] = value


def _validate(config):
    for role in ("main", "hotspot"):
        network = config[role]
        if not network["ssid"] or not network["profile"]:
            raise ConfigError(f"'{role}' precisa de ssid e profile")
        network["bssids"] = [normalize_mac(b) for b in network["bssids"]]
        for bssid in network["bssids"]:
            if not MAC_RE.match(bssid):
                raise ConfigError(f"BSSID inválido em '{role}': {bssid}")
    if set(config["main"]["bssids"]) & set(config["hotspot"]["bssids"]):
        raise ConfigError("o mesmo BSSID está em 'main' e em 'hotspot'")
    limits = config["limits"]
    if not limits["very_weak_dbm"] < limits["weak_dbm"] < limits["return_dbm"]:
        raise ConfigError("os limites devem seguir "
                          "very_weak_dbm < weak_dbm < return_dbm")
    if limits["return_margin_db"] < 0:
        raise ConfigError("limits.return_margin_db não pode ser negativo")
    if any(value < 0 for value in config["timings"].values()):
        raise ConfigError("tempos não podem ser negativos")
    for key, value in config["intervals"].items():
        minimum = 10 if key == "scan_min_s" else 1 if key == "battery_factor" else 0.5
        if value < minimum:
            raise ConfigError(f"intervals.{key} deve ser pelo menos {minimum}")
    if not (isinstance(config["server"]["port"], int)
            and 0 < config["server"]["port"] < 65536):
        raise ConfigError("server.port inválida")
    if config["speedtest"]["every_hours"] < 0:
        raise ConfigError("speedtest.every_hours não pode ser negativo")

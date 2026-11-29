"""Logs em arquivo com rotação."""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

MAX_BYTES = 512 * 1024
BACKUPS = 3


def get_logger(folder, name):
    logger = logging.getLogger(f"wifimon.{name}.{folder}")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(Path(folder) / f"{name}.log", maxBytes=MAX_BYTES,
                                      backupCount=BACKUPS, encoding="utf-8", delay=True)
    except OSError:
        handler = logging.NullHandler()  # sem log, mas o painel continua
    handler.setFormatter(logging.Formatter("%(asctime)s | %(message)s",
                                           "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)
    return logger


def close(logger):
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)

"""Código que os aparelhos precisam mandar para o PC do hotspot aceitar leituras."""

import secrets
from pathlib import Path

FILE_NAME = "chave.txt"
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # sem 0/o, 1/l/i, para digitar no celular
LENGTH = 12


def read(folder):
    try:
        return (Path(folder) / FILE_NAME).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def load_or_create(folder):
    """Devolve o código salvo, criando um na primeira vez. "" se não der para salvar."""
    key = read(folder)
    if key:
        return key
    key = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
    try:
        (Path(folder) / FILE_NAME).write_text(key + "\n", encoding="ascii")
    except OSError:
        return ""
    return key

"""Painel de terminal: histórico, barras ASCII e redesenho econômico."""

import os
import shutil
import sys
from collections import deque

GREEN, YELLOW, RED, BOLD, DIM = "32", "33", "31", "1", "2"
MIN_REDRAW_S = 0.5
QUICK_EDIT, EXTENDED_FLAGS = 0x0040, 0x0080


def without_quick_edit(mode):
    """Modo de entrada sem Edição Rápida: um clique na janela congelaria tudo."""
    return (mode | EXTENDED_FLAGS) & ~QUICK_EDIT


def color_for(dbm):
    if dbm > -65:
        return GREEN
    return YELLOW if dbm >= -75 else RED


class History:
    """Valores com horário, mostrados em colunas de 1 segundo."""

    def __init__(self, seconds=60, hold_s=12):
        self.seconds, self.hold_s = seconds, hold_s
        self.samples = deque()

    def add(self, now, value):
        self.samples.append((now, value))
        while self.samples and now - self.samples[0][0] > self.seconds + self.hold_s:
            self.samples.popleft()

    def columns(self, now, count=None):
        """O valor vale até a próxima leitura (no máximo hold_s)."""
        count = max(1, min(count or self.seconds, self.seconds))
        result = [None] * count
        samples = list(self.samples)
        position = len(samples) - 1
        for column in range(count - 1, -1, -1):
            moment = now - (count - 1 - column)
            while position >= 0 and samples[position][0] > moment:
                position -= 1
            if position >= 0 and moment - samples[position][0] <= self.hold_s:
                result[column] = samples[position][1]
        return result


def bar_chart(values, low, high, rows, color=lambda value: None):
    """Linhas (rótulo, [(cor, caractere)]) de um gráfico de barras ASCII."""
    step = (high - low) / rows
    lines = []
    for level in range(rows, 0, -1):
        floor = low + (level - 1) * step
        cells = []
        for value in values:
            filled = value is not None and (value > floor or (level == 1 and value > low))
            cells.append((color(value), "#") if filled else (None, " "))
        digits = 0 if step >= 1 else 2
        lines.append((f"{low + level * step:>6.{digits}f} |", cells))
    lines.append(("       +" + "-" * len(values), None))
    return lines


def plain(lines):
    """Linhas do painel sem cor, para a página web."""
    return [text + "".join(char for _, char in style) if isinstance(style, list)
            else text for text, style in lines]


def format_screen(lines, width, height, use_color=True):
    """Monta um quadro que cabe no terminal, para redesenhar sem rolar."""
    def paint(text, color):
        return f"\x1b[{color}m{text}\x1b[0m" if color and use_color else text

    rendered = []
    for text, style in lines[:max(1, height - 1)]:
        if isinstance(style, list):
            room = max(0, width - 1 - len(text))
            rendered.append(text + "".join(paint(ch, col) for col, ch in style[:room]))
        else:
            clean = "".join(ch if ch.isprintable() else "?" for ch in text)
            rendered.append(paint(clean[:max(1, width - 1)], style))
    return "\x1b[H" + "".join(line + "\x1b[K\n" for line in rendered) + "\x1b[J"


class Screen:
    """Só escreve quando o quadro muda, no máximo 2 vezes por segundo."""

    def __init__(self, out=None, size=shutil.get_terminal_size):
        self.out = out or sys.stdout
        self.size = size
        self._shown = None
        self._last = float("-inf")
        self.writes = 0

    def __enter__(self):
        self.out.write("\x1b[?1049h\x1b[?25l")  # tela alternativa, sem cursor
        return self

    def __exit__(self, *exc):
        self.out.write("\x1b[?25h\x1b[?1049l")
        self.out.flush()

    def width(self):
        return self.size().columns

    def show(self, lines, now):
        """Devolve em quantos segundos tentar de novo (None = nada pendente)."""
        size = self.size()
        frame = format_screen(lines, size.columns, size.lines)
        if (frame, size) == self._shown:
            return None
        wait = MIN_REDRAW_S - (now - self._last)
        if wait > 0:
            return wait
        self.out.write(frame)
        self.out.flush()
        self._shown, self._last = (frame, size), now
        self.writes += 1
        return None


def setup_console():
    """Liga cores ANSI e UTF-8 e desliga a Edição Rápida.

    Devolve uma função que restaura o console.
    """
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    if os.name != "nt":
        return lambda: None
    import ctypes
    kernel = ctypes.windll.kernel32
    handle = kernel.GetStdHandle(-11)
    mode = ctypes.c_uint32()
    has_mode = kernel.GetConsoleMode(handle, ctypes.byref(mode))
    if has_mode:
        kernel.SetConsoleMode(handle, mode.value | 0x0004)
    # Com uma seleção aberta o Windows bloqueia a escrita e o monitor para.
    input_handle = kernel.GetStdHandle(-10)
    input_mode = ctypes.c_uint32()
    has_input = kernel.GetConsoleMode(input_handle, ctypes.byref(input_mode))
    if has_input:
        kernel.SetConsoleMode(input_handle, without_quick_edit(input_mode.value))
    # Em UTF-8 o netsh não perde caracteres de SSIDs com acento.
    code_page = kernel.GetConsoleOutputCP()
    kernel.SetConsoleOutputCP(65001)

    def restore():
        kernel.SetConsoleOutputCP(code_page)
        if has_mode:
            kernel.SetConsoleMode(handle, mode.value)
        if has_input:
            kernel.SetConsoleMode(input_handle, input_mode.value | EXTENDED_FLAGS)
    return restore

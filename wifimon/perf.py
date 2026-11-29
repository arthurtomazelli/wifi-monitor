"""--perf: mede CPU e memória do próprio programa, e compara com o netsh."""

import io
import os
import time
from datetime import datetime

import psutil

from . import hostmode, netsh, notebook, ui
from .sources import FallbackSource, NetshSource


def _own_cpu(process):
    times = process.cpu_times()
    return times.user + times.system


def _children(process):
    result = {}
    for child in process.children(recursive=True):
        try:
            result[child.pid] = (_own_cpu(child), child.memory_info().rss)
        except psutil.Error:
            pass
    return result


def measure(step, seconds, track_children=False):
    """Roda step() em laço por `seconds` e devolve o consumo."""
    process = psutil.Process()
    netsh_cpu, netsh_count = netsh.child_cpu_seconds, netsh.processes_started
    start_cpu, start = _own_cpu(process), time.monotonic()
    first = _children(process) if track_children else {}
    last = dict(first)
    memory, child_memory, next_sample = [], [], 0
    while time.monotonic() - start < seconds:
        step()
        if time.monotonic() >= next_sample:
            next_sample = time.monotonic() + 5
            memory.append(process.memory_info().rss)
            if track_children:
                current = _children(process)
                last.update(current)
                child_memory.append(sum(rss for _, rss in current.values()))
    elapsed = time.monotonic() - start
    own = _own_cpu(process) - start_cpu
    if track_children:
        last.update(_children(process))
    children = sum(cpu - first.get(pid, (0,))[0] for pid, (cpu, _) in last.items())
    external = netsh.child_cpu_seconds - netsh_cpu
    total = own + children + external
    return {
        "seconds": elapsed, "own": own, "children": children + external,
        "percent": 100 * total / elapsed,
        "memory_mb": sum(memory) / len(memory) / 2**20,
        "child_memory_mb": sum(child_memory) / len(child_memory) / 2**20
        if child_memory else 0,
        "netsh": netsh.processes_started - netsh_count,
    }


def format_table(results):
    lines = [f"{'Fase':<42}{'CPU própria':>12}{'CPU filhos':>12}"
             f"{'% de 1 núcleo':>15}{'Memória':>10}{'netsh':>7}"]
    for label, r in results:
        lines.append(f"{label:<42}{r['own']:>11.3f}s{r['children']:>11.3f}s"
                     f"{r['percent']:>14.3f}%{r['memory_mb']:>8.1f}MB{r['netsh']:>7}")
    return lines


def _null_screen():
    return ui.Screen(io.StringIO(), lambda: os.terminal_size((100, 40)))


def _notebook_phase(config, log_dir, seconds, source, fixed=None):
    monitor = notebook.NotebookMonitor(config, source, log_dir, dry_run=True)
    runner = notebook.Runner(monitor, _null_screen(), events=fixed is None)
    if fixed is None:
        step = runner.step
    else:
        tick = monitor.tick

        def constant(now):
            tick(now)
            return fixed
        monitor.tick = constant
        step = runner.step
    try:
        result = measure(step, seconds)
    finally:
        source.close()
    link = monitor.link
    result["state"] = ("sem leitura: " + monitor.error if link is None
                       else "conectado" if link.connected else "desconectado")
    result["events"] = source.signal_events
    result["source"] = source.name
    return result


def run(mode, config, data_dir, seconds):
    log_dir = data_dir / "perf"
    results, notes = [], []
    if mode == "notebook":
        phases = [("App: WlanAPI, intervalo adaptativo", FallbackSource(), None),
                  ("WlanAPI a cada 1 s", FallbackSource(), 1),
                  ("netsh a cada 1 s", NetshSource(), 1)]
        for label, source, fixed in phases:
            print(f"Medindo por {seconds}s: {label}...", flush=True)
            results.append((label, _notebook_phase(config, log_dir, seconds,
                                                   source, fixed)))
        app, wlan, shell = (r for _, r in results)
        for name, other in (("adaptativo", app), ("WlanAPI a 1 s", wlan)):
            if other["percent"] > 0:
                notes.append(f"netsh a 1 s usa {shell['percent'] / other['percent']:.1f}x "
                             f"a CPU de '{name}' ({shell['percent'] - other['percent']:+.3f} "
                             "ponto percentual)")
            else:
                notes.append(f"'{name}' ficou abaixo da resolução da medição; netsh: "
                             f"{shell['percent']:.3f}%")
        notes.append(f"Estado do Wi-Fi durante a medição: {app['state']} "
                     f"(origem: {app['source']}; eventos de sinal: {app['events']})")
        if app["state"] != "conectado":
            notes.append("Sem conexão, há menos consultas do que no uso real. "
                         "Meça de novo no notebook conectado.")
        notes.append("Não inclui o trabalho do serviço WLAN nem a memória de cada netsh.")
    else:
        print(f"Medindo o modo hotspot por {seconds}s...", flush=True)
        session = hostmode.Session(config, log_dir)
        screen = _null_screen()
        try:
            result = measure(lambda: session.step(screen), seconds, track_children=True)
        finally:
            session.close()
        results.append(("Modo hotspot completo", result))
        notes.append(f"Memória da sessão persistente do PowerShell: "
                     f"{result['child_memory_mb']:.1f} MB (a CPU dela está em 'filhos', "
                     "incluindo a inicialização)")

    report = format_table(results) + notes
    print("\n" + "\n".join(report))
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        with open(data_dir / "perf.txt", "a", encoding="utf-8") as file:
            file.write(f"\n== {datetime.now():%Y-%m-%d %H:%M} | {mode} | "
                       f"{seconds}s por fase ==\n" + "\n".join(report) + "\n")
    except OSError as error:
        print(f"Não consegui salvar perf.txt: {error}")

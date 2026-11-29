"""Decide quando trocar de rede. Sem Windows, sem relógio e sem tela.

Quem chama fornece o instante atual (segundos, monotônico), o papel da rede
atual ("main", "hotspot" ou None) e uma função `scan` que devolve
{papel: Candidate} com o melhor AP visível de cada papel, ou None se falhar.
"""

from dataclasses import dataclass

MAIN = "main"
HOTSPOT = "hotspot"


@dataclass
class Limits:
    weak_dbm: float = -75        # fraco: este valor ou pior
    very_weak_dbm: float = -80   # muito fraco: pior que este valor
    return_dbm: float = -65      # volta à principal: melhor que este valor
    return_margin_db: float = 8  # e pelo menos isto acima do hotspot


@dataclass
class Timings:
    weak_s: float = 8
    very_weak_s: float = 3
    return_s: float = 30
    cooldown_s: float = 20
    rescan_s: float = 2          # intervalo mínimo entre consultas à lista


@dataclass
class Candidate:
    dbm: float
    bssid: str = None


@dataclass
class Result:
    switch_to: str = None
    target: Candidate = None
    reason: str = ""
    status: str = ""
    warning: str = ""
    want_scan: bool = False      # vale pedir uma busca nova ao driver


def poll_interval(dbm, intervals, on_battery=False):
    """Consulta adaptativa: quanto pior o sinal, mais frequente."""
    if dbm is None:
        seconds = intervals["medium_s"]
    elif dbm > -65:
        seconds = intervals["good_s"]
    elif dbm >= -75:
        seconds = intervals["medium_s"]
    else:
        seconds = intervals["weak_s"]
    return seconds * (intervals["battery_factor"] if on_battery else 1)


class Decider:
    def __init__(self, labels, limits=None, timings=None, max_gap_s=5):
        self.labels = labels  # {papel: nome para as mensagens}
        self.limits = limits or Limits()
        self.timings = timings or Timings()
        self.max_gap_s = max_gap_s
        self.cooldown_until = None
        self._last = None
        self._role = None
        self.reset()

    def reset(self):
        """Zera as contagens de tempo (não afeta a espera após uma troca)."""
        self._weak_since = None
        self._very_since = None
        self._return_since = None
        self._next_scan = None
        self._warning = ""

    def switched(self, now):
        """Chamar após qualquer tentativa de troca, mesmo simulada ou falha."""
        self.cooldown_until = now + self.timings.cooldown_s
        self.reset()

    def update(self, now, role, dbm, scan):
        # Leituras interrompidas (suspensão, travamento) não contam como seguidas.
        if self._last is not None and now - self._last > self.max_gap_s:
            self.reset()
        self._last = now
        if role != self._role:
            self.reset()
            self._role = role

        if role is None or dbm is None:
            self.reset()
            return Result(status="sem decisão: desconectado ou fora das redes da casa")

        if self.cooldown_until is not None and now < self.cooldown_until:
            self.reset()
            left = self.cooldown_until - now
            return Result(status=f"aguardando {left:.0f}s após a última troca")

        if role == MAIN:
            result = self._leave_main(now, dbm, scan)
        else:
            result = self._return_to_main(now, dbm, scan)
        result.want_scan = dbm <= self.limits.weak_dbm
        return result

    def _leave_main(self, now, dbm, scan):
        limits, timings = self.limits, self.timings
        if dbm > limits.weak_dbm:
            self.reset()
            return Result(status="sinal suficiente")

        if self._weak_since is None:
            self._weak_since = now
        if dbm < limits.very_weak_dbm:
            if self._very_since is None:
                self._very_since = now
        else:
            self._very_since = None

        weak_for = now - self._weak_since
        very_for = None if self._very_since is None else now - self._very_since
        if very_for is not None and very_for >= timings.very_weak_s:
            reason = f"sinal muito fraco ({dbm:.0f} dBm) por {very_for:.0f}s"
        elif weak_for >= timings.weak_s:
            reason = f"sinal fraco ({dbm:.0f} dBm) por {weak_for:.0f}s"
        else:
            if very_for is not None:
                status = f"muito fraco há {very_for:.0f}s de {timings.very_weak_s:g}s"
            else:
                status = f"fraco há {weak_for:.0f}s de {timings.weak_s:g}s"
            return Result(status=status, warning=self._warning)

        return self._try_leave(now, dbm, reason, scan)

    def _try_leave(self, now, dbm, reason, scan):
        """Só autoriza a troca se o hotspot estiver visível e melhor."""
        if self._next_scan is not None and now < self._next_scan:
            return Result(status=reason, warning=self._warning)
        self._next_scan = now + self.timings.rescan_s

        name = self.labels[HOTSPOT]
        visible = scan()
        target = None if visible is None else visible.get(HOTSPOT)
        if visible is None:
            self._warning = "não foi possível listar as redes; não troquei"
        elif target is None:
            self._warning = f"{name} não está visível; não troquei"
        elif target.dbm <= dbm:
            self._warning = (f"{name} ({target.dbm:.0f} dBm) não está melhor que a "
                             f"rede atual ({dbm:.0f} dBm); não troquei")
        else:
            return Result(switch_to=HOTSPOT, target=target, status="trocando",
                          reason=f"{reason}; destino com {target.dbm:.0f} dBm")
        return Result(status=reason, warning=self._warning)

    def _return_to_main(self, now, dbm, scan):
        limits, timings = self.limits, self.timings
        weak_note = ""
        if dbm <= limits.weak_dbm:
            weak_note = (f"hotspot fraco, mas a volta exige a principal melhor que "
                         f"{limits.return_dbm:g} dBm por {timings.return_s:g}s")

        if self._next_scan is not None and now < self._next_scan:
            return Result(status=self._return_status(now),
                          warning=self._warning or weak_note)
        self._next_scan = now + timings.rescan_s

        visible = scan()
        name = self.labels[MAIN]
        target = None if visible is None else visible.get(MAIN)
        if target is None or target.dbm <= limits.return_dbm:
            self._return_since = None
            self._warning = "" if visible is not None else "não foi possível listar as redes"
            return Result(status=self._return_status(now),
                          warning=self._warning or weak_note)

        if self._return_since is None:
            self._return_since = now
        elapsed = now - self._return_since
        if elapsed < timings.return_s:
            self._warning = ""
            return Result(status=self._return_status(now), warning=weak_note)
        gain = target.dbm - dbm
        if gain <= 0 or gain < limits.return_margin_db:
            self._warning = (f"{name} ({target.dbm:.0f} dBm) não está melhor o "
                             f"bastante que a rede atual ({dbm:.0f} dBm; margem de "
                             f"{limits.return_margin_db:g} dB); não troquei")
            return Result(status=self._return_status(now), warning=self._warning)
        reason = (f"{name} melhor que {limits.return_dbm:g} dBm por {elapsed:.0f}s "
                  f"({target.dbm:.0f} dBm)")
        return Result(switch_to=MAIN, target=target, reason=reason,
                      status="voltando à principal")

    def _return_status(self, now):
        if self._return_since is None:
            return "no hotspot; principal ainda não está boa o bastante"
        elapsed = min(now - self._return_since, self.timings.return_s)
        return f"principal boa há {elapsed:.0f}s de {self.timings.return_s:g}s"

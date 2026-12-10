"""Confere, pela telemetria, se a plataforma chegou onde o último movimento mandou.

Quando uma rotina ou trajetória termina, espera os setpoints pararem de mudar (a volta
ao HOME depois de um "parar" também conta) e compara a posição medida de cada pistão
(Y) com o setpoint dele. Enquanto o erro continua caindo, espera (perto do alvo o PID
chega devagar); só diz "não chegou" quando o erro para de diminuir. O resultado vira o texto do aviso e fica em `last`, que a
rota /motion/status devolve (o MCP usa para responder "chegou?").

Opcionais (.env):
  STEWART_ARRIVE_TOL_MM   erro máximo por pistão para contar como chegou (padrão 5 mm)
  STEWART_ARRIVE_WAIT_S   espera máxima, mesmo com o erro ainda caindo (padrão 30 s)
"""
from __future__ import annotations

import os
from typing import Optional

QUIET_S = 0.5      # setpoints parados há esse tempo = o movimento acabou de verdade
SETTLE_S = 1.0     # depois disso, dá esse tempo aos pistões antes da primeira conferência
FRESH_S = 1.0      # telemetria mais velha que isso não serve para conferir
GIVE_UP_S = 15.0   # setpoints nunca param (outro controle assumiu): desiste sem conferir
STALL_S = 3.0      # erro sem cair esse tempo = os pistões pararam onde estão
PROGRESS_MM = 0.2  # queda mínima do erro para contar como "ainda chegando"
NO_DATA_S = 6.0    # sem telemetria por esse tempo depois do fim: avisa sem conferir

ROUTINE_TITLES = {
    "heave_pitch": "Onda",
    "circle_xy": "Círculo XY",
    "helix": "Hélice",
}


def _mm(v: float) -> str:
    return f"{abs(v):.1f}".replace(".", ",")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def routine_title(status: dict) -> str:
    routine = status.get("routine")
    if routine == "trajectory":
        return status.get("name") or "trajetória"
    if routine == "sine_axis":
        return f"Senoide em {(status.get('params') or {}).get('axis') or '?'}"
    return ROUTINE_TITLES.get(routine or "", routine or "rotina")


def _base(status: dict) -> tuple[str, str]:
    """(o que terminou, onde deveria estar): 'Plataforma chegou na pose' etc."""
    title = routine_title(status)
    outcome = status.get("outcome") or "done"
    if outcome == "stopped":
        return f"⏹️ '{title}' foi interrompida", "no home"
    if outcome in ("failed", "error"):
        return f"⚠️ '{title}' parou no meio (pose inválida ou falha no envio serial)", ""
    if status.get("routine") == "trajectory":
        if title.startswith("home"):
            return "🏠 Volta ao home terminou", "no home"
        if title.startswith("pose e volta"):
            return "✅ Pose feita e volta ao home terminou", "no home"
        if title.startswith("pose"):
            return "✅ Movimento até a pose terminou", "na pose"
        return f"✅ Trajetória '{title}' terminou", "no ponto final"
    return f"✅ Rotina '{title}' terminou", "no home"


def describe(status: dict, arrived: Optional[bool], errors: list[Optional[float]], tol: float) -> str:
    head, where = _base(status)
    if arrived is None:
        return f"{head} (sem telemetria para conferir a posição)."
    known = [(i, e) for i, e in enumerate(errors) if e is not None]
    worst = max((abs(e) for _, e in known), default=0.0)
    if not where:  # parou no meio: só diz se os pistões acompanharam o último setpoint
        if arrived:
            return f"{head}; os pistões estão no último setpoint (erro máx. {_mm(worst)} mm)."
        off = sorted((x for x in known if abs(x[1]) > tol), key=lambda x: -abs(x[1]))
        parts = [f"P{i + 1} a {_mm(e)} mm" for i, e in off[:3]]
        return f"{head}; pistões longe do último setpoint: {'; '.join(parts)}."
    if arrived:
        if status.get("routine") == "trajectory" and head.startswith("✅ Movimento até a pose"):
            return f"✅ Plataforma chegou na pose (conferido: erro máx. {_mm(worst)} mm)."
        if head.startswith("🏠"):
            return f"🏠 Plataforma no home (conferido: erro máx. {_mm(worst)} mm)."
        return f"{head}; plataforma {where} (erro máx. {_mm(worst)} mm)."
    off = sorted((x for x in known if abs(x[1]) > tol), key=lambda x: -abs(x[1]))
    parts = [f"P{i + 1} ficou {_mm(e)} mm {'mais estendido' if e > 0 else 'mais recolhido'}" for i, e in off[:3]]
    head = head.replace("✅", "⚠️").replace("🏠", "⚠️")
    return f"{head}, mas a plataforma não chegou {where}: {'; '.join(parts)} (tolerância {_mm(tol)} mm)."


class ArrivalWatcher:
    def __init__(self):
        self.tol_mm = _env_float("STEWART_ARRIVE_TOL_MM", 5.0)
        self.wait_s = _env_float("STEWART_ARRIVE_WAIT_S", 30.0)
        self.last: Optional[dict] = None
        self._running: Optional[dict] = None
        self._pending: Optional[dict] = None

    @property
    def pending(self) -> bool:
        return self._pending is not None

    def check(self, now: float, state: dict) -> Optional[dict]:
        """Chamar a cada ~1 s. Devolve o resultado (uma vez) quando um movimento terminou e foi conferido."""
        r = state.get("routine") or {}
        if r.get("running"):
            self._running = r
            self._pending = None
            return None
        if self._running is not None:
            # status atual (sem 'running') traz como terminou; o guardado traz o nome/parâmetros
            self._pending = {"status": {**self._running, **r}, "since": now, "best": None, "progress_at": now}
            self._running = None
        if self._pending is None:
            return None

        status = self._pending["status"]
        if status.get("outcome") == "aborted":  # emergência: o aviso dela já basta
            self._pending = None
            return None

        sp_ts = float(state.get("sp_cmd_ts") or 0.0)
        quiet_since = max(self._pending["since"], sp_ts + QUIET_S)
        if now < quiet_since:
            if now - self._pending["since"] < GIVE_UP_S:
                return None
            return self._done(now, status, None, [])

        if now < sp_ts + QUIET_S + SETTLE_S:  # setpoints parados há pouco: pistões ainda assentando
            return None
        p = self._pending
        track = state.get("track")
        fresh = bool(track) and now - track["ts"] < FRESH_S and track["ts"] >= sp_ts
        errors: list[Optional[float]] = []
        known: list[float] = []
        if fresh:
            errors = [None if sp is None else float(y) - float(sp) for y, sp in zip(track["Y"], track["sp"])]
            known = [abs(e) for e in errors if e is not None]
        if known:
            worst = max(known)
            if worst <= self.tol_mm:
                return self._done(now, status, True, errors)
            if p["best"] is None or worst < p["best"] - PROGRESS_MM:
                p["best"], p["progress_at"] = worst, now  # ainda chegando
            elif now - p["progress_at"] >= STALL_S:
                return self._done(now, status, False, errors)  # parou longe do alvo
        if not known:
            return self._done(now, status, None, errors) if now - quiet_since >= NO_DATA_S else None
        if now - quiet_since < self.wait_s:
            return None
        return self._done(now, status, False, errors)

    def _done(self, now: float, status: dict, arrived: Optional[bool], errors: list) -> dict:
        self._pending = None
        known = [abs(e) for e in errors if e is not None]
        self.last = {
            "name": routine_title(status),
            "routine": status.get("routine"),
            "outcome": status.get("outcome") or "done",
            "arrived": arrived,
            "max_error_mm": round(max(known), 2) if known else None,
            "errors_mm": [None if e is None else round(e, 2) for e in errors],
            "tolerance_mm": self.tol_mm,
            "at": now,
            "text": describe(status, arrived, errors, self.tol_mm),
        }
        return self.last

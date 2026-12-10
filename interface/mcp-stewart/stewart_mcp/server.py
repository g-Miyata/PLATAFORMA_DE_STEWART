"""
Servidor MCP da Plataforma de Stewart.

Consulta o estado da bancada e comanda rotinas e poses pela API do backend
(interface/backend/app.py, padrão http://127.0.0.1:8001). Toda ordem de movimento
passa antes pela checagem do backend (/motion/check ou trajetória em dry_run):
nada que estoure o alcance, os limites da mecânica ou a velocidade dos atuadores
chega à bancada.

Transportes: stdio (padrão) ou HTTP com --http, para um agente em outra máquina
(ex.: Hermes num servidor) alcançar a bancada; no HTTP, STEWART_MCP_TOKEN é exigido.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import math
import os
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field
from mcp.server.transport_security import TransportSecuritySettings

from .client import StewartClient, StewartError

logging.getLogger("httpx").setLevel(logging.WARNING)

# Alvo das sugestões: abaixo dos ~12 mm/s que os atuadores sustentam, com folga
# (o mesmo KIOSK_MAX_SPEED do modo vitrine). O backend recusa acima de 12.
SAFE_SPEED_MM_S = 10.0
MIN_HZ = 0.05
DURATION_CHOICES_S = [15, 30, 60, 120]
MIN_DURATION_S, MAX_DURATION_S = 5.0, 600.0
AXES = ("x", "y", "z", "roll", "pitch", "yaw")

mcp = MCPServer(
    "stewart",
    instructions=(
        "Controla a Plataforma de Stewart (6 atuadores lineares) do usuário. Responda em português, curto.\n"
        "- Estado (ligada, pose, rotina em andamento, se o último movimento chegou): status.\n"
        "- Rotinas prontas: list_routines. Quando o usuário pedir uma rotina sem dizer duração ou intensidade, "
        "chame routine_options e pergunte com botões (ferramenta clarify): uma pergunta para a intensidade "
        "(as opções que routine_options devolveu) e outra para a duração (durations_s). "
        "Nunca invente amplitude ou frequência fora do que routine_options/list_routines mostram; "
        "start_routine confere tudo de novo e recusa o que não cabe, dizendo o máximo possível.\n"
        "- Pose fixa ('inclina 5° em pitch', 'sobe 3 cm'): move_to. Translações em mm (cm × 10), ângulos em graus, "
        "sempre em relação ao home (pose de repouso); eixos não citados voltam a 0. Sai da pose atual, sem passar pelo home. "
        "Pedidos relativos ('inclina mais 2°', 'agora sobe mais 1 cm'): leia a pose em status e some. "
        "Para conferir sem mover: check_pose.\n"
        "- Várias poses em seguida ('pitch 5°, segura 3 s, depois roll -4°, depois volta'): sequence, numa chamada só, "
        "com hold_s em cada pose e return_home se o usuário quiser terminar no home.\n"
        "- 'para' → stop (volta ao home suavemente). 'emergência', 'para tudo' ou qualquer risco → emergency_stop "
        "(congela os atuadores onde estão).\n"
        "- move_to, sequence e start_routine respondem quando o movimento começa. O fim chega sozinho como aviso "
        "no Telegram/WhatsApp, conferido pela telemetria. Se perguntarem 'chegou?', veja ultimo_movimento em status "
        "(chegou true/false, erro_max_mm).\n"
        "Se a bancada não estiver conectada, diga isso; só chame connect se o usuário pedir para conectar."
    ),
)

_client: StewartClient | None = None
_home_z: float | None = None


def api() -> StewartClient:
    global _client
    if _client is None:
        _client = StewartClient()
    return _client


async def home_z() -> float:
    global _home_z
    if _home_z is None:
        _home_z = float((await api().get("/limits"))["home_z"])
    return _home_z


def _r(v: Any, nd: int = 1) -> Any:
    return round(float(v), nd) if isinstance(v, (int, float)) else v


# ---------------------------------------------------------------- catálogo de rotinas
@dataclass
class Param:
    name: str  # campo do MotionRequest no backend
    label: str
    unit: str
    min: float
    max: float
    default: float
    amplitude: bool = True  # escala com a intensidade


@dataclass
class Routine:
    key: str
    title: str
    description: str
    base: dict[str, Any]
    params: list[Param]
    hz: float = 0.2
    hz_max: float = 1.5
    aliases: list[str] = field(default_factory=list)


def _mm(name: str, label: str, default: float, lo: float, hi: float) -> Param:
    return Param(name, label, "mm", lo, hi, default)


def _deg(name: str, label: str, default: float, lo: float, hi: float) -> Param:
    return Param(name, label, "°", lo, hi, default)


# Mesmos presets da tela Rotinas (web/src/features/routines/routines.ts), mais x, y e yaw.
ROUTINES: dict[str, Routine] = {r.key: r for r in [
    Routine("onda", "Onda (heave + pitch)", "Sobe/desce e inclina para frente/trás defasados de 90°, como um barco.",
            {"routine": "heave_pitch"}, [_mm("amp", "Amplitude em Z", 8, 2, 25), _deg("ay", "Amplitude de pitch", 2.5, 0.5, 8)],
            hz_max=0.8, aliases=["heave_pitch", "ondas", "mar", "barco"]),
    Routine("senoide_z", "Senoide vertical (Z)", "Sobe e desce em torno do home.",
            {"routine": "sine_axis", "axis": "z"}, [_mm("amp", "Amplitude", 10, 2, 40)],
            aliases=["sine_z", "vertical", "heave", "sobe e desce"]),
    Routine("senoide_pitch", "Senoide de pitch", "Inclina para frente e para trás.",
            {"routine": "sine_axis", "axis": "pitch"}, [_deg("amp", "Amplitude", 3, 0.5, 10)],
            hz_max=0.8, aliases=["sine_pitch", "pitch", "arfagem"]),
    Routine("senoide_roll", "Senoide de roll", "Inclina para os lados.",
            {"routine": "sine_axis", "axis": "roll"}, [_deg("amp", "Amplitude", 3, 0.5, 10)],
            hz_max=0.8, aliases=["sine_roll", "roll", "rolagem", "balanço"]),
    Routine("senoide_yaw", "Senoide de yaw", "Gira para um lado e para o outro em torno do eixo vertical.",
            {"routine": "sine_axis", "axis": "yaw"}, [_deg("amp", "Amplitude", 5, 0.5, 15)],
            hz_max=0.8, aliases=["sine_yaw", "yaw", "guinada", "giro"]),
    Routine("senoide_x", "Senoide em X", "Vai e volta para frente e para trás.",
            {"routine": "sine_axis", "axis": "x"}, [_mm("amp", "Amplitude", 10, 2, 40)],
            aliases=["sine_x", "surge"]),
    Routine("senoide_y", "Senoide em Y", "Vai e volta para os lados.",
            {"routine": "sine_axis", "axis": "y"}, [_mm("amp", "Amplitude", 10, 2, 40)],
            aliases=["sine_y", "sway"]),
    Routine("circulo", "Círculo XY", "Percorre um círculo (ou elipse) no plano horizontal.",
            {"routine": "circle_xy"}, [_mm("ax", "Raio em X", 15, 2, 40), _mm("ay", "Raio em Y", 15, 2, 40)],
            aliases=["circle_xy", "circulo xy", "círculo"]),
    Routine("helice", "Hélice", "Círculo em XY subindo e descendo em Z.",
            {"routine": "helix"},
            [_mm("ax", "Raio em X", 15, 2, 40), _mm("ay", "Raio em Y", 15, 2, 40), _mm("z_amp_mm", "Amplitude em Z", 8, 2, 30),
             Param("z_cycles", "Ciclos em Z por volta", "", 0.5, 4, 1, amplitude=False)],
            aliases=["helix", "hélice", "parafuso", "espiral"]),
]}

INTENSITIES = {"suave": 0.5, "media": 1.0, "forte": 1.6}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.strip().lower())
    return "".join(c for c in s if not unicodedata.combining(c)).replace("-", "_")


def find_routine(name: str) -> Routine:
    key = _norm(name)
    for r in ROUTINES.values():
        if key == _norm(r.key) or key in (_norm(a) for a in r.aliases):
            return r
    raise StewartError(f"Rotina '{name}' não existe. Opções: {', '.join(ROUTINES)}.")


def _intensity(name: str | None) -> float | None:
    if name is None:
        return None
    k = _norm(name)
    if k not in INTENSITIES:
        raise StewartError(f"Intensidade '{name}' não existe. Use: suave, media ou forte.")
    return INTENSITIES[k]


def build_params(r: Routine, factor: float | None, overrides: dict[str, float | None]) -> dict[str, float]:
    values: dict[str, float] = {}
    for p in r.params:
        v = p.default * factor if (factor is not None and p.amplitude) else p.default
        values[p.name] = min(max(v, p.min), p.max)
    for p in r.params:
        v = overrides.get(p.name)
        if v is None:
            continue
        if not p.min <= v <= p.max:
            raise StewartError(f"{p.label} de {v:g} {p.unit} está fora da faixa da rotina ({p.min:g} a {p.max:g} {p.unit}).")
        values[p.name] = float(v)
    return values


async def check(req: dict[str, Any]) -> dict[str, Any]:
    return await api().post("/motion/check", req)


async def fit_speed(req: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reduz a frequência até a velocidade de pico das pernas ficar abaixo de SAFE_SPEED_MM_S
    (a velocidade escala linearmente com a frequência, mesma conta do modo vitrine)."""
    res = await check(req)
    peak = res["peak_speed_mm_s"]
    if peak > SAFE_SPEED_MM_S:
        req = {**req, "hz": math.floor(req["hz"] * SAFE_SPEED_MM_S / peak * 0.95 * 100) / 100}
        res = await check(req)
    return req, res


def refusal(r: Routine, req: dict[str, Any], res: dict[str, Any]) -> str:
    """Frase dizendo por que a rotina não cabe e o que caberia."""
    parts = []
    if res.get("clamped_axes"):
        reach = res["reach"]
        lim = ", ".join(
            f"{a} de {reach[a][0]:.0f} a {reach[a][1]:.0f} {'mm' if a in ('x', 'y', 'z') else '°'}"
            for a in res["clamped_axes"]
        )
        parts.append(f"a amplitude passa do alcance da bancada ({lim} a partir do home)")
    if res.get("reason"):
        parts.append(f"pose fora dos limites: {res['reason']}")
    if res["peak_speed_mm_s"] > res["speed_limit_mm_s"]:
        hz_ok = res.get("hz_max")
        sug = f"; com essa amplitude, até {hz_ok:.2f} Hz" if hz_ok and hz_ok >= MIN_HZ else ""
        parts.append(
            f"as pernas teriam de andar a {res['peak_speed_mm_s']:.1f} mm/s e os atuadores sustentam "
            f"~{res['speed_limit_mm_s']:.0f} mm/s{sug}"
        )
    return f"{r.title} com esses parâmetros não cabe: " + "; ".join(parts) + "."


def describe(r: Routine, params: dict[str, float], hz: float) -> str:
    bits = [f"{p.label.lower()} {params[p.name]:g}{(' ' + p.unit) if p.unit not in ('°', '') else p.unit}"
            for p in r.params]
    return f"{', '.join(bits)}, {hz:g} Hz (um ciclo a cada {1 / hz:.1f} s)"


def routine_title(motion: dict[str, Any]) -> str:
    """Nome amigável da rotina em andamento (status do backend)."""
    if motion.get("routine") == "trajectory":
        return motion.get("name") or "trajetória"
    params = motion.get("params") or {}
    for r in ROUTINES.values():
        if r.base.get("routine") == motion.get("routine") and r.base.get("axis") == params.get("axis"):
            return r.title
    return str(motion.get("routine"))


# ---------------------------------------------------------------- estado
@mcp.tool()
async def status() -> dict[str, Any]:
    """Estado da bancada: conectada/ligada, pose atual em relação ao home, rotina em andamento,
    motion cueing e calibração."""
    a = api()
    serial, tele, motion, cueing, calib, hz0 = await asyncio.gather(
        a.get("/serial/status"), a.get("/telemetry"), a.get("/motion/status"),
        a.get("/cueing/status"), a.get("/calibration/status"), home_z(),
    )
    age = serial.get("telemetry_age_s")
    out: dict[str, Any] = {
        "conectada": serial["connected"],
        "porta": serial.get("port"),
        "simulador": serial.get("simulated", False),
        "ligada": bool(serial["connected"] and age is not None and age < 2.0),
        "telemetria_ha_s": age,
    }
    pose = tele.get("pose") if serial["connected"] else None
    if pose:
        out["pose"] = {
            "x_mm": _r(pose["x"]), "y_mm": _r(pose["y"]), "z_mm": _r(pose["z"] - hz0),
            "roll_deg": _r(pose["roll"]), "pitch_deg": _r(pose["pitch"]), "yaw_deg": _r(pose["yaw"]),
        }
    if serial["connected"] and tele.get("Y"):
        out["cursos_mm"] = [_r(y) for y in tele["Y"]]
    if motion.get("running"):
        out["rotina"] = {
            "nome": routine_title(motion),
            "parametros": motion.get("params"),
            "decorrido_s": _r(motion.get("elapsed", 0)),
            "duracao_s": _r(motion.get("duration_s") or (motion.get("params") or {}).get("duration_s")),
        }
    else:
        out["rotina"] = None
    last = motion.get("last_result")
    if last:
        # conferido pela telemetria: posição medida de cada pistão × setpoint, após assentar
        out["ultimo_movimento"] = {
            "nome": last.get("name"),
            "como_terminou": {"done": "completo", "stopped": "interrompido", "failed": "parou no meio",
                              "error": "erro"}.get(last.get("outcome"), last.get("outcome")),
            "chegou": last.get("arrived"),  # None = sem telemetria para conferir
            "erro_max_mm": last.get("max_error_mm"),
            "resumo": last.get("text"),
            "ha_s": _r(time.time() - last["at"]) if last.get("at") else None,
        }
    if cueing.get("mode") not in (None, "off"):
        out["motion_cueing"] = cueing.get("mode")
    if calib.get("running"):
        out["calibrando"] = calib.get("label") or True
    return out


@mcp.tool()
async def get_limits() -> dict[str, Any]:
    """Alcance de cada eixo a partir do home (cada eixo sozinho; combinações valem menos)
    e a inclinação máxima."""
    lim = await api().get("/limits")
    return {
        "alcance": {a: [_r(lo), _r(hi)] for a, (lo, hi) in lim["reach"].items()},
        "unidades": "x, y, z em mm; roll, pitch, yaw em graus",
        "inclinacao_max_deg": _r(lim["tilt_deg"]),
        "velocidade_atuadores_mm_s": 12,
    }


# ---------------------------------------------------------------- rotinas
@mcp.tool()
async def list_routines() -> list[dict[str, Any]]:
    """Rotinas prontas, com os parâmetros de cada uma (faixa e padrão)."""
    return [
        {
            "rotina": r.key,
            "titulo": r.title,
            "descricao": r.description,
            "apelidos": r.aliases,
            "parametros": [
                {"nome": p.name, "rotulo": p.label, "unidade": p.unit, "min": p.min, "max": p.max, "padrao": p.default}
                for p in r.params
            ],
            "hz_padrao": r.hz,
        }
        for r in ROUTINES.values()
    ]


@mcp.tool()
async def routine_options(routine: str) -> dict[str, Any]:
    """Opções seguras para oferecer como botões: intensidades (suave/media/forte, já com a
    frequência ajustada à velocidade dos atuadores) e durações. Só lista o que cabe."""
    r = find_routine(routine)
    options = []
    for name, factor in INTENSITIES.items():
        params = build_params(r, factor, {})
        req, res = await fit_speed({**r.base, **params, "hz": r.hz, "duration_s": 30})
        if res["valid"] and req["hz"] >= MIN_HZ:
            options.append({
                "intensidade": name,
                "botao": f"{name.capitalize() if name != 'media' else 'Média'}: {describe(r, params, req['hz'])}",
                "parametros": params,
                "hz": req["hz"],
                "pico_mm_s": res["peak_speed_mm_s"],
            })
    if not options:
        raise StewartError(f"Nenhuma intensidade de {r.title} cabe nos limites atuais.")
    return {
        "rotina": r.key,
        "titulo": r.title,
        "intensidades": options,
        "duracoes_s": DURATION_CHOICES_S,
        "dica": "Pergunte com clarify: intensidade (até 3 opções) e duração (15 s, 30 s, 1 min, 2 min). "
                "Depois chame start_routine com rotina, intensidade e duration_s.",
    }


@mcp.tool()
async def start_routine(
    routine: str,
    duration_s: float,
    intensity: Literal["suave", "media", "forte"] | None = None,
    amp: float | None = None,
    ax: float | None = None,
    ay: float | None = None,
    z_amp_mm: float | None = None,
    z_cycles: float | None = None,
    hz: float | None = None,
) -> dict[str, Any]:
    """Inicia uma rotina (nome ou apelido de list_routines). intensity escala as amplitudes padrão;
    amp/ax/ay/z_amp_mm/z_cycles sobrescrevem (nomes e faixas em list_routines). Sem hz, usa a
    frequência padrão reduzida até caber na velocidade dos atuadores. Recusa o que não cabe.
    A bancada vai primeiro ao home e a rotina entra e sai com rampa suave."""
    r = find_routine(routine)
    if not MIN_DURATION_S <= duration_s <= MAX_DURATION_S:
        raise StewartError(f"Duração precisa ficar entre {MIN_DURATION_S:.0f} e {MAX_DURATION_S:.0f} s.")
    params = build_params(r, _intensity(intensity), {"amp": amp, "ax": ax, "ay": ay, "z_amp_mm": z_amp_mm, "z_cycles": z_cycles})
    req: dict[str, Any] = {**r.base, **params, "duration_s": float(duration_s)}
    if hz is None:
        req, res = await fit_speed({**req, "hz": r.hz})
        if req["hz"] < MIN_HZ:
            raise StewartError(f"{r.title} com essa amplitude só caberia abaixo de {MIN_HZ} Hz. Diminua a amplitude.")
    else:
        if not MIN_HZ <= hz <= r.hz_max:
            raise StewartError(f"Frequência precisa ficar entre {MIN_HZ} e {r.hz_max} Hz para {r.title}.")
        req["hz"] = float(hz)
        res = await check(req)
    if not res["valid"]:
        raise StewartError(refusal(r, req, res))
    await api().post("/motion/start", req)
    return {
        "iniciada": r.title,
        "resumo": describe(r, params, req["hz"]),
        "duracao_s": req["duration_s"],
        "pico_pernas_mm_s": res["peak_speed_mm_s"],
        "obs": "Vai ao home (~1 s) e começa com rampa suave. Use stop para parar antes.",
    }


# ---------------------------------------------------------------- poses
def _smooth_track(start: dict[str, float], end: dict[str, float], t0: float, T: float, n: int = 40) -> list[dict[str, float]]:
    out = []
    for i in range(1, n + 1):
        u = i / n
        s = u * u * (3 - 2 * u)  # smoothstep: parte e chega com velocidade zero
        out.append({"t": round(t0 + u * T, 4), **{k: start[k] + (end[k] - start[k]) * s for k in AXES}})
    return out


async def _target(x_mm: float, y_mm: float, z_mm: float, roll_deg: float, pitch_deg: float, yaw_deg: float):
    z0 = await home_z()
    home = {"x": 0.0, "y": 0.0, "z": z0, "roll": 0.0, "pitch": 0.0, "yaw": 0.0}
    target = {"x": x_mm, "y": y_mm, "z": z0 + z_mm, "roll": roll_deg, "pitch": pitch_deg, "yaw": yaw_deg}
    return home, target


@mcp.tool()
async def check_pose(
    x_mm: float = 0, y_mm: float = 0, z_mm: float = 0,
    roll_deg: float = 0, pitch_deg: float = 0, yaw_deg: float = 0,
) -> dict[str, Any]:
    """Confere se uma pose (em relação ao home) cabe na bancada, sem mover."""
    _, target = await _target(x_mm, y_mm, z_mm, roll_deg, pitch_deg, yaw_deg)
    res = await api().post("/calculate", target)
    out: dict[str, Any] = {"valida": res["valid"]}
    if not res["valid"]:
        out["motivo"] = res.get("reason")
        out["alcance"] = (await get_limits())["alcance"]
    out["cursos_pct"] = [_r(a["percentage"]) for a in res["actuators"]]
    return out


MIN_SEGMENT_S = 1.0
MAX_STEPS = 20
MAX_SEQUENCE_S = 600.0


class PoseStep(BaseModel):
    """Uma pose da sequência, em relação ao home, e quanto tempo ficar nela."""
    x_mm: float = 0
    y_mm: float = 0
    z_mm: float = 0
    roll_deg: float = 0
    pitch_deg: float = 0
    yaw_deg: float = 0
    hold_s: float = Field(1.0, ge=0, le=600, description="Tempo parado nesta pose antes da próxima")


def _relative(p: dict[str, float], z0: float) -> dict[str, float]:
    return {k: _r(v) for k, v in {"x_mm": p["x"], "y_mm": p["y"], "z_mm": p["z"] - z0, "roll_deg": p["roll"],
                                   "pitch_deg": p["pitch"], "yaw_deg": p["yaw"]}.items() if abs(v) >= 0.05}


async def _can_start_here(first: dict[str, float]) -> bool:
    """Dá para partir da pose atual até first? O backend decide (dry_run com from_current):
    precisa da bancada conectada, de telemetria fresca e da pose medida dentro da área segura
    (ao ligar, os atuadores costumam estar recolhidos, fora dela)."""
    try:
        await api().post("/motion/trajectory", {"samples": [{"t": 0.0, **first}, {"t": 0.1, **first}],
                                                "dry_run": True, "from_current": True})
        return True
    except StewartError:
        return False


async def _segment_time(a: dict[str, float], b: dict[str, float]) -> float:
    """Tempo do trecho a→b (smoothstep) para as pernas ficarem em SAFE_SPEED_MM_S."""
    if all(abs(a[k] - b[k]) < 1e-6 for k in AXES):
        return 0.0
    probe = await api().post("/motion/trajectory", {"samples": [{"t": 0.0, **a}, *_smooth_track(a, b, 0.0, 1.0)], "dry_run": True})
    # a velocidade de pico escala com 1/T
    return max(MIN_SEGMENT_S, math.ceil(probe["peak_speed_mm_s"] / SAFE_SPEED_MM_S * 10) / 10)


async def _validate_step(i: int | None, target: dict[str, float]) -> None:
    calc = await api().post("/calculate", target)
    if not calc["valid"]:
        where = f"Pose {i}" if i is not None else "Essa pose"
        raise StewartError(f"{where} não cabe na bancada: {calc.get('reason') or 'fora dos limites'}. "
                           "Use get_limits para ver o alcance de cada eixo.")


async def _run_poses(targets: list[tuple[dict[str, float], float]], return_home: bool, name: str) -> dict[str, Any]:
    """Monta e manda uma trajetória que passa pelas poses em ordem (parando em cada uma).
    Parte da pose atual quando há telemetria fresca; senão, do home."""
    z0 = await home_z()
    home = {"x": 0.0, "y": 0.0, "z": z0, "roll": 0.0, "pitch": 0.0, "yaw": 0.0}
    for i, (target, _) in enumerate(targets, 1):
        await _validate_step(i if len(targets) > 1 else None, target)
    from_current = await _can_start_here(targets[0][0])
    samples: list[dict[str, float]] = []
    t = 0.0
    prev = None
    if not from_current:  # o backend leva ao home antes; a trilha sai do home
        samples.append({"t": 0.0, **home})
        prev = home
    for target, hold in targets:
        if prev is None:
            samples.append({"t": 0.0, **target})  # o backend acrescenta a aproximação a partir da pose atual
        else:
            T = await _segment_time(prev, target)
            if T:
                samples += _smooth_track(prev, target, t, T)
                t += T
        if hold:
            t += hold
            samples.append({"t": round(t, 4), **target})
        prev = target
    if return_home:
        T = await _segment_time(prev, home)
        if T:
            samples += _smooth_track(prev, home, t, T)
            t += T
    if len(samples) < 2:
        samples.append({"t": round(t + 0.1, 4), **prev})
    if samples[-1]["t"] > MAX_SEQUENCE_S:
        raise StewartError(f"A sequência daria {samples[-1]['t']:.0f} s; o máximo é {MAX_SEQUENCE_S:.0f} s.")
    started = await api().post("/motion/trajectory", {"samples": samples, "name": name, "from_current": from_current})
    extra = started.get("approach_s", 0.0) if from_current else 2.7  # home + aproximação do backend
    return {
        "partiu_de": "pose atual" if from_current else "home (pose atual desconhecida ou fora da área segura)",
        "duracao_total_s": _r(started["duration_s"] + (0 if from_current else extra)),
        "aproximacao_s": _r(extra) if from_current else None,
        "pico_pernas_mm_s": _r(started["peak_speed_mm_s"]),
        "termina": "no home" if return_home else "parada na última pose, até a próxima ordem",
    }


@mcp.tool()
async def move_to(
    x_mm: float = 0, y_mm: float = 0, z_mm: float = 0,
    roll_deg: float = 0, pitch_deg: float = 0, yaw_deg: float = 0,
    hold_s: float | None = None,
) -> dict[str, Any]:
    """Leva a plataforma a uma pose fixa em relação ao home (mm e graus; eixos omitidos = 0) e
    para lá. Sai da pose em que está agora, sem passar pelo home, numa velocidade que os
    atuadores aguentam. Com hold_s, fica esse tempo e volta ao home. Recusa poses fora dos limites
    sem mover nada."""
    if hold_s is not None and not 0 < hold_s <= 600:
        raise StewartError("hold_s precisa ficar entre 0 e 600 s.")
    _, target = await _target(x_mm, y_mm, z_mm, roll_deg, pitch_deg, yaw_deg)
    out = await _run_poses([(target, hold_s or 0.0)], bool(hold_s), "pose e volta" if hold_s else "pose")
    z0 = await home_z()
    return {"indo_para": _relative(target, z0) or "home", **out}


@mcp.tool()
async def sequence(steps: list[PoseStep], return_home: bool = False) -> dict[str, Any]:
    """Passa por várias poses em ordem, sem voltar ao home entre elas: vai de uma à outra
    suavemente, para em cada uma por hold_s e segue. Começa da pose atual. Com return_home,
    termina no home; senão fica na última pose. Confere todas as poses e o caminho entre elas
    antes de mover; se algo não couber, recusa a sequência inteira dizendo qual pose."""
    if not 1 <= len(steps) <= MAX_STEPS:
        raise StewartError(f"Mande de 1 a {MAX_STEPS} poses.")
    targets = []
    for st in steps:
        _, target = await _target(st.x_mm, st.y_mm, st.z_mm, st.roll_deg, st.pitch_deg, st.yaw_deg)
        targets.append((target, float(st.hold_s)))
    out = await _run_poses(targets, return_home, f"sequência de {len(steps)} poses")
    return {"poses": len(steps), **out}


@mcp.tool()
async def go_home() -> str:
    """Volta suavemente para o home (pose de repouso). Para a rotina em andamento, se houver."""
    motion = await api().get("/motion/status")
    if motion.get("running"):
        await api().post("/motion/stop")
        return "Rotina parada; voltando ao home."
    z0 = await home_z()
    home = {"x": 0.0, "y": 0.0, "z": z0, "roll": 0.0, "pitch": 0.0, "yaw": 0.0}
    from_current = await _can_start_here(home)
    await api().post("/motion/trajectory", {"samples": [{"t": 0.0, **home}, {"t": 0.5, **home}],
                                            "name": "home", "from_current": from_current})
    return "Voltando ao home."


@mcp.tool()
async def stop() -> str:
    """Para a rotina ou trajetória em andamento e volta suavemente ao home."""
    motion = await api().get("/motion/status")
    if not motion.get("running"):
        return "Nenhuma rotina em andamento."
    await api().post("/motion/stop")
    return f"Parei '{routine_title(motion)}' e estou voltando ao home."


@mcp.tool()
async def emergency_stop() -> dict[str, Any]:
    """PARADA DE EMERGÊNCIA: interrompe rotina, cueing e calibração e congela os atuadores
    onde estão (não volta ao home)."""
    res = await api().post("/emergency-stop")
    return {"parada": True, "cursos_congelados_mm": res.get("held_mm")}


# ---------------------------------------------------------------- conexão
@mcp.tool()
async def list_ports() -> list[dict[str, Any]]:
    """Portas seriais vistas pelo backend (inclui SIMULADOR, a bancada virtual)."""
    ports = (await api().get("/serial/ports"))["ports"]
    return [{"porta": p["device"], "descricao": p.get("description"), "esp32": p.get("is_esp32", False)} for p in ports]


@mcp.tool()
async def connect(port: str | None = None) -> str:
    """Conecta na bancada. Sem port, escolhe a única porta reconhecida como ESP32.
    Use port='SIMULADOR' para a bancada virtual."""
    serial = await api().get("/serial/status")
    if serial["connected"]:
        return f"Já conectada em {serial['port']}."
    if port is None:
        ports = (await api().get("/serial/ports"))["ports"]
        esp = [p["device"] for p in ports if p.get("is_esp32")]
        if len(esp) != 1:
            names = ", ".join(p["device"] for p in ports) or "nenhuma"
            raise StewartError(f"Não sei qual porta é a bancada (ESP32 encontrados: {len(esp)}). Portas: {names}.")
        port = esp[0]
    await api().post("/serial/open", {"port": port})
    return f"Conectada em {port}."


# ---------------------------------------------------------------- entrada
class _BearerAuth:
    """ASGI: exige Authorization: Bearer <token> nas requisições HTTP."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            got = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not hmac.compare_digest(got, self.expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await self.app(scope, receive, send)


def main() -> None:
    ap = argparse.ArgumentParser(prog="stewart-mcp", description=__doc__.split("\n\n")[1])
    ap.add_argument("--http", action="store_true", help="serve MCP por HTTP (streamable) em vez de stdio")
    ap.add_argument("--host", default=os.environ.get("STEWART_MCP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("STEWART_MCP_PORT", "8765")))
    args = ap.parse_args()
    if not args.http:
        mcp.run("stdio")
        return

    import uvicorn

    token = os.environ.get("STEWART_MCP_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("Defina STEWART_MCP_TOKEN (16+ caracteres) para servir por HTTP.")
    # Pelo túnel o Host chega como "stewart-tunnel:8765", que a proteção contra DNS rebinding
    # recusaria; ela existe para navegadores, e aqui toda requisição já exige o token.
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    app = _BearerAuth(mcp.streamable_http_app(host=args.host, transport_security=security), token)
    print(f"stewart-mcp em http://{args.host}:{args.port}/mcp")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

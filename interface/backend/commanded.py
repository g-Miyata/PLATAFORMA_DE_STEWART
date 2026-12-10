"""Setpoints comandados: o que o backend mandou para cada pistão.

A telemetria do firmware traz só o setpoint do pistão 1. Para mostrar o alvo dos
seis (o "fantasma" dos pistões na página de Atuadores), o SerialManager acompanha
os comandos de setpoint que ele mesmo envia (mesma sintaxe do firmware).
"""
from typing import List, Optional

SetpointList = List[Optional[float]]


def unknown_setpoints() -> SetpointList:
    return [None] * 6


def apply_setpoint_command(cmd: str, sp: SetpointList) -> bool:
    """Atualiza `sp` (no lugar) se `cmd` for um comando de setpoint; devolve se mudou algo.

    Aceita spmm6x=v1,...,v6 (os seis), spmmN=v (um pistão) e spmm=v (todos).
    Comandos malformados são ignorados, como o firmware faz.
    """
    cmd = cmd.strip()
    try:
        if cmd.startswith("spmm6x="):
            vals = [float(v) for v in cmd[7:].split(",")]
            if len(vals) != 6:
                return False
            sp[:] = vals
            return True
        if len(cmd) > 5 and cmd.startswith("spmm") and cmd[4] in "123456" and cmd[5] == "=":
            sp[int(cmd[4]) - 1] = float(cmd[6:])
            return True
        if cmd.startswith("spmm="):
            sp[:] = [float(cmd[5:])] * 6
            return True
    except ValueError:
        return False
    return False


def setpoints_payload(sp: SetpointList, sp1_telemetry: float) -> List[Optional[float]]:
    """Setpoints para a telemetria: o do pistão 1 vem sempre do firmware (é o valor real)."""
    out = list(sp)
    out[0] = sp1_telemetry
    return [None if v is None else round(float(v), 3) for v in out]

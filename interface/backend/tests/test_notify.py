import hashlib
import hmac

import notify


def make(state):
    n = notify.Notifier(lambda: state)
    n.webhook_urls, n.webhook_secret = ["http://hermes/webhooks/x"], "s3cr3t"
    n.include_sim = False
    sent = []
    n.notify = lambda event, text: sent.append((event, text))
    return n, sent


def test_signature_matches_hermes_generic_v2():
    body = b'{"message":"oi"}'
    expected = hmac.new(b"s3cr3t", b"1700000000." + body, hashlib.sha256).hexdigest()
    assert notify._sign_v2("s3cr3t", "1700000000", body) == expected


def test_power_on_off_and_routine_end():
    state = {"open": True, "simulated": False, "port": "COM5", "telemetry_ts": 100.0, "routine": {"running": False}}
    n, sent = make(state)
    n.check(100.5)
    assert sent[-1][0] == "ligada" and "COM5" in sent[-1][1]
    n.check(101.0)
    assert len(sent) == 1  # não repete

    state["routine"] = {"running": True, "routine": "heave_pitch", "params": {}}
    n.check(101.5)
    state["telemetry_ts"] = 102.0
    state["routine"] = {"running": False, "outcome": "done"}
    state["sp_cmd_ts"] = 101.0
    state["track"] = {"ts": 102.4, "Y": [125.4] * 6, "sp": [125.0] * 6}
    n.check(102.5)
    assert sent[-1] == ("rotina", "✅ Rotina 'Onda' terminou; plataforma no home (erro máx. 0,4 mm).")

    n.check(105.0)  # 3 s sem telemetria: ainda não
    assert sent[-1][0] == "rotina"
    n.check(110.0)
    assert sent[-1][0] == "desligada"


def test_simulator_is_ignored_by_default():
    state = {"open": True, "simulated": True, "port": "SIMULADOR", "telemetry_ts": 100.0, "routine": {"running": False}}
    n, sent = make(state)
    n.check(100.5)
    assert sent == []
    n.include_sim = True
    n.check(100.6)
    assert sent[-1][0] == "ligada" and "simulador" in sent[-1][1]


def test_routine_end_is_reported_even_when_muted_for_mcp():
    state = {"open": True, "simulated": True, "port": "SIMULADOR", "telemetry_ts": 100.0,
             "routine": {"running": True, "routine": "trajectory", "name": "pose"}}
    n, sent = make(state)
    n.check(100.0)
    state["routine"] = {"running": False, "outcome": "done"}
    state["sp_cmd_ts"] = 100.0
    state["track"] = {"ts": 101.9, "Y": [100.0] * 6, "sp": [100.5] * 6}
    n.check(102.0)
    assert sent == []  # simulador: não manda aviso...
    assert n.arrival.last["arrived"] is True  # ...mas o resultado fica para o MCP

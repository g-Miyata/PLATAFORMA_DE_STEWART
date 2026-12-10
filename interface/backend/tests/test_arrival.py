from arrival import ArrivalWatcher, describe


def run(watcher, now, routine, track=None, sp_ts=0.0):
    return watcher.check(now, {"routine": routine, "track": track, "sp_cmd_ts": sp_ts})


def start(w, now=0.0, **status):
    assert run(w, now, {"running": True, **status}) is None


def test_pose_reached():
    w = ArrivalWatcher()
    start(w, routine="trajectory", name="pose")
    out = run(w, 10.0, {"running": False, "outcome": "done"},
              {"ts": 9.9, "Y": [101.0, 99.2, 100, 100, 100, 100], "sp": [100.0] * 6}, sp_ts=8.0)
    assert out["arrived"] is True and out["max_error_mm"] == 1.0
    assert out["text"] == "✅ Plataforma chegou na pose (conferido: erro máx. 1,0 mm)."
    assert w.last is out
    assert run(w, 11.0, {"running": False}) is None  # avisa uma vez só


def test_waits_for_setpoints_to_settle_then_reports_the_legs_that_lagged():
    w = ArrivalWatcher()
    start(w, routine="trajectory", name="pose")
    def lag(ts, p3):
        return {"ts": ts, "Y": [100, 100, p3, 100, 106.1, 100], "sp": [100.0] * 6}
    assert run(w, 10.0, {"running": False, "outcome": "done"}, lag(10.0, 70), sp_ts=9.9) is None  # ainda mexendo
    assert run(w, 12.0, {"running": False}, lag(11.9, 70), sp_ts=9.9) is None   # assentando
    # o erro continua caindo: espera, mesmo passando do tempo de "parado"
    for t, p3 in ((13, 76), (15, 80), (17, 84), (19, 87.6)):
        assert run(w, t, {"running": False}, lag(t - 0.1, p3), sp_ts=9.9) is None
    assert run(w, 21.0, {"running": False}, lag(20.9, 87.6), sp_ts=9.9) is None
    out = run(w, 22.0, {"running": False}, lag(21.9, 87.6), sp_ts=9.9)  # 3 s sem cair: parou
    assert out["arrived"] is False
    assert out["text"] == ("⚠️ Movimento até a pose terminou, mas a plataforma não chegou na pose: "
                           "P3 ficou 12,4 mm mais recolhido; P5 ficou 6,1 mm mais estendido (tolerância 5,0 mm).")


def test_stop_waits_for_the_return_home():
    w = ArrivalWatcher()
    start(w, routine="heave_pitch")
    # parou; a volta ao home ainda está mandando setpoints
    assert run(w, 5.0, {"running": False, "outcome": "stopped"}, sp_ts=4.95) is None
    out = run(w, 7.0, {"running": False, "outcome": "stopped"},
              {"ts": 6.9, "Y": [125.5] * 6, "sp": [125.0] * 6}, sp_ts=5.4)
    assert out["text"] == "⏹️ 'Onda' foi interrompida; plataforma no home (erro máx. 0,5 mm)."


def test_no_telemetry_reports_unverified():
    w = ArrivalWatcher()
    start(w, routine="trajectory", name="home")
    assert run(w, 1.0, {"running": False, "outcome": "done"}) is None
    out = run(w, 8.0, {"running": False})
    assert out["arrived"] is None
    assert out["text"] == "🏠 Volta ao home terminou (sem telemetria para conferir a posição)."


def test_emergency_is_silent():
    w = ArrivalWatcher()
    start(w, routine="heave_pitch")
    assert run(w, 1.0, {"running": False, "outcome": "aborted"}) is None
    assert run(w, 9.0, {"running": False}) is None and w.last is None


def test_texts():
    tol = 3.0
    assert describe({"routine": "sine_axis", "params": {"axis": "z"}, "outcome": "done"}, True, [0.5] * 6, tol) == \
        "✅ Rotina 'Senoide em z' terminou; plataforma no home (erro máx. 0,5 mm)."
    assert describe({"routine": "trajectory", "name": "sequência de 3 poses", "outcome": "done"}, True, [1.2] * 6, tol) == \
        "✅ Trajetória 'sequência de 3 poses' terminou; plataforma no ponto final (erro máx. 1,2 mm)."
    assert describe({"routine": "trajectory", "name": "x", "outcome": "failed"}, False, [0, 9.0, 0, 0, 0, 0], tol) == \
        "⚠️ 'x' parou no meio (pose inválida ou falha no envio serial); pistões longe do último setpoint: P2 a 9,0 mm."

import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

import app as backend


@pytest.fixture
def client():
    with TestClient(backend.app) as c:
        yield c
        c.post("/serial/close")


def wait_for(cond, timeout=3.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ---------------- cinemática ----------------
def test_home_pose_is_valid():
    L, valid, _ = backend.platform.inverse_kinematics(z=backend.HOME_Z_MM)
    assert valid
    assert np.all(L > backend.STROKE_MIN_MM + 60) and np.all(L < backend.STROKE_MAX_MM - 60)


def test_default_z_is_valid(client):
    r = client.post("/calculate", json={}).json()
    assert r["valid"] is True
    assert r["pose"]["z"] == backend.HOME_Z_MM


def test_forward_kinematics_roundtrip():
    pose = dict(x=12.0, y=-8.0, z=540.0, roll=3.0, pitch=-2.0, yaw=1.5)
    L, valid, _ = backend.platform.inverse_kinematics(**pose)
    assert valid
    est, _ = backend.platform.estimate_pose_from_lengths(L)
    for k, v in pose.items():
        assert est[k] == pytest.approx(v, abs=0.05)


def test_config_exposes_geometry(client):
    cfg = client.get("/config").json()
    assert cfg["home_z"] == backend.HOME_Z_MM
    assert len(cfg["base_points"]) == 6 and len(cfg["platform_points_local"]) == 6
    assert cfg["stroke_min"] == 500 and cfg["stroke_max"] == 750
    lim = cfg["limits"]
    assert lim["operational"]["stroke_min"] == 525 and lim["operational"]["stroke_max"] == 725
    assert lim["reach"]["roll"][0] < 0 < lim["reach"]["roll"][1]


def test_config_rejects_widening_the_stroke(client):
    r = client.post("/config", json={"h0": 530, "stroke_min": 450, "stroke_max": 700})
    assert r.status_code == 400


# ---------------- serial / simulador ----------------
def test_simulator_listed(client):
    ports = client.get("/serial/ports").json()["ports"]
    assert ports[-1]["device"] == "SIMULADOR"
    assert ports[-1]["simulated"] is True


def test_simulator_end_to_end(client):
    assert client.post("/serial/open", json={"port": "SIMULADOR"}).status_code == 200
    status = client.get("/serial/status").json()
    age = status.pop("telemetry_age_s")
    assert status == {"connected": True, "port": "SIMULADOR", "simulated": True}
    assert age is None or 0 <= age < 5

    with client.websocket_connect("/ws/telemetry") as ws:
        msg = ws.receive_json()
        while msg["type"] != "telemetry":
            msg = ws.receive_json()
        assert len(msg["Y"]) == 6
        assert len(msg["actuator_lengths_abs"]) == 6
        assert len(msg["base_points"]) == 6

    r = client.post("/apply_pose", json={"z": 530}).json()
    assert r["applied"] is True
    sim = backend.serial_mgr.ser
    assert wait_for(lambda: all(abs(pz.sp - c) < 1e-3 for pz, c in zip(sim.pistons, r["setpoints_mm"])))


def test_motion_check_flags_speed_and_reach(client):
    ok = client.post("/motion/check", json={"routine": "sine_axis", "axis": "z", "amp": 5, "hz": 0.1}).json()
    assert ok["valid"] is True and ok["clamped_axes"] == [] and ok["peak_speed_mm_s"] < ok["speed_limit_mm_s"]
    fast = client.post("/motion/check", json={"routine": "sine_axis", "axis": "pitch", "amp": 5, "hz": 1.0}).json()
    assert fast["valid"] is False and fast["peak_speed_mm_s"] > fast["speed_limit_mm_s"]
    assert 0 < fast["hz_max"] < 1.0
    wide = client.post("/motion/check", json={"routine": "sine_axis", "axis": "roll", "amp": 40, "hz": 0.05}).json()
    assert wide["valid"] is False and wide["clamped_axes"] == ["roll"]
    assert client.post("/motion/check", json={"routine": "sine_axis"}).status_code == 400


def test_trajectory_dry_run_does_not_move(client):
    home_z = backend.platform.h0
    samples = [{"t": 0, "z": home_z}, {"t": 2, "z": home_z + 10, "pitch": 2}]
    r = client.post("/motion/trajectory", json={"samples": samples, "dry_run": True})
    assert r.status_code == 200  # sem serial aberta: dry_run só valida
    body = r.json()
    assert body["dry_run"] is True and body["duration_s"] == 2 and body["peak_speed_mm_s"] > 0
    assert backend.motion_runner.is_running() is False


def test_trajectory_from_current_needs_fresh_pose(client):
    home_z = backend.HOME_Z_MM
    samples = [{"t": 0, "z": home_z + 10, "pitch": 3}, {"t": 1, "z": home_z + 10, "pitch": 3}]
    r = client.post("/motion/trajectory", json={"samples": samples, "dry_run": True, "from_current": True})
    assert r.status_code == 409  # sem bancada: não há pose atual


def test_trajectory_from_current_refuses_unsafe_start(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    assert wait_for(lambda: backend.measured_pose() is not None)
    # o simulador liga com os atuadores recolhidos, abaixo da área segura
    home_z = backend.HOME_Z_MM
    samples = [{"t": 0, "z": home_z}, {"t": 1, "z": home_z}]
    r = client.post("/motion/trajectory", json={"samples": samples, "dry_run": True, "from_current": True})
    assert r.status_code == 409 and "HOME" in r.json()["detail"]


def _at_home(monkeypatch):
    home = {"x": 0.0, "y": 0.0, "z": backend.HOME_Z_MM, "roll": 0.0, "pitch": 0.0, "yaw": 0.0}
    monkeypatch.setattr(backend, "measured_pose", lambda *a, **k: dict(home))


def test_trajectory_from_current_adds_safe_approach(client, monkeypatch):
    _at_home(monkeypatch)
    home_z = backend.HOME_Z_MM
    samples = [{"t": 0, "z": home_z + 20, "pitch": 5}, {"t": 1, "z": home_z + 20, "pitch": 5}]
    body = client.post("/motion/trajectory", json={"samples": samples, "dry_run": True, "from_current": True}).json()
    assert body["approach_s"] > 0.5
    assert body["duration_s"] == pytest.approx(body["approach_s"] + 1, abs=1e-6)
    assert body["peak_speed_mm_s"] <= backend.APPROACH_SPEED_MM_S + 0.5
    # speed=2 dobra o ritmo: a aproximação fica mais longa para a perna seguir no limite
    fast = client.post("/motion/trajectory", json={"samples": samples, "dry_run": True, "from_current": True, "speed": 2}).json()
    assert fast["peak_speed_mm_s"] <= backend.APPROACH_SPEED_MM_S + 0.5
    loop = client.post("/motion/trajectory", json={"samples": samples, "from_current": True, "loop": True})
    assert loop.status_code == 400


def test_trajectory_from_current_skips_home(client, monkeypatch):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    _at_home(monkeypatch)
    went_home = []
    monkeypatch.setattr(backend.motion_runner, "_go_home_smooth", lambda **kw: went_home.append(kw))
    home_z = backend.HOME_Z_MM
    samples = [{"t": 0, "z": home_z + 5}, {"t": 0.2, "z": home_z + 5}]
    assert client.post("/motion/trajectory", json={"samples": samples, "from_current": True}).status_code == 200
    assert wait_for(lambda: not backend.motion_runner.is_running(), timeout=5)
    assert went_home == []


def test_mpu_control_returns_geometry(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    r = client.post("/mpu/control", json={"roll": 2, "pitch": -1, "z": 530})
    assert r.status_code == 200
    body = r.json()
    assert body["applied"] is True
    assert len(body["base_points"]) == 6 and len(body["platform_points"]) == 6


def test_serial_send_rejects_embedded_newline(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    r = client.post("/serial/send", json={"command": "sel=1\nkpmm=99"})
    assert r.status_code == 400


def test_manual_ok_reaches_device(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    client.post("/pid/select/2")
    client.post("/pid/manual/A")
    sim = backend.serial_mgr.ser
    assert wait_for(lambda: sim.manual_advance)
    client.post("/pid/manual/ok")
    assert wait_for(lambda: not sim.manual_advance)


def test_pid_gains_target_selected_piston(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    assert client.post("/pid/gains", json={"piston": 3, "kp": 6.25}).status_code == 200
    sim = backend.serial_mgr.ser
    assert sim.pistons[2].kp == 6.25


def test_motion_tick_has_real_lengths_and_points(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    with client.websocket_connect("/ws/telemetry") as ws:
        r = client.post("/motion/start", json={"routine": "sine_axis", "axis": "z", "amp": 5,
                                               "hz": 0.5, "duration_s": 3})
        assert r.status_code == 200
        tick = None
        for _ in range(2000):
            msg = ws.receive_json()
            if msg["type"] == "motion_tick" and msg.get("actuators_real"):
                tick = msg
                break
        client.post("/motion/stop")
    assert tick is not None
    assert all(500 <= v <= 700 for v in tick["actuators_real"])
    assert len(tick["platform_points_cmd"]) == 6


def test_api_info_lists_routes(client):
    info = client.get("/api/info").json()
    assert any("/calculate" in e for e in info["endpoints"])


def test_emergency_stop_holds_position_and_stops_routine(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    sim = backend.serial_mgr.ser
    assert wait_for(lambda: backend.serial_mgr.latest.get("Y"))
    client.post("/motion/start", json={"routine": "circle_xy", "ax": 10, "ay": 10,
                                       "hz": 0.2, "duration_s": 30})
    assert wait_for(lambda: backend.motion_runner.status()["running"])
    r = client.post("/emergency-stop").json()
    assert r["stopped"] is True and len(r["held_mm"]) == 6
    assert not backend.motion_runner.status()["running"]
    assert all(abs(pz.sp - h) < 1e-3 for pz, h in zip(sim.pistons, r["held_mm"]))


# faixa de altura de operação (curso 525–725 mm com o tampo nivelado)
@pytest.mark.parametrize("z", [470.0, 570.0, 670.0])
def test_forward_kinematics_covers_full_height_range(z):
    L, valid, _ = backend.platform.inverse_kinematics(z=z)
    assert valid
    est, _ = backend.platform.estimate_pose_from_lengths(L)
    assert est["z"] == pytest.approx(z, abs=0.05)


# ---------------- trajetória arbitrária ----------------
def _track(n=40, dz=10.0, dt=0.05):
    z0 = backend.HOME_Z_MM
    return [
        {"t": i * dt, "x": 0, "y": 0, "z": z0 + dz * np.sin(i / n * np.pi), "roll": 0, "pitch": 0, "yaw": 0}
        for i in range(n + 1)
    ]


def test_leg_lengths_batch_matches_inverse_kinematics():
    poses = np.array([[5, -3, 540, 2, -1, 3], [0, 0, 530, 0, 0, 0], [-10, 8, 560, -4, 3, -2]], dtype=float)
    batch = backend.platform.leg_lengths_batch(poses)
    for pose, row in zip(poses, batch):
        L, _, _ = backend.platform.inverse_kinematics(*pose)
        assert np.allclose(L, row)


def test_trajectory_rejects_invalid_sample(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    samples = _track()
    samples[7]["z"] = 900
    r = client.post("/motion/trajectory", json={"samples": samples})
    assert r.status_code == 400
    assert "Amostra 7" in r.json()["detail"]


def test_trajectory_rejects_non_increasing_times(client):
    samples = _track()
    samples[3]["t"] = samples[2]["t"]
    r = client.post("/motion/trajectory", json={"samples": samples})
    assert r.status_code == 400


def test_trajectory_plays_and_blocks_manual_commands(client):
    client.post("/serial/open", json={"port": "SIMULADOR"})
    sim = backend.serial_mgr.ser
    with client.websocket_connect("/ws/telemetry") as ws:
        r = client.post("/motion/trajectory", json={"samples": _track(dz=15.0, dt=0.1), "name": "teste"})
        assert r.status_code == 200, r.text
        assert r.json()["peak_speed_mm_s"] > 0
        assert backend.motion_runner.status()["routine"] == "trajectory"
        # comando manual durante a reprodução é recusado
        assert client.post("/apply_pose", json={"z": backend.HOME_Z_MM}).status_code == 409
        tick = None
        for _ in range(3000):
            msg = ws.receive_json()
            if msg["type"] == "motion_tick" and msg["routine"] == "trajectory" and msg["t"] > 0:
                tick = msg
                break
    assert tick is not None
    # o simulador recebeu os setpoints da trajetória
    assert all(0 < pz.sp < 180 for pz in sim.pistons)
    r = client.post("/emergency-stop").json()
    assert r["stopped"] is True
    assert not backend.motion_runner.status()["running"]
    assert client.post("/apply_pose", json={"z": backend.HOME_Z_MM}).json()["applied"] is True


def test_spa_cache_headers(client):
    """index.html sempre revalida; os assets com hash ficam no cache."""
    if not (backend.WEB_DIST_DIR / "index.html").is_file():
        pytest.skip("frontend não compilado")
    r = client.get("/calibracao")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    asset = next((backend.WEB_DIST_DIR / "assets").glob("*.js"))
    r = client.get(f"/assets/{asset.name}")
    assert "immutable" in r.headers["cache-control"]

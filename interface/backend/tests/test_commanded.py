from commanded import apply_setpoint_command, setpoints_payload, unknown_setpoints


def test_six_individual_and_all():
    sp = unknown_setpoints()
    assert apply_setpoint_command("spmm6x=10,20,30,40,50,60", sp)
    assert sp == [10, 20, 30, 40, 50, 60]
    assert apply_setpoint_command("spmm3=33.5", sp)
    assert sp[2] == 33.5
    assert apply_setpoint_command("spmm=90", sp)
    assert sp == [90.0] * 6


def test_ignores_other_and_malformed_commands():
    sp = unknown_setpoints()
    for cmd in ["sel=2", "A", "OK", "kpmm=5", "spmm6x=1,2,3", "spmm=abc", "spmm7=10"]:
        assert not apply_setpoint_command(cmd, sp)
    assert sp == [None] * 6


def test_payload_uses_firmware_setpoint_for_p1():
    sp = [None, 20.0, None, 40.0, None, None]
    assert setpoints_payload(sp, 12.34567) == [12.346, 20.0, None, 40.0, None, None]

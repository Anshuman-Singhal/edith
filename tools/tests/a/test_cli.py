"""CLI help and dead paths (REPO-9, RUN-19): every advertised command answers --help with 0,
P1 stubs say so with 2, `glasses emulator` is the HUD emulator."""

import pytest
from edith_tools.cli.main import USAGE, main


@pytest.mark.parametrize("argv", [["scenario", "--help"], ["sim", "--help"], ["bench", "--help"],
                                  ["hud", "--help"], ["glasses", "--help"], ["--help"]])
def test_help_exits_0(argv, capsys):
    assert main(argv) == 0
    assert "edith" in capsys.readouterr().out.lower()


@pytest.mark.parametrize("argv", [["bench", "goal1"], ["bench", "goal2"], ["bench", "pareto"],
                                  ["cost"], ["bench", "placement"]])
def test_stubs_are_marked_and_non_zero(argv, capsys):
    assert main(argv) == 2
    assert "not built" in capsys.readouterr().err


def test_glasses_emulator_is_the_hud_emulator(monkeypatch):
    from edith_tools.commands import h

    seen = []
    monkeypatch.setattr(h, "cmd_emulator", lambda a: seen.append(a) or 0)
    assert main(["glasses", "emulator", "--mono"]) == 0 and seen == [["--mono"]]


def test_usage_lists_p1_separately():
    p1 = USAGE.split("Not built yet")[1]
    assert "goal1" in p1 and "cost" in p1 and "noise" in p1
    assert "goal1" not in USAGE.split("Not built yet")[0]


def test_doctor_checks_http_port_under_the_port_base(monkeypatch, capsys):
    """RUN-19: doctor checks 7401 too, shifted by EDITH_PORT_BASE like ./edith up."""
    import socket

    from edith_common.ports import port, random_base
    from edith_tools.cli.doctor import Report, check_ports

    base = random_base()
    monkeypatch.setenv("EDITH_PORT_BASE", str(base))
    with socket.socket() as s:
        s.bind(("0.0.0.0", port("http", 0, base)))
        s.listen()
        r = Report()
        check_ports(r)
    out = capsys.readouterr().out
    assert f"tcp/{port('http', 0, base)}" in out and "http in use" in out
    assert f"tcp/{port('ws', 0, base)}" in out


def test_doctor_port_check_ignores_time_wait(monkeypatch):
    """F5: right after a run, only TIME_WAIT is left on the port: doctor says free (./edith up
    binds with SO_REUSEADDR too); a live listener is still in use."""
    import socket

    from edith_common.ports import random_base
    from edith_tools.cli.doctor import _bind

    p = random_base() + 7401
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", p))
    srv.listen()
    assert _bind(p, socket.SOCK_STREAM) is False                 # live listener: in use
    c = socket.create_connection(("127.0.0.1", p))
    conn, _ = srv.accept()
    conn.close()                    # the server side closes first -> TIME_WAIT on port p
    c.close()
    srv.close()
    with socket.socket() as probe:  # without SO_REUSEADDR the port still looks taken
        try:
            probe.bind(("0.0.0.0", p))
        except OSError:
            pass
        else:
            import pytest

            pytest.skip("kernel released TIME_WAIT at once; nothing to check")
    assert _bind(p, socket.SOCK_STREAM) is True

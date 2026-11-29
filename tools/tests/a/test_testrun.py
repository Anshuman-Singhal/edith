"""`./edith test <tier>` exit codes (REPO-10)."""

from edith_tools.cli import testrun


def test_empty_tier_fails_unless_allowed(monkeypatch, capsys):
    monkeypatch.setattr(testrun, "run", lambda *a, **k: testrun.NO_TESTS)
    assert testrun.run_tier("unit", ["-k", "typo"], {}) == testrun.NO_TESTS
    assert "no tests collected" in capsys.readouterr().err
    assert testrun.run_tier("e2e-px4", [], {}) == 0
    assert "approval-gated" in capsys.readouterr().out
    monkeypatch.setattr(testrun, "run", lambda *a, **k: 0)
    assert testrun.run_tier("integration", [], {}) == 0


def test_voice_tier_runs_the_model_suites(monkeypatch):
    """REPO-5: `./edith test voice` runs the slow / needs_data voice suites (the L28 bar)."""
    from edith_companion.voice import models

    calls = []
    monkeypatch.setattr(testrun, "run", lambda cmd, **k: calls.append(cmd) or 0)
    monkeypatch.setattr(models, "missing", lambda which="moonshine": None)
    assert testrun.run_tier("voice", [], {}) == 0
    args = calls[0][calls[0].index("pytest") + 1:]
    assert args[:2] == ["-m", "slow or needs_data"]
    assert "companion/tests/voice" in args


def test_voice_tier_fails_without_models(monkeypatch, capsys):
    """A voice run with no models would skip every suite and pass: it fails instead."""
    from edith_companion.voice import models

    monkeypatch.setattr(testrun, "run", lambda *a, **k: 0)
    monkeypatch.setattr(models, "missing", lambda which="moonshine": f"{which} missing")
    assert testrun.run_tier("voice", [], {}) == 1
    assert "./edith fetch voice" in capsys.readouterr().err

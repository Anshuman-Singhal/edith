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

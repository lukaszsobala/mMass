"""Settings are saved together, not on every change, once the GUI defers it.

Without a scheduler (the CLI, scripts, these tests' default) every change is
written at once, as before. gui.config imports without wx.
"""

import json

import pytest

# gui.config needs xdgenvpy, which the CI test environment does not install
config = pytest.importorskip("gui.config", reason="gui.config not importable in this environment")


@pytest.fixture
def deferred():
    """Saving deferred to a scheduler the test runs by hand."""

    scheduled = []
    config.saveConfig()
    config.deferSaving(lambda delay, function: scheduled.append((delay, function)))
    yield scheduled
    config.deferSaving(None)
    config.flushSave()


def _stored():
    with open(config.getConfigPath(), encoding="utf-8") as f:
        return json.load(f)


def test_changes_are_saved_together(deferred):
    before = config.main["mzDigits"]
    config.main["mzDigits"] = before + 1
    config.main["intDigits"] = config.main["intDigits"] + 1
    config.spectrum["posBarSize"] = config.spectrum["posBarSize"] + 1

    # one save is scheduled for all of them, and nothing is written yet
    assert len(deferred) == 1
    assert deferred[0][0] == config.SAVE_DELAY
    assert _stored()["main"]["mzDigits"] == before

    deferred[0][1]()
    assert _stored()["main"]["mzDigits"] == before + 1

    config.main["mzDigits"] = before
    assert len(deferred) == 2


def test_a_pending_save_is_written_at_exit(deferred):
    value = config.main["intDigits"] + 1
    config.main["intDigits"] = value

    config.flushSave()  # what atexit runs

    assert _stored()["main"]["intDigits"] == value


def test_an_explicit_save_satisfies_the_pending_one(deferred, monkeypatch):
    config.main["intDigits"] = config.main["intDigits"] + 1
    config.saveConfig()
    writes = []
    monkeypatch.setattr(config, "saveConfig", lambda *a, **kw: writes.append(1))

    deferred[0][1]()

    assert writes == []


def test_without_a_scheduler_every_change_is_saved():
    value = config.main["mzDigits"] + 1
    config.main["mzDigits"] = value

    assert _stored()["main"]["mzDigits"] == value


def test_a_failing_scheduler_saves_at_once(monkeypatch):
    def broken(delay, function):
        raise RuntimeError("no event loop")

    config.deferSaving(broken)
    try:
        value = config.main["intDigits"] + 2
        config.main["intDigits"] = value
        assert _stored()["main"]["intDigits"] == value
    finally:
        config.deferSaving(None)

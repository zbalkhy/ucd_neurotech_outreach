"""Deterministic clocks for runner calibration tests."""

from types import SimpleNamespace

import pytest

from Stream.gameControlStream import GameControlStream


@pytest.fixture
def calibration_clock(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr("ViewModel.runnerViewModel.monotonic", lambda: clock.now)
    monkeypatch.setattr("Stream.gameControlStream.monotonic", lambda: clock.now)
    return clock


@pytest.fixture
def calibrate_runner(calibration_clock):
    def calibrate(vm):
        vm.start_calibration()
        start = calibration_clock.now
        duration = GameControlStream.POWER_AVERAGE_SECONDS + vm.CALIBRATION_SECONDS
        for tick in range(int(duration * 10) + 3):
            calibration_clock.now = start + tick / 10
            vm.advance_calibration()
            if not vm.calibrating:
                break
        assert vm.calibrated_threshold is not None, vm.calibration_message
        return vm.calibrated_threshold
    return calibrate

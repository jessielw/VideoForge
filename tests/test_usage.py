"""CPU, memory and temperature readings, with the system's own numbers faked."""

from __future__ import annotations

from collections import namedtuple

import psutil
import pytest

from videoforge import usage

Times = namedtuple("Times", "user system idle iowait guest guest_nice interrupt dpc")
Sensor = namedtuple("Sensor", "label current")


@pytest.fixture
def clock(monkeypatch):
    now = {"at": 100.0, "times": Times(0, 0, 0, 0, 0, 0, 0, 0)}
    monkeypatch.setattr(usage.time, "monotonic", lambda: now["at"])
    monkeypatch.setattr(usage.psutil, "cpu_times", lambda: now["times"])
    monkeypatch.setattr(usage, "_COUNTED", {"guest", "guest_nice", "interrupt", "dpc"})
    return now


def test_the_load_is_since_the_last_reading(clock):
    meter = usage.Meter()
    assert meter.read()["cpu"] is None  # nothing measured yet
    clock.update(at=103.0, times=Times(20, 10, 60, 10, 20, 0, 5, 5))  # waiting for a disk is idle; guests are in user
    assert meter.read()["cpu"] == 30.0
    clock.update(at=103.5, times=Times(90, 10, 60, 10, 20, 0, 5, 5))
    assert meter.read()["cpu"] == 30.0  # another page asking right after
    clock.update(at=200.0)
    assert meter.read()["cpu"] is None  # an average over minutes says nothing about now
    clock.update(at=203.0, times=Times(190, 10, 60, 10, 20, 0, 5, 5))
    assert meter.read()["cpu"] == 100.0


def test_real_numbers():
    said = usage.Meter().read()
    assert 0 < said["ram_used"] < said["ram_total"]


@pytest.mark.parametrize(
    ("found", "expected"),
    [
        ({"coretemp": [Sensor("Package id 0", 61.0), Sensor("Core 0", 70.0)], "nvme": [Sensor("", 80.0)]}, 61.0),
        ({"k10temp": [Sensor("Tctl", 55.25), Sensor("Tccd1", 50.0)]}, 55.2),
        ({"cpu_thermal": [Sensor("", 48.0)]}, 48.0),
        ({"acpitz": [Sensor("", 27.8)], "nvme": [Sensor("Composite", 40.0)]}, None),
        ({"coretemp": [Sensor("Package id 0", 0.0)]}, None),
        ({}, None),
    ],
)
def test_the_temperature_is_the_cpus(monkeypatch, found, expected):
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: found, raising=False)
    assert usage.temperature() == expected


def test_no_temperature_where_the_system_has_none(monkeypatch):
    monkeypatch.delattr(psutil, "sensors_temperatures", raising=False)
    assert usage.temperature() is None

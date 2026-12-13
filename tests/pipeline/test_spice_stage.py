"""Unit tests for the ESD SPICE stage helpers (no ngspice needed)."""

from __future__ import annotations

import pytest

from openemc.pipeline.spice_stage import bounce_metrics, gun_from_options
from tests.pipeline.helpers import make_fake_spice_result


def test_gun_from_options_defaults_to_iec_61000_4_2() -> None:
    gun, metadata = gun_from_options({})

    assert gun.v0_v == pytest.approx(4000.0)
    assert gun.capacitance_f == pytest.approx(150e-12)
    assert gun.resistance_ohm == pytest.approx(330.0)
    assert gun.inductance_h == pytest.approx(150e-9)
    assert metadata["voltage_v"] == pytest.approx(4000.0)
    assert metadata["ignored_keys"] == []


def test_gun_from_options_maps_human_units() -> None:
    gun, metadata = gun_from_options(
        {
            "voltage_kv": 2.0,
            "capacitance_pf": 100.0,
            "resistance_ohm": 250.0,
            "inductance_nh": 0.0,
        }
    )

    assert gun.v0_v == pytest.approx(2000.0)
    assert gun.capacitance_f == pytest.approx(100e-12)
    assert gun.resistance_ohm == pytest.approx(250.0)
    assert gun.inductance_h == 0.0
    assert metadata["resistance_ohm"] == pytest.approx(250.0)


def test_gun_from_options_warns_on_unknown_keys() -> None:
    with pytest.warns(UserWarning, match="unknown SPICE option"):
        gun, metadata = gun_from_options({"voltage_kv": 4.0, "bogus": 1})

    assert gun.v0_v == pytest.approx(4000.0)
    assert metadata["ignored_keys"] == ["bogus"]


def test_gun_from_options_rejects_non_numeric_voltage() -> None:
    with pytest.raises(ValueError, match="must be numeric"):
        gun_from_options({"voltage_kv": "four"})


def test_bounce_metrics_from_probe_waveform() -> None:
    result = make_fake_spice_result()
    metrics = bounce_metrics(result, gun_voltage_v=4000.0)

    assert metrics["bounce_peak_v"] == pytest.approx(-0.25, rel=0.15)
    assert metrics["bounce_peak_time_s"] == pytest.approx(1.2e-9, abs=0.2e-9)
    assert metrics["rebound_v"] == pytest.approx(0.02, rel=0.05)
    assert metrics["rebound_time_s"] == pytest.approx(0.0, abs=1e-12)
    assert metrics["gun_voltage_v"] == pytest.approx(4000.0)
    assert metrics["spice_probe_peak_v"] == pytest.approx(0.25, rel=0.15)
    assert metrics["spice_duration_s"] == pytest.approx(150e-9)

"""Unit tests for the ESD SPICE stage helpers (no ngspice needed)."""

from __future__ import annotations

import warnings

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


def test_gun_from_options_accepts_overlay_and_fit_keys() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        gun, metadata = gun_from_options(
            {
                "voltage_kv": 4.0,
                "components": [{"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection"}],
                "fit_weighted": True,
            }
        )
    assert gun.v0_v == pytest.approx(4000.0)
    assert metadata["ignored_keys"] == []


def test_bounce_metrics_flags_a_late_artifact_and_reports_the_first_pulse() -> None:
    import numpy as np

    time = np.linspace(0.0, 150e-9, 7501)
    pulse = -0.017 * np.exp(-(((time - 0.35e-9) / 0.15e-9) ** 2))
    late = -0.055 * np.exp(-(((time - 8.5e-9) / 1.0e-9) ** 2))
    raw_time = np.linspace(0.0, 5e-9, 1000)
    raw = np.exp(-(((raw_time - 0.6e-9) / 0.15e-9) ** 2))
    from openemc.spice import SpiceResult

    result = SpiceResult(
        time_s=time,
        variables={"v(prb)": pulse + late},
        metadata={"test": True},
    )
    metrics = bounce_metrics(
        result,
        gun_voltage_v=4000.0,
        raw_probe=(raw_time, raw),
    )
    assert metrics["bounce_peak_v"] == pytest.approx(-0.017, rel=0.05)
    assert metrics["spice_bounce_raw_global_v"] == pytest.approx(-0.055, rel=0.05)
    assert metrics["fit_artifact"]["flagged"] is True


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
    assert metrics["fit_artifact"]["flagged"] is False


def _fake_two_port_results():
    """Return forward/reverse EmResult-like objects for a resistive board."""

    from types import SimpleNamespace

    import numpy as np

    from tests.spice.test_subckt import _resistive_divider_network

    freq = np.logspace(5, 9, 101)
    network, _z = _resistive_divider_network(freq)

    def ports(kinds):
        return [
            SimpleNamespace(number=index + 1, kind=kind, freq_hz=freq, reference_ohm=50.0)
            for index, kind in enumerate(kinds)
        ]

    forward = SimpleNamespace(
        ports=ports(("excite", "probe")),
        s_parameters=lambda: {
            (1, 1): network.s[:, 0, 0],
            (2, 1): network.s[:, 1, 0],
        },
    )
    reverse = SimpleNamespace(
        ports=ports(("probe", "excite")),
        s_parameters=lambda: {
            (1, 2): network.s[:, 0, 1],
            (2, 2): network.s[:, 1, 1],
        },
    )
    return forward, reverse


def test_run_esd_stage_emits_component_overlay_and_metadata(tmp_path) -> None:
    from openemc.pipeline.spice_stage import run_esd_stage

    class RecordingRunner:
        def __init__(self) -> None:
            self.decks: list[str] = []

        def run(self, deck: str, out_dir):
            self.decks.append(deck)
            return make_fake_spice_result()

    forward, reverse = _fake_two_port_results()
    runner = RecordingRunner()
    data = run_esd_stage(
        (forward, reverse),
        {
            "voltage_kv": 4.0,
            "components": [
                {"refdes": "R1", "kind": "res", "value": "4k7", "at": "injection", "config": "series"},
                {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "config": "shunt"},
            ],
        },
        runner=runner,
        out_dir=tmp_path,
    )
    assert "R1 inj inj_b 4700" in data.deck_text
    assert "C1 inj_b 0 1e-07" in data.deck_text
    assert data.metadata["components"]["count"] == 2
    assert [component.refdes for component in data.components] == ["R1", "C1"]
    assert runner.decks == [data.deck_text]


def test_run_esd_stage_warns_on_unknown_component_keys(tmp_path) -> None:
    from openemc.pipeline.spice_stage import run_esd_stage

    class NullRunner:
        def run(self, deck: str, out_dir):
            return make_fake_spice_result()

    forward, reverse = _fake_two_port_results()
    with pytest.warns(UserWarning, match="unknown key"):
        run_esd_stage(
            (forward, reverse),
            {
                "components": [
                    {"refdes": "C1", "kind": "cap", "value": "100n", "at": "injection", "colour": "red"}
                ]
            },
            runner=NullRunner(),
            out_dir=tmp_path,
        )

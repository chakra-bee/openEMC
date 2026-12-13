"""Material registry and forgiving name lookup."""

from __future__ import annotations

import pytest

from openemc.board.materials import (
    COPPER,
    DEFAULT_LIBRARY,
    FR4,
    SOLDERMASK,
    Material,
    MaterialLibrary,
    get_material,
    normalize_material_name,
)


def test_default_library_constants() -> None:
    copper = DEFAULT_LIBRARY.get("copper")
    assert copper is COPPER
    assert copper is not None
    assert copper.is_conductor
    assert copper.conductivity == pytest.approx(5.8e7)

    fr4 = DEFAULT_LIBRARY.get("FR-4")
    assert fr4 is FR4
    assert fr4 is not None
    assert fr4.epsilon_r == pytest.approx(4.5)
    assert fr4.loss_tangent == pytest.approx(0.02)
    assert fr4.reference_frequency == pytest.approx(1.0e9)
    assert not fr4.is_conductor

    mask = DEFAULT_LIBRARY.get("soldermask")
    assert mask is SOLDERMASK
    assert mask is not None
    assert mask.epsilon_r == pytest.approx(3.5)


def test_case_and_separator_insensitive_lookup_warns() -> None:
    warnings: list[str] = []
    material = get_material("fr4", warnings=warnings)

    assert material is FR4
    assert warnings
    assert "matched" in warnings[0]
    assert normalize_material_name("FR-4") == normalize_material_name("fr_4")


def test_unknown_material_returns_default_and_warns() -> None:
    warnings: list[str] = []
    assert get_material("unobtainium", warnings=warnings) is None
    assert warnings and "unknown material" in warnings[0]

    assert get_material("unobtainium", default=FR4) is FR4
    assert DEFAULT_LIBRARY.get(None) is None
    assert DEFAULT_LIBRARY.get("   ") is None


def test_custom_library_is_extensible() -> None:
    library = MaterialLibrary([Material(name="Rogers", epsilon_r=3.0, loss_tangent=0.001)])
    assert len(library) == 1
    assert library.get("rogers").epsilon_r == pytest.approx(3.0)  # type: ignore[union-attr]

    library.add(Material(name="Alumina", epsilon_r=9.8))
    assert library.names == ("Rogers", "Alumina")
    assert "Alumina" in library
    with pytest.raises(KeyError):
        library["missing"]

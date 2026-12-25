"""Tests for detecting a GDAL runtime that cannot clip geometry (issue #61)."""

from __future__ import annotations

import io
import warnings

import geopandas as gpd
import pytest
from shapely.geometry import Point, box

from geodataframe_to_pmtiles import _diagnostics, _writer, write


@pytest.mark.integration
def test_installed_gdal_can_clip() -> None:
    """The GDAL under test can clip, so tiles keep their features.

    Example:
        >>> test_installed_gdal_can_clip()
    """
    gdal = pytest.importorskip("osgeo.gdal")
    ogr = pytest.importorskip("osgeo.ogr")

    assert _diagnostics._gdal_can_clip(gdal, ogr)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("geometry", "warns"), [(box(0, 0, 10, 10), True), (Point(0, 0), False)]
)
def test_write_warns_when_gdal_cannot_clip(
    monkeypatch: pytest.MonkeyPatch, geometry: object, warns: bool
) -> None:
    """``write`` warns about broken clipping only for geometry that needs it.

    Args:
        monkeypatch: Pytest fixture used to simulate the broken runtime.
        geometry: The single geometry to write.
        warns: Whether a warning is expected.

    Example:
        >>> test_write_warns_when_gdal_cannot_clip(monkeypatch, Point(0, 0), False)
    """
    pytest.importorskip("osgeo.gdal")
    monkeypatch.setattr(_writer, "_gdal_can_clip", lambda _gdal, _ogr: False)
    frame = gpd.GeoDataFrame({"id": [1]}, geometry=[geometry], crs="EPSG:4326")

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        write({"layer": frame}, io.BytesIO(), min_zoom=0, max_zoom=0)

    messages = [str(w.message) for w in caught if w.category is RuntimeWarning]
    assert any("cannot clip" in message for message in messages) is warns


@pytest.mark.integration
def test_check_fails_when_gdal_cannot_clip(monkeypatch: pytest.MonkeyPatch) -> None:
    """``check()`` reports broken clipping even though points still write.

    Args:
        monkeypatch: Pytest fixture used to simulate the broken runtime.

    Example:
        >>> test_check_fails_when_gdal_cannot_clip(monkeypatch)
    """
    pytest.importorskip("osgeo.gdal")
    monkeypatch.setattr(_diagnostics, "_gdal_can_clip", lambda _gdal, _ogr: False)

    result = _diagnostics._smoke_check()

    assert not result.ok
    assert result.observed == {"error": "GeometryClippingFailed"}
    assert "conda-forge" in result.guidance

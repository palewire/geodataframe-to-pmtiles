"""Tests for detecting a GDAL runtime that cannot clip geometry (issue #61)."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import geopandas as gpd
import pytest
from shapely.geometry import LineString, MultiPoint, Point, box

from geodataframe_to_pmtiles import (
    GeometryClippingError,
    _diagnostics,
    _writer,
    write,
)

if TYPE_CHECKING:
    from pathlib import Path

    from shapely.geometry.base import BaseGeometry


@pytest.mark.integration
def test_installed_gdal_can_clip() -> None:
    """The GDAL under test can clip, so tiles keep their features.

    Example:
        >>> test_installed_gdal_can_clip()
    """
    gdal = pytest.importorskip("osgeo.gdal")
    ogr = pytest.importorskip("osgeo.ogr")

    assert _diagnostics._gdal_can_clip(gdal, ogr)


def _frame(*geometries: BaseGeometry) -> gpd.GeoDataFrame:
    """Build a WGS 84 frame holding the given geometries.

    Args:
        *geometries: Geometries, one per row.

    Returns:
        A GeoDataFrame with an ``id`` column.

    Example:
        >>> len(_frame(Point(0, 0)))
        1
    """
    return gpd.GeoDataFrame(
        {"id": list(range(len(geometries)))},
        geometry=list(geometries),
        crs="EPSG:4326",
    )


@pytest.fixture
def broken_clipping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the writer believe GDAL cannot clip.

    Args:
        monkeypatch: Pytest fixture used to simulate the broken runtime.

    Returns:
        Nothing.

    Example:
        >>> @pytest.mark.usefixtures("broken_clipping")
        ... def test_something() -> None: ...
    """
    pytest.importorskip("osgeo.gdal")
    monkeypatch.setattr(_writer, "_gdal_can_clip", lambda _gdal, _ogr: False)


@pytest.mark.integration
@pytest.mark.usefixtures("broken_clipping")
@pytest.mark.parametrize("geometry", [box(0, 0, 10, 10), LineString([(0, 0), (1, 1)])])
def test_write_raises_and_leaves_destination_alone(
    geometry: BaseGeometry, tmp_path: Path
) -> None:
    """Geometry that needs clipping is refused before anything is written.

    Args:
        geometry: A line or polygon.
        tmp_path: Pytest temporary directory.

    Returns:
        Nothing.

    Example:
        >>> test_write_raises_and_leaves_destination_alone(box(0, 0, 1, 1), path)
    """
    existing = tmp_path / "existing.pmtiles"
    existing.write_bytes(b"keep this archive")
    missing = tmp_path / "missing.pmtiles"
    stream = io.BytesIO()
    layers = {"points": _frame(Point(0, 0)), "other": _frame(geometry)}

    for output in (existing, missing, stream):
        with pytest.raises(GeometryClippingError, match="conda-forge"):
            write(layers, output, min_zoom=0, max_zoom=0)

    assert existing.read_bytes() == b"keep this archive"
    assert not missing.exists()
    assert stream.getvalue() == b""


@pytest.mark.integration
@pytest.mark.usefixtures("broken_clipping")
@pytest.mark.parametrize(
    "geometries",
    [
        (Point(0, 0), MultiPoint([(1, 1), (2, 2)])),
        # The polygon is outside the Web Mercator extent, so it is never written.
        (Point(0, 0), box(0, 87, 1, 88)),
    ],
)
@pytest.mark.filterwarnings("ignore::UserWarning")
def test_write_keeps_working_when_only_points_are_written(
    geometries: tuple[BaseGeometry, ...],
) -> None:
    """Points need no clipping, so a broken GDAL can still write them.

    Args:
        geometries: Rows where only points end up in the archive.

    Returns:
        Nothing.

    Example:
        >>> test_write_keeps_working_when_only_points_are_written((Point(0, 0),))
    """
    stream = io.BytesIO()

    write({"layer": _frame(*geometries)}, stream, min_zoom=0, max_zoom=0)

    assert stream.getvalue().startswith(b"PMTiles")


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

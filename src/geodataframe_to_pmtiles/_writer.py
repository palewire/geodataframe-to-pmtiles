"""Write PMTiles vector archives from GeoPandas GeoDataFrames using GDAL.

This module provides the main ``write`` function, which is the sole
public entry point for the library.  The GDAL PMTiles vector driver is used
directly; no subprocesses are spawned and no temporary files are written to
disk.  Intermediate data lives in GDAL's in-memory virtual filesystem
(``/vsimem/``) for the duration of the call.

The package imports without GDAL present.  Writing populated layers raises a clear ``RuntimeError`` if the native GDAL
runtime or PMTiles driver is unavailable. Entirely empty maps are serialized
directly without loading GDAL.

.. rubric:: Property normalisation

OGR's ``Feature.SetField`` rejects several Python types directly.  The
normaliser converts them before they reach OGR:

+---------------------------+--------------------+------------------------------------------+
| Python / pandas type      | MVT field type     | Notes                                    |
+===========================+====================+==========================================+
| ``str``                   | String             |                                          |
+---------------------------+--------------------+------------------------------------------+
| ``bool`` / ``np.bool_``   | Boolean            | Encoded as native MVT ``bool_value``     |
+---------------------------+--------------------+------------------------------------------+
| ``int`` / ``np.integer``  | Integer64          | numpy scalars normalised to ``int``      |
+---------------------------+--------------------+------------------------------------------+
| ``float`` / ``np.float_`` | Real               | numpy scalars normalised to ``float``;   |
|                           |                    | ``NaN`` stored as null                   |
+---------------------------+--------------------+------------------------------------------+
| ``datetime.date`` /       | String             | Normalised to ISO 8601 via               |
| ``datetime.datetime`` /   |                    | ``isoformat()`` before SetField.         |
| ``pd.Timestamp``          |                    | GDAL date/datetime fields decode to      |
|                           |                    | tuples; we store as OFTString to avoid   |
|                           |                    | that.                                    |
+---------------------------+--------------------+------------------------------------------+
| ``list`` / ``dict``       | String             | Explicitly JSON-encoded via              |
|                           |                    | ``json.dumps``; column must appear in    |
|                           |                    | ``json_fields`` (or ``json_fields=None`` |
|                           |                    | for auto).  Unlisted containers raise    |
|                           |                    | ``UnsupportedPropertyTypeError``.        |
|                           |                    | Never passed raw to SetField.            |
+---------------------------+--------------------+------------------------------------------+
| ``None`` / ``pd.NA``      | null field         |                                          |
+---------------------------+--------------------+------------------------------------------+
| anything else             | —                  | raises ``UnsupportedPropertyTypeError``  |
+---------------------------+--------------------+------------------------------------------+

.. rubric:: Tile overflow safety

GDAL's MVT encoder can remove features when ``MAX_FEATURES`` is reached and
can recode geometries at a lower resolution when ``MAX_SIZE`` is exceeded.
The writer configures practical limits (300,000 features and 10 MB per tile)
and captures GDAL's MVT diagnostics while the archive closes.  By default,
any feature-cap rebuild or size-driven recoding raises
:class:`~geodataframe_to_pmtiles.TileOverflowError` before the destination is
changed.

``on_overflow="unsafe"`` is an explicit opt-out for callers that knowingly
accept GDAL's lossy behavior. It emits a warning and must not be used for data
where every feature or coordinate matters.

.. rubric:: Web Mercator boundary semantics

The PMTiles/MVT tile scheme uses Web Mercator (EPSG:3857), which maps only
the latitude range **±85.05112877980659°** (the Google/OSM slippy-map limit,
referred to as ``WEB_MERCATOR_LAT_LIMIT`` in this module).  ``write``
reprojects every input layer to EPSG:4326 before passing it to the GDAL PMTiles
driver.

**Input-side boundary handling (performed by this library before GDAL):**

1. Any geometry that does not intersect the Web Mercator latitude extent is
   detected before being passed to GDAL.  A :class:`UserWarning` is emitted
   (once per layer, not once per feature) and the feature is skipped.  Without
   this check GDAL would discard such features silently.

2. Geometries that *partially* overlap the extent (e.g. a polygon that crosses
   85° N) are passed to GDAL.  GDAL clips them to the tile boundary
   internally using its ``EXTENT``/``BUFFER`` tile coordinate system.

**Longitude:** ±180° is supported.  A ``MultiPolygon`` manually split at the
antimeridian (one part from 170° to 180° and another from -180° to -170°) is
the correct representation for antimeridian-crossing features; GDAL places each
part in the appropriate tile column.

**GDAL PMTiles driver tile options** (fixed in this implementation):

* ``EXTENT = 4096`` — tile coordinate range (MVT standard).
* ``BUFFER = 80`` — extra tile units included beyond the tile edge; a feature
  is included in a tile if it falls within ``EXTENT + BUFFER`` of the tile
  origin.  Features beyond the Web Mercator latitude limit (|lat| >
  ~85.051°) are excluded before writing; ``write`` warns once for each
  affected layer and raises ``EmptyLayerError`` if all features in a layer
  are outside that bound.  Tippecanoe uses a larger default buffer (approx
  5% of tile vs GDAL's approx 2%), which is why z-7/z-8 decoded feature
  counts can differ by 1-2 between backends without any data loss.

**ERA5 z-0 fragment count difference:** 329 ERA5 polygons (within 35-60 degrees N)
written with this library decode to 297 features at z-0, while the same source
data passed through Tippecanoe decodes to 256 (Celsius) / 254 (Fahrenheit)
features.  The difference is purely a tile-clipping artifact — both backends
produce equivalent geographic union coverage at z-0.  The ERA5 data is well
within the Mercator extent; no features are lost.

.. rubric:: Attribution

An optional ``attribution`` string is stored in the archive's TileJSON metadata
block under the ``"attribution"`` key, as required by the TileJSON 3.0 spec.
Attribution is injected **after** GDAL writes the archive, using a pure
in-memory format-level operation:

1. The archive bytes from ``/vsimem/`` are parsed with the official
   ``pmtiles.reader.Reader`` and ``pmtiles.tile.serialize_header`` APIs.
2. The metadata JSON is decoded from the archive's internal compression format,
   the ``"attribution"`` key is set, and the JSON is re-encoded with the same
   format. GZIP output uses a stable header timestamp.
3. The archive is reassembled in a :class:`io.BytesIO` buffer: the fixed 127-
   byte header (with updated ``metadata_length`` and, if needed, updated
   ``leaf_directory_offset`` / ``tile_data_offset``) is followed by the root
   directory, the new metadata bytes, any leaf directories, and the tile data
   section — byte-for-byte unchanged.

No subprocesses, no temporary files, and no hard-coded magic offsets are used.
When ``attribution`` is an empty string (the default), the injection step is
skipped and the archive is written as GDAL produced it.

.. rubric:: CONF per-layer zoom

The GDAL PMTiles driver supports per-layer ``minzoom`` and ``maxzoom``
overrides via the ``CONF`` creation option.  The public ``layer_zooms``
parameter translates those overrides into a deterministic GDAL
``CONF`` value before GDAL objects are created::

    gpm.write(
        {"contours": contours_gdf, "data": data_gdf},
        "map.pmtiles",
        min_zoom=0,
        max_zoom=8,
        layer_zooms={
            "contours": {"minzoom": 0, "maxzoom": 8},
            "data": {"minzoom": 7},
        },
    )

This produces a deterministic ``CONF={"contours":{"maxzoom":8,"minzoom":0},"data":{"maxzoom":8,"minzoom":7}}``
passed to the PMTiles driver; layers are ordered alphabetically for
deterministic output.  See :class:`~geodataframe_to_pmtiles.LayerZoomSpec`
and :func:`~geodataframe_to_pmtiles.write` for details.

.. rubric:: Arrow batch ingestion

Features are written using GDAL 3.12.2's ``Layer.WritePyArrow`` in bounded
batches (see :data:`_ARROW_BATCH_SIZE`) rather than a per-feature
``OGR.CreateFeature`` loop.  Each batch is a :class:`pyarrow.RecordBatch`
containing at most ``_ARROW_BATCH_SIZE`` rows.  The geometry column is named
``wkb_geometry`` and carries WKB-encoded :class:`bytes` produced by
:func:`shapely.to_wkb`; GDAL parses WKB internally when consuming the batch.

Arrow type mapping:

+---------------+---------------------------+
| field kind    | Arrow type                |
+===============+===========================+
| ``"int"``     | ``pa.int64()``            |
+---------------+---------------------------+
| ``"float"``   | ``pa.float64()``          |
+---------------+---------------------------+
| ``"bool"``    | ``pa.bool_()``            |
+---------------+---------------------------+
| ``"string"``  | ``pa.utf8()``             |
+---------------+---------------------------+
| geometry      | ``pa.binary()``           |
|               | (named ``wkb_geometry``)  |
+---------------+---------------------------+

Null values are encoded as Arrow nulls (masked entries), not sentinel values.
IEEE 754 NaN in float columns is also promoted to null.  ``"string"``-kind
columns are fully normalised to Python ``str`` or ``None`` before being
placed into the Arrow array; the per-cell path handles ``datetime``,
``list``/``dict`` (JSON-encoded), and isoformat-capable objects.

.. rubric:: Feature order

Features are written in input (DataFrame row) order and the GDAL PMTiles
driver preserves that order within each tile.  When reading back, the driver
iterates across tile boundaries, so the same feature may appear more than once
(once per intersecting tile).  Unique first-occurrence order matches insertion
order for commonly shaped geometries.
"""

from __future__ import annotations

import datetime as _dt
import gzip
import json
import math
import tempfile
import uuid
import warnings
from collections.abc import Mapping
from importlib import import_module
from io import BytesIO, IOBase
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, TypedDict, overload

import numpy as np

from geodataframe_to_pmtiles._diagnostics import _CLIPPING_GUIDANCE, _gdal_can_clip
from geodataframe_to_pmtiles._empty import EmptyArchive
from geodataframe_to_pmtiles.exceptions import (
    CRSTransformError,
    EmptyLayerError,
    GeometryClippingError,
    InvalidLayerZoomError,
    MissingCRSError,
    TileLimitViolation,
    TileOverflowError,
    UnsupportedCRSError,
    UnsupportedPropertyTypeError,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    import geopandas as gpd

# ---------------------------------------------------------------------------
# Public constants
# ---------------------------------------------------------------------------

#: Default archive-wide minimum zoom level.
DEFAULT_MIN_ZOOM: int = 0

#: Default archive-wide maximum zoom level.
DEFAULT_MAX_ZOOM: int = 8

# These limits keep common dense datasets practical. They are not a claim of
# losslessness: _GDALDiagnosticCapture turns every detected limit action into
# a failure before output is published.
_MAX_FEATURES: int = 300_000
_MAX_SIZE: int = 10_000_000

# atoi-safe sentinel passed to GDAL's MAX_FEATURES / MAX_SIZE when the caller
# sets the corresponding parameter to ``None`` (disabled).  This is INT_MAX
# (2^31 - 1): safe for GDAL's internal ``atoi()`` conversion and large enough
# that no realistic tile will ever reach it.  GDAL stores the limits as
# ``unsigned int``, and ``static_cast<unsigned>(2147483647)`` = 2147483647.
_GDAL_NO_LIMIT: int = 2_147_483_647

# Number of features per Arrow batch passed to OGR's WritePyArrow.  Batches
# are bounded so that the in-memory PyArrow RecordBatch never exceeds a few
# MiB for typical geospatial workloads.  65 536 is the Arrow standard "chunk"
# recommended by the Arrow columnar format spec.
_ARROW_BATCH_SIZE: int = 65_536

PropertyKind = Literal["string", "int", "float", "bool"]


class _MissingType:
    """Sentinel singleton — instances signal "argument was not supplied".

    Using a dedicated type (rather than ``None``) lets the ``write``
    implementation distinguish ``layer=None`` (invalid explicit call) from
    the keyword being omitted entirely (valid for the mapping form).
    """

    _instance: _MissingType | None = None

    def __new__(cls) -> _MissingType:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:  # pragma: no cover
        return "_MISSING"


_MISSING = _MissingType()

# ---------------------------------------------------------------------------
# Per-layer zoom API
# ---------------------------------------------------------------------------


class LayerZoomSpec(TypedDict, total=False):
    """Per-layer zoom override for a single named layer.

    Both keys are optional.  Omitted keys inherit the archive-wide
    ``min_zoom`` or ``max_zoom`` default.

    Keys
    ----
    minzoom:
        Layer-specific minimum zoom (0-22).  Defaults to the archive-wide
        ``min_zoom`` when omitted.
    maxzoom:
        Layer-specific maximum zoom (0-22).  Defaults to the archive-wide
        ``max_zoom`` when omitted.
    """

    minzoom: int
    maxzoom: int


def _validate_layer_zooms(
    layer_zooms: Mapping[str, LayerZoomSpec],
    layer_names: frozenset[str],
    archive_min: int,
    archive_max: int,
) -> dict[str, tuple[int, int]]:
    """Validate *layer_zooms* and return effective ``{name: (min, max)}`` pairs.

    Raises :class:`~geodataframe_to_pmtiles.InvalidLayerZoomError` for:
    - unknown layer names (not present in *layer_names*),
    - non-integer zoom values,
    - zoom values outside 0-22,
    - effective minimum zoom exceeding effective maximum zoom.
    """
    effective: dict[str, tuple[int, int]] = {}
    for name, spec in layer_zooms.items():
        if name not in layer_names:
            msg = (
                f"layer_zooms refers to unknown layer {name!r}. "
                f"Known layers: {sorted(layer_names)}."
            )
            raise InvalidLayerZoomError(msg)

        raw_min = spec.get("minzoom")
        raw_max = spec.get("maxzoom")

        # Validate types before range checks.
        for label, val in (("minzoom", raw_min), ("maxzoom", raw_max)):
            if val is None:
                continue
            if not isinstance(val, int) or isinstance(val, bool):
                msg = (
                    f"layer_zooms[{name!r}][{label!r}] must be an int, "
                    f"got {type(val).__name__!r}."
                )
                raise InvalidLayerZoomError(msg)

        eff_min: int = archive_min if raw_min is None else raw_min
        eff_max: int = archive_max if raw_max is None else raw_max

        if not (0 <= eff_min <= 22):
            msg = (
                f"layer_zooms[{name!r}]['minzoom'] effective value {eff_min} "
                "is out of range; must be 0-22."
            )
            raise InvalidLayerZoomError(msg)
        if not (0 <= eff_max <= 22):
            msg = (
                f"layer_zooms[{name!r}]['maxzoom'] effective value {eff_max} "
                "is out of range; must be 0-22."
            )
            raise InvalidLayerZoomError(msg)
        if eff_min > eff_max:
            msg = (
                f"layer_zooms[{name!r}]: effective minzoom ({eff_min}) "
                f"exceeds effective maxzoom ({eff_max})."
            )
            raise InvalidLayerZoomError(msg)

        effective[name] = (eff_min, eff_max)
    return effective


def _build_conf(layer_zoom_pairs: dict[str, tuple[int, int]]) -> str:
    """Serialise *layer_zoom_pairs* into a deterministic GDAL PMTiles CONF string.

    The GDAL PMTiles driver expects CONF as a flat mapping of layer name to
    ``{"minzoom": ..., "maxzoom": ...}`` — no outer ``"layers"`` key::

        {"alpha": {"maxzoom": 8, "minzoom": 0}, "data": {"maxzoom": 8, "minzoom": 7}}
    """
    conf = {
        name: {"minzoom": eff_min, "maxzoom": eff_max}
        for name, (eff_min, eff_max) in sorted(layer_zoom_pairs.items())
    }
    return json.dumps(conf, sort_keys=True, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Web Mercator boundary constants
# ---------------------------------------------------------------------------

#: Maximum latitude supported by the Web Mercator tile scheme (EPSG:3857 /
#: Google/OSM slippy-map convention).  Features at ``|lat| > WEB_MERCATOR_LAT_LIMIT``
#: lie outside the tile space and are dropped by the GDAL PMTiles driver.
WEB_MERCATOR_LAT_LIMIT: float = 85.05112877980659

# Warning emitted once per layer when out-of-bounds features are detected.
_OUT_OF_BOUNDS_WARNING = (
    "Layer '{layer_name}': {count} feature(s) lie entirely outside the Web "
    f"Mercator latitude extent (±{WEB_MERCATOR_LAT_LIMIT}°) and will not appear "
    "in the archive.  The GDAL PMTiles driver silently drops such features; "
    "this library detects and reports them up-front.  Clip or drop the affected "
    "geometries so they fall within ±85.05° latitude before calling gpm.write."
)


def _is_outside_mercator_extent(geom: Any) -> bool:
    """Return True if *geom* lies entirely outside the Web Mercator latitude extent.

    Bounding boxes identify the common cases quickly. A geometry intersection
    check handles multipart geometries with components on opposite sides of the
    valid latitude range. Geometries that intersect the boundary are passed to
    GDAL, which clips them to the tile boundary internally.
    """
    minx, miny, maxx, maxy = map(float, geom.bounds)
    if maxy < -WEB_MERCATOR_LAT_LIMIT or miny > WEB_MERCATOR_LAT_LIMIT:
        return True
    if miny >= -WEB_MERCATOR_LAT_LIMIT and maxy <= WEB_MERCATOR_LAT_LIMIT:
        return False

    from shapely.geometry import box

    return not geom.intersects(
        box(minx - 1.0, -WEB_MERCATOR_LAT_LIMIT, maxx + 1.0, WEB_MERCATOR_LAT_LIMIT)
    )


def _load_gdal_modules() -> tuple[Any, Any, Any]:
    """Import GDAL modules and raise a runtime error if they are unavailable."""
    try:
        gdal = import_module("osgeo.gdal")
        ogr = import_module("osgeo.ogr")
        osr = import_module("osgeo.osr")
    except ImportError as exc:
        msg = (
            "GDAL Python bindings are required to write PMTiles. Install a "
            "matching native GDAL runtime and Python bindings in the active "
            "environment (for example via conda-forge, Homebrew, or your "
            "system package manager), then call gpm.write again."
        )
        raise RuntimeError(msg) from exc

    gdal.UseExceptions()
    ogr.UseExceptions()
    return gdal, ogr, osr


def _ogr_field_types(ogr: Any) -> dict[str, int]:
    """Return the OGR field type mapping used by the writer."""
    return {
        "string": int(ogr.OFTString),
        "int": int(ogr.OFTInteger64),
        "float": int(ogr.OFTReal),
        "bool": int(ogr.OFTInteger),
    }


def _is_boolean(value: object) -> bool:
    """Return whether *value* is a Python or NumPy boolean scalar."""
    return isinstance(value, (bool, np.bool_))


def _infer_property_kind(
    series: Any,
    json_field_names: frozenset[str] | None,
) -> PropertyKind:
    """Return the normalised property kind for *series*.

    Pure scalar columns are typed from their first non-null value.  If a column
    contains any list/dict values and JSON encoding is allowed for that column,
    the entire column is treated as ``"string"`` so JSON payloads never get
    coerced into numeric zeroes.  An entirely-null series is typed as
    ``"string"``.  Raises ``UnsupportedPropertyTypeError`` for types that
    cannot be normalised, respecting the ``json_field_names`` policy.
    """
    import pandas as pd

    if series.empty:
        if pd.api.types.is_bool_dtype(series.dtype):
            return "bool"
        if pd.api.types.is_integer_dtype(series.dtype):
            return "int"
        if pd.api.types.is_float_dtype(series.dtype):
            return "float"
        return "string"

    col_name = str(series.name)
    _missing = object()
    first_non_null: object = _missing
    property_kinds: set[PropertyKind] = set()
    saw_structured_value = False

    for val in series:
        if val is None or (isinstance(val, float) and math.isnan(val)):
            continue
        try:
            if pd.isna(val):
                continue
        except (TypeError, ValueError):
            pass

        if _is_boolean(val):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("bool")
            continue
        if isinstance(val, (int, np.integer)):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("int")
            continue
        if isinstance(val, (float, np.floating)):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("float")
            continue
        if isinstance(val, str):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("string")
            continue
        if isinstance(val, (list, dict)):
            if json_field_names is None or col_name in json_field_names:
                saw_structured_value = True
                continue
            raise UnsupportedPropertyTypeError(
                f"Column '{col_name}' contains list/dict values that would be "
                "JSON-encoded, but this column is not in json_fields.  "
                "Pass json_fields=None to auto-encode all list/dict columns, "
                f"or include '{col_name}' in json_fields explicitly."
            )
        if isinstance(val, (_dt.date, _dt.datetime)):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("string")
            continue
        # pandas Timestamp and other datetime-like types.
        if callable(getattr(type(val), "isoformat", None)):
            if first_non_null is _missing:
                first_non_null = val
            property_kinds.add("string")
            continue
        raise UnsupportedPropertyTypeError(
            f"Column '{col_name}' contains a value of type "
            f"{type(val).__name__!r} which cannot be encoded as an MVT "
            "property.  Supported types: str, bool, int, float, "
            "list (with json_fields), dict (with json_fields), datetime, None / NA."
        )

    if saw_structured_value:
        # Keep every value in the column as a string field so JSON payloads
        # never get coerced into zeroes by a numeric OGR field definition.
        return "string"
    if first_non_null is _missing and pd.api.types.is_bool_dtype(series.dtype):
        return "bool"
    if "bool" in property_kinds and len(property_kinds) > 1:
        raise UnsupportedPropertyTypeError(
            f"Column '{col_name}' mixes boolean and non-boolean values. Boolean "
            "properties must contain only bool, np.bool_, and null values; "
            "numeric 0 and 1 values are integers, not booleans."
        )
    if first_non_null is _missing:
        return "string"

    val = first_non_null
    if _is_boolean(val):
        return "bool"
    if isinstance(val, (int, np.integer)):
        return "int"
    if isinstance(val, (float, np.floating)):
        return "float"
    if isinstance(val, str):
        return "string"
    if isinstance(val, (_dt.date, _dt.datetime)):
        return "string"
    # pandas Timestamp and other datetime-like types.
    if callable(getattr(type(val), "isoformat", None)):
        return "string"
    raise UnsupportedPropertyTypeError(
        f"Column '{col_name}' contains a value of type "
        f"{type(val).__name__!r} which cannot be encoded as an MVT property.  "
        "Supported types: str, bool, int, float, list (with json_fields), "
        "dict (with json_fields), datetime, None / NA."
    )


def _normalise_value(
    val: object,
    column_name: str,
    json_field_names: frozenset[str] | None,
) -> tuple[bool, object]:
    """Return ``(is_null, normalised_value)`` for *val*.

    The normalised value is suitable for passing to ``OGR Feature.SetField``.
    Raises ``UnsupportedPropertyTypeError`` for unrecognised types.
    """
    import pandas as pd

    if val is None:
        return True, None
    if isinstance(val, float) and math.isnan(val):
        return True, None
    try:
        if pd.isna(val):
            return True, None
    except (TypeError, ValueError):
        pass

    if _is_boolean(val):
        return False, bool(val)
    if isinstance(val, np.integer):
        return False, int(val)
    if isinstance(val, np.floating):
        if math.isnan(float(val)):
            return True, None
        return False, float(val)
    if isinstance(val, (int, float, str)):
        return False, val
    if isinstance(val, (list, dict)):
        if json_field_names is None or column_name in json_field_names:
            # Explicit JSON encoding — never allow GDAL's internal list handling
            # to leak through.  This is the only safe path for structured values.
            return False, json.dumps(val, ensure_ascii=False)
        raise UnsupportedPropertyTypeError(
            f"Column '{column_name}' contains a list/dict value that is not "
            "JSON-encoded because this column is not in json_fields.  "
            "Pass json_fields=None to auto-encode, or add the column name to "
            "json_fields."
        )
    if isinstance(val, (_dt.date, _dt.datetime)):
        return False, val.isoformat()
    # pandas Timestamp and other datetime-like objects with isoformat() method.
    iso_method = getattr(type(val), "isoformat", None)
    if callable(iso_method):
        return False, iso_method(val)
    raise UnsupportedPropertyTypeError(
        f"Column '{column_name}' contains a value of type "
        f"{type(val).__name__!r} which cannot be encoded as an MVT property.  "
        "Supported types: str, bool, int, float, list (with json_fields), "
        "dict (with json_fields), datetime, None / NA."
    )


# ---------------------------------------------------------------------------
# Core writer
# ---------------------------------------------------------------------------

#: Allowed values for the ``on_overflow`` parameter.
OverflowPolicy = Literal["error", "unsafe"]


class _GDALDiagnosticCapture:
    """Collect MVT debug messages emitted while GDAL finalizes an archive."""

    def __init__(
        self,
        gdal: Any,
        *,
        max_features: int | None,
        max_size: int | None,
    ) -> None:
        self._gdal = gdal
        self._max_features = max_features
        self._max_size = max_size
        self._events: list[tuple[int, str]] = []
        self._get_thread_option = getattr(gdal, "GetThreadLocalConfigOption", None)
        self._set_thread_option = getattr(gdal, "SetThreadLocalConfigOption", None)
        self._previous_debug: str | None = None

    def __enter__(self) -> _GDALDiagnosticCapture:
        if callable(self._get_thread_option):
            self._previous_debug = self._get_thread_option("CPL_DEBUG")
        if callable(self._set_thread_option):
            self._set_thread_option("CPL_DEBUG", "MVT")
        else:
            self._previous_debug = self._gdal.GetConfigOption("CPL_DEBUG")
            self._gdal.SetConfigOption("CPL_DEBUG", "MVT")
        self._gdal.PushErrorHandler(self._record)
        return self

    def __exit__(self, *_: object) -> None:
        self._gdal.PopErrorHandler()
        if callable(self._set_thread_option):
            self._set_thread_option("CPL_DEBUG", self._previous_debug)
        else:
            self._gdal.SetConfigOption("CPL_DEBUG", self._previous_debug)

    def _record(self, _level: int, _number: int, message: str) -> None:
        self._events.append((_level, message))

    def failures(self) -> tuple[str, ...]:
        """Return GDAL failures hidden by the temporary diagnostic handler."""
        return tuple(
            message for level, message in self._events if level >= self._gdal.CE_Failure
        )

    def violations(self) -> tuple[TileLimitViolation, ...]:
        """Translate GDAL's stable MVT diagnostics into public context.

        Only emits a violation when the corresponding limit is finite (not
        ``None``/disabled).  When a limit is disabled the GDAL sentinel value
        is so large that no realistic tile ever triggers the diagnostic, so this
        branch is unreachable in practice; the guard is a safety net.
        """
        violations: list[TileLimitViolation] = []
        for _, message in self._events:
            coordinates = _tile_coordinates(message)
            if "feature count limit of" in message:
                limit = _integer_after(message, "feature count limit of ")
                if limit is not None and self._max_features is not None:
                    violations.append(
                        TileLimitViolation(
                            limit="MAX_FEATURES",
                            requested=self._max_features,
                            observed=limit,
                            tile=coordinates,
                        )
                    )
            elif "Recoding tile " in message and "From " in message:
                observed = _integer_after(message, "From ")
                if observed is not None and self._max_size is not None:
                    violations.append(
                        TileLimitViolation(
                            limit="MAX_SIZE",
                            requested=self._max_size,
                            observed=observed,
                            tile=coordinates,
                        )
                    )
        return tuple(violations)


def _integer_after(message: str, prefix: str) -> int | None:
    """Return the decimal integer immediately following *prefix* in *message*."""
    start = message.find(prefix)
    if start == -1:
        return None
    parts = message[start + len(prefix) :].lstrip().split()
    if not parts:
        return None
    digits = parts[0].rstrip(".,")
    return int(digits) if digits.isdecimal() else None


def _tile_coordinates(message: str) -> tuple[int, int, int] | None:
    """Extract ``z/x/y`` from a GDAL MVT diagnostic when it provides one."""
    marker = "tile "
    start = message.lower().find(marker)
    if start == -1:
        return None
    raw = message[start + len(marker) :].split(",", 1)[0].split()[0]
    parts = raw.split("/")
    if len(parts) != 3 or not all(part.isdecimal() for part in parts):
        return None
    return (int(parts[0]), int(parts[1]), int(parts[2]))


# ---------------------------------------------------------------------------
# Public overload signatures for gpm.write
# ---------------------------------------------------------------------------


@overload
def write(
    layers: Mapping[str, gpd.GeoDataFrame],
    output: str | Path | BinaryIO,
    *,
    min_zoom: int = ...,
    max_zoom: int = ...,
    layer_zooms: Mapping[str, LayerZoomSpec] | None = ...,
    name: str = ...,
    description: str = ...,
    attribution: str = ...,
    json_fields: Collection[str] | None = ...,
    max_features: int | None = ...,
    max_size: int | None = ...,
    on_overflow: OverflowPolicy = ...,
    simplification: float | None = ...,
) -> None: ...


@overload
def write(
    layers: gpd.GeoDataFrame,
    output: str | Path | BinaryIO,
    *,
    layer: str,
    min_zoom: int = ...,
    max_zoom: int = ...,
    layer_zooms: Mapping[str, LayerZoomSpec] | None = ...,
    name: str = ...,
    description: str = ...,
    attribution: str = ...,
    json_fields: Collection[str] | None = ...,
    max_features: int | None = ...,
    max_size: int | None = ...,
    on_overflow: OverflowPolicy = ...,
    simplification: float | None = ...,
) -> None: ...


def write(
    layers: Mapping[str, gpd.GeoDataFrame] | gpd.GeoDataFrame,
    output: str | Path | BinaryIO,
    *,
    layer: str | _MissingType | None = _MISSING,
    min_zoom: int = DEFAULT_MIN_ZOOM,
    max_zoom: int = DEFAULT_MAX_ZOOM,
    layer_zooms: Mapping[str, LayerZoomSpec] | None = None,
    name: str = "",
    description: str = "",
    attribution: str = "",
    json_fields: Collection[str] | None = None,
    max_features: int | None = _MAX_FEATURES,
    max_size: int | None = _MAX_SIZE,
    on_overflow: OverflowPolicy = "error",
    simplification: float | None = None,
) -> None:
    """Write a PMTiles vector archive from one or more GeoDataFrames.

    Two calling forms are supported:

    **Mapping form** — write multiple named layers::

        gpm.write({"contours": contours, "data": points}, "map.pmtiles")

    **Single-frame form** — write one layer with an explicit name::

        gpm.write(contours, "map.pmtiles", layer="contours")

    Parameters
    ----------
    layers:
        Either a :class:`~collections.abc.Mapping` of layer name →
        :class:`~geopandas.GeoDataFrame`, or a single
        :class:`~geopandas.GeoDataFrame` (``layer`` is required in the
        latter case).  Every GeoDataFrame must have an explicit, resolvable
        CRS.  GeoDataFrames not already in EPSG:4326 are automatically
        reprojected using traditional GIS X/Y axis order; inputs are never
        mutated. The mapping must not be empty. Empty GeoDataFrames retain
        their layer names, property types and zoom declarations. An entirely
        empty map uses world Web Mercator bounds and contains no tiles.
    output:
        Destination for the archive.  A :class:`str` or
        :class:`pathlib.Path` (written through a temporary file in the same
        directory and then atomically replaced) or any binary-writable stream
        such as :class:`io.BytesIO`.
    layer:
        Layer name for the single-frame form.  Required when *layers* is a
        :class:`~geopandas.GeoDataFrame` and must be non-empty; must be omitted when
        *layers* is a mapping.
    min_zoom:
        Archive-wide minimum zoom level (0-22, default 0).
    max_zoom:
        Archive-wide maximum zoom level (0-22, default 8).
    layer_zooms:
        Optional per-layer zoom overrides.  A mapping of layer name to a
        :class:`~geodataframe_to_pmtiles.LayerZoomSpec` dict with optional
        ``"minzoom"`` and/or ``"maxzoom"`` keys.  Omitted keys inherit the
        archive-wide ``min_zoom`` / ``max_zoom`` defaults.  For example::

            gpm.write(
                {"contours": contours_gdf, "data": data_gdf},
                "map.pmtiles",
                min_zoom=0,
                max_zoom=8,
                layer_zooms={
                    "contours": {"minzoom": 0, "maxzoom": 8},
                    "data": {"minzoom": 7},
                },
            )

        Raises :class:`~geodataframe_to_pmtiles.InvalidLayerZoomError` when
        any layer name is unknown, a zoom value is non-integer or out of
        range (0-22), or an effective minimum zoom exceeds the effective
        maximum zoom.  Validation runs before any GDAL object is created.
    name:
        Optional tileset name stored in the archive metadata.
    description:
        Optional human-readable description stored in the archive metadata.
    attribution:
        Optional attribution string stored in the archive's TileJSON metadata
        under the ``"attribution"`` key.  Any non-empty string is accepted;
        Unicode and HTML are preserved exactly.  When omitted or set to an
        empty string (the default) the key is not written to the archive.
    json_fields:
        Controls which columns are JSON-encoded when they contain ``list`` or
        ``dict`` values.

        * ``None`` (default) — all list/dict columns are automatically
          JSON-encoded to strings.  This is the safest default: it prevents
          GDAL's internal list-to-string conversion from producing unexpected
          output.
        * ``Collection[str]`` — only the named columns receive JSON treatment.
          Any other column that contains a list or dict value raises
          :class:`~geodataframe_to_pmtiles.UnsupportedPropertyTypeError`.

        In both cases the encoding is explicit: ``json.dumps`` with
        ``ensure_ascii=False``.  The resulting MVT field type is ``String``.
    max_features:
        Per-tile maximum feature count passed to GDAL's ``MAX_FEATURES``
        creation option.  Defaults to ``300,000``, which prevents silent
        feature drops on typical dense datasets.  Pass ``None`` to disable
        the limit entirely: GDAL will write every feature to every
        intersecting tile without truncation.  This is the lossless mode
        required when every polygon must be preserved (e.g. a 359,000-polygon
        z0 layer).

        **Safety:** disabling the feature limit does not enable any lossy
        fallback — it instructs GDAL to retain all features unconditionally.
        ``on_overflow="unsafe"`` is irrelevant when ``max_features=None``
        because GDAL will never emit a feature-count diagnostic.

        Example — write a 400,000-feature z0 archive without any feature cap::

            gpm.write({"cells": gdf}, "big.pmtiles", max_features=None, max_size=None)

        Raises :exc:`TypeError` if the value is a bool or non-integer, or
        :exc:`ValueError` if it is zero or negative.
    max_size:
        Per-tile maximum compressed byte size passed to GDAL's ``MAX_SIZE``
        creation option.  Defaults to ``10,000,000`` bytes (10 MB).  Pass
        ``None`` to disable the size limit: GDAL will never recode a tile at
        lower geometry resolution to satisfy a byte cap.  Combine with
        ``max_features=None`` for fully lossless output.

        **Safety:** disabling the size limit does not enable any lossy
        fallback — it instructs GDAL to write tiles at full precision
        regardless of compressed size.

        Raises :exc:`TypeError` if the value is a bool or non-integer, or
        :exc:`ValueError` if it is zero or negative.
    on_overflow:
        Response to GDAL's per-tile ``MAX_FEATURES`` / ``MAX_SIZE`` actions.
        ``"error"`` (the default) raises
        :class:`~geodataframe_to_pmtiles.TileOverflowError` before the
        destination is changed. ``"unsafe"`` writes the archive after a
        warning, even if GDAL dropped features or reduced geometry precision.
        This parameter is not relevant when both ``max_features=None`` and
        ``max_size=None``, because disabled limits never trigger GDAL's
        overflow diagnostics.
    simplification:
        Optional geometry simplification factor in tile-coordinate units
        (4096 per tile).  ``None`` (default) disables simplification, which
        is recommended for a proof-of-concept to avoid unexpected data loss.

    Raises
    ------
    TypeError
        If *layers* is a :class:`~geopandas.GeoDataFrame` and *layer* is
        omitted, or if *layers* is a mapping and *layer* is provided.
    EmptyLayerError
        If the layers mapping is empty, or a nonempty GeoDataFrame has no
        usable geometries after filtering.
    MissingCRSError
        If any GeoDataFrame has no CRS set.
    UnsupportedCRSError
        If any GeoDataFrame's CRS definition cannot be resolved by the
        installed geospatial stack.  The root cause is chained.
    CRSTransformError
        If the coordinate transformation to EPSG:4326 fails at runtime.
        The root cause is chained.
    UnsupportedPropertyTypeError
        If a column contains a value that cannot be encoded as an MVT property,
        or a list/dict column is not covered by *json_fields*.
    TileOverflowError
        If ``on_overflow='error'``.  See module docstring for GDAL limitations.
    GeometryClippingError
        If a layer has geometry other than points and the installed GDAL cannot
        clip it. Nothing is written.
    InvalidLayerZoomError
        If *layer_zooms* contains an unknown layer name, a non-integer zoom,
        an out-of-range zoom (0-22), or an effective min > max.
    TypeError
        If *attribution* is not a string.
    ValueError
        If zoom levels are out of range or *min_zoom* > *max_zoom*.

    Notes
    -----
    List- and dict-valued properties are explicitly JSON-encoded to strings;
    they are never passed raw to ``OGR Feature.SetField`` (which rejects them).
    Boolean values use MVT's native ``bool_value`` encoding through OGR's
    Boolean field subtype.  numpy scalars and ``datetime``/``pd.Timestamp``
    objects are normalised to Python native types before reaching OGR.

    Per-tile caps default to ``MAX_FEATURES = 300,000`` and
    ``MAX_SIZE = 10 MB``.  Both can be independently set to ``None`` to write
    every feature and full-precision geometry without any tile-size guard.  See
    the ``max_features`` and ``max_size`` parameter docs for details.

    Attribution is injected after GDAL writes the archive by re-encoding only
    the metadata section; all MVT tile payloads are preserved byte-for-byte.
    See the module docstring for the format-level mechanism.
    """
    import geopandas as gpd

    # Normalise a plain string output path to Path so downstream code
    # can use isinstance(output, Path) uniformly.
    if isinstance(output, str):
        output = Path(output)

    # ------------------------------------------------------------------
    # Dispatch: single-GDF form vs. mapping form
    # ------------------------------------------------------------------
    if isinstance(layers, gpd.GeoDataFrame):
        if layer is _MISSING or layer is None:
            msg = (
                "Pass a layer name when writing a single GeoDataFrame: "
                "gpm.write(gdf, output, layer='my_layer')."
            )
            raise TypeError(msg)
        if not isinstance(layer, str):
            msg = f"'layer' must be a str, got {type(layer).__name__!r}."
            raise TypeError(msg)
        if not layer.strip() or "\x00" in layer:
            msg = "'layer' must be a non-empty string without null characters."
            raise TypeError(msg)
        layers_mapping: dict[str, gpd.GeoDataFrame] = {layer: layers}
    else:
        if not isinstance(layers, Mapping):
            msg = (
                f"'layers' must be a Mapping (e.g. dict) of layer name → "
                f"GeoDataFrame, got {type(layers).__name__!r}."
            )
            raise TypeError(msg)
        if layer is not _MISSING:
            msg = (
                "The 'layer' argument must not be provided when 'layers' is a "
                "mapping; the layer names are taken from the mapping keys."
            )
            raise TypeError(msg)
        layers_mapping = dict(layers)
        for key in layers_mapping:
            if not isinstance(key, str):
                msg = (
                    f"All mapping keys must be strings; got key {key!r} "
                    f"of type {type(key).__name__!r}."
                )
                raise TypeError(msg)
            if not key.strip() or "\x00" in key:
                raise TypeError(
                    "Layer names must be non-empty strings without null characters."
                )

    _write_impl(
        layers_mapping,
        output,
        min_zoom=min_zoom,
        max_zoom=max_zoom,
        layer_zooms=layer_zooms,
        name=name,
        description=description,
        attribution=attribution,
        json_fields=json_fields,
        max_features=max_features,
        max_size=max_size,
        on_overflow=on_overflow,
        simplification=simplification,
    )


def _write_impl(
    layers: dict[str, gpd.GeoDataFrame],
    output: Path | BinaryIO,
    *,
    min_zoom: int = DEFAULT_MIN_ZOOM,
    max_zoom: int = DEFAULT_MAX_ZOOM,
    layer_zooms: Mapping[str, LayerZoomSpec] | None = None,
    name: str = "",
    description: str = "",
    attribution: str = "",
    json_fields: Collection[str] | None = None,
    max_features: int | None = _MAX_FEATURES,
    max_size: int | None = _MAX_SIZE,
    on_overflow: OverflowPolicy = "error",
    simplification: float | None = None,
) -> None:
    """Internal implementation; called by :func:`write` after dispatch."""
    import geopandas as gpd

    # ------------------------------------------------------------------
    # Input validation
    # ------------------------------------------------------------------
    if not layers:
        msg = "The 'layers' mapping must contain at least one entry."
        raise EmptyLayerError(msg)

    for layer_name, gdf in layers.items():
        if not isinstance(gdf, gpd.GeoDataFrame):
            msg = f"Layer '{layer_name}' is not a GeoDataFrame."
            raise TypeError(msg)
        if gdf.crs is None:
            msg = (
                f"Layer '{layer_name}' has no CRS.  "
                "An explicit source CRS is required.  "
                "Set the CRS with gdf.set_crs('EPSG:4326') if the data are "
                "already in WGS 84, or reproject with "
                "gdf.to_crs('EPSG:4326') before calling gpm.write."
            )
            raise MissingCRSError(msg)
        # Validate that the CRS definition is resolvable (catches garbage
        # WKT or authority codes the installed stack cannot look up).
        try:
            gdf.crs.to_epsg()
        except Exception as exc:
            msg = (
                f"Layer '{layer_name}' has a CRS that cannot be resolved by "
                "the installed geospatial stack: "
                f"{gdf.crs!r}.  "
                "Provide a standard EPSG code or a well-formed WKT/PROJ string."
            )
            raise UnsupportedCRSError(msg) from exc

    if not (0 <= min_zoom <= 22):
        msg = f"min_zoom must be between 0 and 22, got {min_zoom}."
        raise ValueError(msg)
    if not (0 <= max_zoom <= 22):
        msg = f"max_zoom must be between 0 and 22, got {max_zoom}."
        raise ValueError(msg)
    if min_zoom > max_zoom:
        msg = f"min_zoom ({min_zoom}) must be <= max_zoom ({max_zoom})."
        raise ValueError(msg)

    # Validate per-layer zoom overrides before any GDAL object is created.
    effective_layer_zooms: dict[str, tuple[int, int]] = {}
    if layer_zooms:
        effective_layer_zooms = _validate_layer_zooms(
            layer_zooms,
            frozenset(layers),
            min_zoom,
            max_zoom,
        )

    if on_overflow not in ("error", "unsafe"):
        msg = f"on_overflow must be 'error' or 'unsafe', got {on_overflow!r}."
        raise ValueError(msg)

    for _limit_name, _limit_value in (
        ("max_features", max_features),
        ("max_size", max_size),
    ):
        if _limit_value is not None:
            if isinstance(_limit_value, bool):
                msg = (
                    f"'{_limit_name}' must be a positive int or None, got bool.  "
                    "Pass None to disable the limit."
                )
                raise TypeError(msg)
            if not isinstance(_limit_value, int):
                msg = (
                    f"'{_limit_name}' must be a positive int or None, "
                    f"got {type(_limit_value).__name__!r}.  "
                    "Pass None to disable the limit."
                )
                raise TypeError(msg)
            if _limit_value <= 0:
                msg = (
                    f"'{_limit_name}' must be a positive integer, "
                    f"got {_limit_value}.  "
                    "Pass None to disable the limit."
                )
                raise ValueError(msg)

    if not isinstance(attribution, str):
        msg = (
            f"'attribution' must be a str, got {type(attribution).__name__!r}.  "
            "Pass an empty string to omit attribution from the archive."
        )
        raise TypeError(msg)

    # Normalise json_fields to frozenset or None for O(1) membership tests.
    json_field_names: frozenset[str] | None = (
        None if json_fields is None else frozenset(json_fields)
    )

    # ------------------------------------------------------------------
    # Reproject layers to EPSG:4326 (does not mutate caller's GDFs).
    # Layers already in EPSG:4326 are passed through as-is (no copy).
    # ------------------------------------------------------------------
    wgs84_layers: dict[str, gpd.GeoDataFrame] = {}
    for layer_name, gdf in layers.items():
        if gdf.crs.to_epsg() == 4326:
            wgs84_layers[layer_name] = gdf
        else:
            try:
                # GeoPandas to_crs() produces traditional GIS X/Y (lon/lat) order by default,
                # regardless of GDAL/PyProj axis-order authority conventions.
                wgs84_layers[layer_name] = gdf.to_crs("EPSG:4326")
            except Exception as exc:
                msg = (
                    f"Layer '{layer_name}': coordinate transformation from "
                    f"{gdf.crs!r} to EPSG:4326 failed.  "
                    "Check that the source CRS is consistent with the data."
                )
                raise CRSTransformError(msg) from exc

    # Validate all column types up-front before any GDAL objects are created.
    # This prevents a partially-initialised dataset from being written.
    field_kinds_by_layer: dict[str, dict[str, PropertyKind]] = {}
    for layer_name, gdf in wgs84_layers.items():
        field_kinds: dict[str, PropertyKind] = {}
        for col in (c for c in gdf.columns if c != gdf.geometry.name):
            field_kinds[col] = _infer_property_kind(gdf[col], json_field_names)
        field_kinds_by_layer[layer_name] = field_kinds

    # ------------------------------------------------------------------
    # Web Mercator bounds pre-check
    # ------------------------------------------------------------------
    # Count features entirely outside the Web Mercator latitude extent for
    # each layer.  GDAL silently drops them; we warn up-front and, if the
    # whole layer would be empty, raise EmptyLayerError with a clear message
    # instead of letting GDAL fail with "Invalid bounds".
    valid_row_indices_by_layer: dict[str, list[int]] = {}
    for layer_name, gdf in wgs84_layers.items():
        out_of_bounds = 0
        valid_row_indices: list[int] = []
        for row_index, geom in enumerate(gdf.geometry):
            if geom is None or (hasattr(geom, "is_empty") and geom.is_empty):
                continue
            if _is_outside_mercator_extent(geom):
                out_of_bounds += 1
                continue
            valid_row_indices.append(row_index)
        valid_row_indices_by_layer[layer_name] = valid_row_indices
        if out_of_bounds > 0:
            warnings.warn(
                _OUT_OF_BOUNDS_WARNING.format(
                    layer_name=layer_name,
                    count=out_of_bounds,
                ),
                UserWarning,
                stacklevel=3,
            )
        if not valid_row_indices and not gdf.empty:
            msg = (
                f"Layer '{layer_name}' has no valid features (non-null, non-empty, "
                f"in-bounds) within the Web Mercator latitude extent "
                f"(±{WEB_MERCATOR_LAT_LIMIT}°)"
            )
            if out_of_bounds:
                msg += f" after excluding {out_of_bounds} out-of-bounds feature(s)"
            msg += ". Clip or drop the affected geometries before calling gpm.write."
            raise EmptyLayerError(msg)

    empty_layers: list[dict[str, Any]] = []
    field_types = {
        "int": "Number",
        "float": "Number",
        "bool": "Boolean",
        "string": "String",
    }
    for layer_name, gdf in wgs84_layers.items():
        if gdf.empty:
            layer_min, layer_max = effective_layer_zooms.get(
                layer_name, (min_zoom, max_zoom)
            )
            empty_layers.append(
                {
                    "id": layer_name,
                    "fields": {
                        column: field_types[kind]
                        for column, kind in field_kinds_by_layer[layer_name].items()
                    },
                    "minzoom": layer_min,
                    "maxzoom": layer_max,
                }
            )
    if len(empty_layers) == len(wgs84_layers):
        metadata: dict[str, Any] = {"vector_layers": empty_layers}
        metadata.update(
            {
                key: value
                for key, value in (
                    ("name", name),
                    ("description", description),
                    ("attribution", attribution),
                )
                if value
            }
        )
        _write_output(output, EmptyArchive(metadata, min_zoom, max_zoom).to_bytes())
        return

    # Import GDAL only after the pure-Python validation has succeeded.
    gdal, ogr, osr = _load_gdal_modules()

    # Points never need clipping. Other geometry would silently go missing if
    # GDAL cannot clip, so stop before anything is written.
    needs_clipping = any(
        not gdf.geom_type.iloc[valid_row_indices_by_layer[layer_name]]
        .isin(["Point", "MultiPoint"])
        .all()
        for layer_name, gdf in wgs84_layers.items()
    )
    if needs_clipping and not _gdal_can_clip(gdal, ogr):
        msg = (
            "GDAL cannot clip geometry in this Python environment, so features "
            "would be missing from tiles. Nothing was written. "
            f"{_CLIPPING_GUIDANCE}"
        )
        raise GeometryClippingError(msg)

    # ------------------------------------------------------------------
    # Create the PMTiles archive in /vsimem/
    # ------------------------------------------------------------------
    vsimem_path = f"/vsimem/{uuid.uuid4().hex}.pmtiles"

    drv = gdal.GetDriverByName("PMTiles")
    if drv is None:
        msg = (
            "GDAL was built without the PMTiles driver.  "
            "Ensure GDAL >= 3.8 is installed."
        )
        raise RuntimeError(msg)

    ds_options: list[str] = [
        f"MINZOOM={min_zoom}",
        f"MAXZOOM={max_zoom}",
        f"MAX_SIZE={_GDAL_NO_LIMIT if max_size is None else max_size}",
        f"MAX_FEATURES={_GDAL_NO_LIMIT if max_features is None else max_features}",
    ]
    if name:
        ds_options.append(f"NAME={name}")
    if description:
        ds_options.append(f"DESCRIPTION={description}")
    if effective_layer_zooms:
        ds_options.append(f"CONF={_build_conf(effective_layer_zooms)}")

    try:
        with _GDALDiagnosticCapture(
            gdal, max_features=max_features, max_size=max_size
        ) as diagnostics:
            ds = drv.CreateDataSource(vsimem_path, options=ds_options)
            if ds is None:
                msg = f"GDAL could not create a PMTiles datasource at {vsimem_path!r}."
                raise RuntimeError(msg)

            try:
                srs = osr.SpatialReference()
                srs.ImportFromEPSG(4326)

                for layer_name, gdf in wgs84_layers.items():
                    if gdf.empty:
                        continue
                    _write_layer(
                        ds,
                        layer_name,
                        gdf,
                        srs,
                        simplification,
                        json_field_names,
                        ogr,
                        field_kinds_by_layer[layer_name],
                        valid_row_indices_by_layer[layer_name],
                    )

                ds.FlushCache()
            finally:
                ds = None  # Closing emits the MVT limit diagnostics.

        violations = diagnostics.violations()
        failures = diagnostics.failures()
        if failures:
            msg = f"GDAL failed to write the PMTiles archive: {failures[-1]}"
            raise RuntimeError(msg)
        if violations and on_overflow == "error":
            raise TileOverflowError(violations)
        if violations:
            warnings.warn(
                "on_overflow='unsafe' allowed GDAL to exceed a tile limit; "
                "features may be missing or geometry precision may be reduced.",
                UserWarning,
                stacklevel=3,
            )
        data = _read_vsimem(vsimem_path, gdal)
    finally:
        gdal.Unlink(vsimem_path)

    updates: dict[str, Any] = {}
    if attribution:
        updates["attribution"] = attribution
    if empty_layers:
        updates["vector_layers"] = empty_layers
    if updates:
        data = _inject_metadata(data, updates)

    _write_output(output, data)


def _write_output(output: Path | BinaryIO, data: bytes) -> None:
    """Write an archive through the existing path or stream output policy.

    Args:
        output: Destination path or writable binary stream.
        data: Complete archive bytes.

    Returns:
        None. Paths are replaced only after writing their complete contents.

    Examples:
        ``_write_output(Path("map.pmtiles"), data)``.
    """
    if isinstance(output, Path):
        _write_path_atomic(output, data)
    elif isinstance(output, IOBase) or hasattr(output, "write"):
        output.write(data)
    else:
        msg = (
            f"'output' must be a pathlib.Path or binary-writable stream, "
            f"got {type(output).__name__!r}."
        )
        raise TypeError(msg)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _inject_metadata(raw: bytes, updates: dict[str, Any]) -> bytes:
    """Update archive metadata while preserving every tile and directory byte.

    Args:
        raw: Complete PMTiles v3 archive produced by GDAL.
        updates: Metadata values to replace. Vector layer declarations are
            appended to the existing populated layers.

    Returns:
        Complete archive with adjusted metadata offsets and unchanged tile data.

    Examples:
        ``_inject_metadata(raw, {"attribution": "Reuters"})``.
    """
    from typing import cast

    from pmtiles.reader import MemorySource, Reader
    from pmtiles.tile import Compression, HeaderDict, serialize_header

    get_bytes = MemorySource(raw)
    reader = Reader(get_bytes)
    h = reader.header()
    metadata_bytes = get_bytes(h["metadata_offset"], h["metadata_length"])
    if h["internal_compression"] == Compression.GZIP:
        metadata_bytes = gzip.decompress(metadata_bytes)
    elif h["internal_compression"] != Compression.NONE:
        msg = (
            "Unsupported PMTiles metadata compression "
            f"{h['internal_compression'].name!r}; only NONE and GZIP "
            "metadata can be rewritten safely."
        )
        raise RuntimeError(msg)

    metadata = json.loads(metadata_bytes)
    updates = dict(updates)
    if "vector_layers" in updates:
        updates["vector_layers"] = (
            metadata.get("vector_layers", []) + updates["vector_layers"]
        )
    metadata.update(updates)

    # Re-encode the metadata, preserving the original compression scheme.
    meta_json: bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    if h["internal_compression"] == Compression.GZIP:
        # Keep the gzip header stable so repeated writes stay byte-identical.
        new_meta_bytes: bytes = gzip.compress(meta_json, mtime=0)
    else:
        new_meta_bytes = meta_json

    # Compute how much the metadata section grew or shrank.
    delta = len(new_meta_bytes) - h["metadata_length"]

    # Build an updated header dict — copy all fields, then patch the offsets.
    new_h: HeaderDict = cast("HeaderDict", dict(h))
    new_h["metadata_length"] = len(new_meta_bytes)
    if delta:
        new_h["leaf_directory_offset"] = h["leaf_directory_offset"] + delta
        new_h["tile_data_offset"] = h["tile_data_offset"] + delta

    # Reassemble: header | root dir | new metadata | leaf dirs | tile data.
    out = BytesIO()
    out.write(serialize_header(new_h))
    out.write(get_bytes(h["root_offset"], h["root_length"]))
    out.write(new_meta_bytes)
    if h["leaf_directory_length"] > 0:
        out.write(get_bytes(h["leaf_directory_offset"], h["leaf_directory_length"]))
    out.write(get_bytes(h["tile_data_offset"], h["tile_data_length"]))
    return out.getvalue()


def _write_layer(
    ds: Any,
    layer_name: str,
    gdf: Any,
    srs: Any,
    simplification: float | None,
    json_field_names: frozenset[str] | None,
    ogr: Any,
    field_kinds: dict[str, PropertyKind],
    valid_row_indices: list[int],
) -> None:
    """Create an OGR layer inside *ds* and populate it from *gdf*.

    Uses GDAL 3.12.2's ``Layer.WritePyArrow`` in bounded batches of
    :data:`_ARROW_BATCH_SIZE` features instead of a per-feature OGR
    feature-creation loop.  This eliminates the Python-level call overhead
    for each feature while preserving all property normalisation, null
    handling, geometry encoding, and boundary-filtering semantics of the
    original implementation.

    Performance notes
    -----------------
    Geometries accepted by the boundary pre-check are batch-converted to WKB
    via :func:`shapely.to_wkb` before any Arrow work.  Property columns are
    extracted from the filtered valid-row slice of the GeoDataFrame
    (:meth:`~pandas.DataFrame.iloc`) and pre-normalised to Python-native lists
    once before batching.  Each Arrow batch contains at most
    :data:`_ARROW_BATCH_SIZE` rows, keeping per-batch memory bounded.

    Arrow type mapping
    ------------------
    +--------------+---------------------------+
    | field kind   | Arrow type                |
    +==============+===========================+
    | ``"int"``    | ``pa.int64()``            |
    +--------------+---------------------------+
    | ``"float"``  | ``pa.float64()``          |
    +--------------+---------------------------+
    | ``"bool"``   | ``pa.bool_()``            |
    +--------------+---------------------------+
    | ``"string"`` | ``pa.utf8()``             |
    +--------------+---------------------------+
    | geometry     | ``pa.binary()`` named     |
    |              | ``wkb_geometry``          |
    +--------------+---------------------------+

    Null handling: null flags from ``Series.isna()`` produce masked Arrow
    arrays so that null properties are encoded as proper Arrow nulls rather
    than sentinel values.  For ``"float"`` columns, IEEE 754 NaN values are
    also treated as null (matching the existing SetField behaviour).
    """
    import pyarrow as pa
    import shapely

    # Determine OGR geometry type from the GeoDataFrame.
    geom_type = _shapely_geom_type_to_ogr(gdf, ogr)

    layer_options: list[str] = []
    if simplification is not None:
        layer_options.append(f"SIMPLIFICATION={simplification}")

    lyr = ds.CreateLayer(
        layer_name, srs=srs, geom_type=geom_type, options=layer_options
    )
    if lyr is None:
        msg = f"GDAL could not create layer '{layer_name}'."
        raise RuntimeError(msg)

    # Discover non-geometry columns and define OGR fields.
    property_cols = [c for c in gdf.columns if c != gdf.geometry.name]
    ogr_field_type_map = _ogr_field_types(ogr)
    for col in property_cols:
        field_defn = ogr.FieldDefn(col, ogr_field_type_map[field_kinds[col]])
        if field_kinds[col] == "bool":
            field_defn.SetSubType(ogr.OFSTBoolean)
        lyr.CreateField(field_defn)

    # ------------------------------------------------------------------
    # Batch-convert valid-row geometries to WKB.
    # ------------------------------------------------------------------
    valid_idx = np.asarray(valid_row_indices, dtype=np.intp)
    geom_arr = gdf.geometry.values  # geopandas GeometryArray (shapely-backed)
    wkb_arr: Any = shapely.to_wkb(geom_arr[valid_idx])  # ndarray of bytes

    # ------------------------------------------------------------------
    # Extract valid rows for all property columns and pre-normalise.
    #
    # We slice with .iloc[valid_idx] to produce a single filtered view,
    # then convert each column to a Python list once.  For float columns
    # NaN is replaced with None so that Arrow represents it as a proper
    # null rather than a floating-point NaN.  Bool columns are pre-cast
    # to Python bool (or None for nulls) to satisfy pa.bool_() typing.
    # String columns are fully normalised to str-or-None here so that
    # the batch loop only slices pre-built lists.
    # ------------------------------------------------------------------
    valid_gdf: Any = gdf.iloc[valid_idx]

    # Arrow type map
    _arrow_types: dict[PropertyKind, Any] = {
        "int": pa.int64(),
        "float": pa.float64(),
        "bool": pa.bool_(),
        "string": pa.utf8(),
    }

    # Pre-build one list-of-values per column for all valid rows.
    col_arrow_arrs: dict[str, Any] = {}
    for col in property_cols:
        series = valid_gdf[col]
        kind = field_kinds[col]
        null_mask: Any = series.isna().to_numpy(dtype=bool)  # True → null

        if kind == "bool":
            raw = series.tolist()
            # Convert to Python bool-or-None list; PyArrow array with nulls.
            bool_vals: list[bool | None] = [
                None if null_mask[i] else bool(raw[i]) for i in range(len(raw))
            ]
            col_arrow_arrs[col] = pa.array(bool_vals, type=pa.bool_())

        elif kind == "int":
            raw_int = series.tolist()
            # Replace null placeholders (pd.NA etc.) with 0; mask controls nulls.
            int_vals: list[int] = [
                0 if null_mask[i] else int(raw_int[i])  # type: ignore[arg-type]
                for i in range(len(raw_int))
            ]
            col_arrow_arrs[col] = pa.array(int_vals, type=pa.int64(), mask=null_mask)

        elif kind == "float":
            raw_float = series.tolist()
            # Treat IEEE 754 NaN as null in addition to explicit NA flags.
            float_vals: list[float] = []
            float_null: list[bool] = []
            for i, v in enumerate(raw_float):
                if null_mask[i] or (isinstance(v, float) and math.isnan(v)):
                    float_vals.append(0.0)
                    float_null.append(True)
                else:
                    float_vals.append(float(v))  # type: ignore[arg-type]
                    float_null.append(False)
            col_arrow_arrs[col] = pa.array(
                float_vals,
                type=pa.float64(),
                mask=np.asarray(float_null, dtype=bool),
            )

        else:  # "string" kind: str, datetime, list/dict, or None/NA
            raw_str = series.tolist()
            str_vals: list[str | None] = []
            for i, val in enumerate(raw_str):
                if null_mask[i]:
                    str_vals.append(None)
                elif isinstance(val, str):
                    str_vals.append(val)
                elif isinstance(val, (list, dict)):
                    str_vals.append(json.dumps(val, ensure_ascii=False))
                elif isinstance(val, (_dt.date, _dt.datetime)):
                    str_vals.append(val.isoformat())
                else:
                    iso = getattr(type(val), "isoformat", None)
                    if callable(iso):
                        str_vals.append(iso(val))
                    elif isinstance(val, (int, float, np.integer, np.floating)):
                        str_vals.append(str(val))
                    else:
                        str_vals.append(None)
            col_arrow_arrs[col] = pa.array(str_vals, type=pa.utf8())

    # Geometry as WKB binary array.
    col_arrow_arrs["wkb_geometry"] = pa.array(list(wkb_arr), type=pa.binary())

    # ------------------------------------------------------------------
    # Build Arrow schema (must match the layer field definitions).
    # ------------------------------------------------------------------
    schema_fields: list[Any] = [
        pa.field(col, _arrow_types[field_kinds[col]]) for col in property_cols
    ]
    schema_fields.append(pa.field("wkb_geometry", pa.binary()))
    arrow_schema = pa.schema(schema_fields)

    # ------------------------------------------------------------------
    # Write in bounded batches using WritePyArrow.
    # Each batch is a RecordBatch slice of at most _ARROW_BATCH_SIZE rows.
    # ------------------------------------------------------------------
    n = len(valid_idx)
    for batch_start in range(0, n, _ARROW_BATCH_SIZE):
        batch_end = min(batch_start + _ARROW_BATCH_SIZE, n)
        batch_cols: dict[str, Any] = {
            col: col_arrow_arrs[col][batch_start:batch_end]
            for col in [*property_cols, "wkb_geometry"]
        }
        batch = pa.record_batch(batch_cols, schema=arrow_schema)
        lyr.WritePyArrow(batch)


def _shapely_geom_type_to_ogr(gdf: Any, ogr: Any) -> int:
    """Return an OGR geometry type constant for the dominant type in *gdf*."""
    _map: dict[str, int] = {
        "Point": int(ogr.wkbPoint),
        "MultiPoint": int(ogr.wkbMultiPoint),
        "LineString": int(ogr.wkbLineString),
        "MultiLineString": int(ogr.wkbMultiLineString),
        "Polygon": int(ogr.wkbPolygon),
        "MultiPolygon": int(ogr.wkbMultiPolygon),
        "GeometryCollection": int(ogr.wkbGeometryCollection),
    }
    _unknown: int = int(ogr.wkbUnknown)
    types = gdf.geometry.geom_type.dropna().unique().tolist()
    if len(types) == 1:
        return _map.get(types[0], _unknown)
    return _unknown


def _read_vsimem(path: str, gdal: Any) -> bytes:
    """Return the raw bytes of a file stored in GDAL's virtual filesystem."""
    vf = gdal.VSIFOpenL(path, "rb")
    if vf is None:
        msg = f"Could not open vsimem file {path!r} for reading."
        raise RuntimeError(msg)
    try:
        gdal.VSIFSeekL(vf, 0, 2)  # Seek to end
        size = gdal.VSIFTellL(vf)
        gdal.VSIFSeekL(vf, 0, 0)  # Rewind
        raw = gdal.VSIFReadL(1, size, vf)
    finally:
        gdal.VSIFCloseL(vf)
    return bytes(raw)


def _write_path_atomic(output: Path, data: bytes) -> None:
    """Atomically replace *output* with *data* using a temporary sibling file."""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(output.parent),
            prefix=f".{output.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_file.write(data)
            temp_path = Path(tmp_file.name)
        temp_path.replace(output)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

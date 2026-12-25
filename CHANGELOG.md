# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.6.0] - 2026-12-25

### Fixed

- On Intel Macs, using conda-forge GDAL 3.12 or later with shapely from PyPI
  left features out of tiles without any error from `gpm.write()`. It now raises
  `GeometryClippingError` without writing anything, and
  `gpm.check()` fails. The install instructions say to take shapely, pyogrio
  and geopandas from conda-forge too.
  ([#61](https://github.com/palewire/geodataframe-to-pmtiles/issues/61))

### Added

- `GeometryClippingError`, a new public exception raised when GDAL cannot clip
  geometry.

### Changed

- Documented the supported GDAL window (the four newest feature releases, 3.10
  to 3.13 today, plus any version pinned by a downstream project) and how to
  install GDAL. Continuous integration now tests that range on Python 3.11 to
  3.14 across Linux, macOS and Windows.

## [0.5.0] - 2026-10-23

### Added

- Empty GeoDataFrames now retain their layer names, typed fields and zoom
  declarations. Entirely empty maps produce readable zero-tile PMTiles archives
  with world Web Mercator bounds; mixed maps preserve empty-layer metadata.
  Nonempty inputs with no usable geometries continue to raise an error.

### Changed

- Mapping layer names now use the same nonempty, null-free validation as the
  single-GeoDataFrame API.

## Released in 0.2.0 to 0.5.0

These entries were not moved out of "Unreleased" when they shipped.

### Added

- `max_features` and `max_size` keyword arguments on `gpm.write()` expose
  GDAL's per-tile ``MAX_FEATURES`` and ``MAX_SIZE`` creation options as
  independently configurable, statically typed parameters.  Passing ``None``
  disables the corresponding limit entirely, instructing GDAL to retain every
  feature and write full-precision geometry without any tile-size cap.  This
  is the lossless mode required when a single z0 tile must hold more than
  the default 300,000-feature cap (e.g. 359,000-polygon climate-monitor cell
  maps).  Existing callers that omit these arguments retain the previous
  defaults: 300,000 features and 10,000,000 bytes per tile.
- `gpm.check()` and `python -m geodataframe_to_pmtiles check` provide
  post-install GDAL and PMTiles diagnostics with a stable structured report.
- `layer_zooms` parameter on `gpm.write()` accepts a
  `Mapping[str, LayerZoomSpec]` for per-layer minimum and maximum zoom
  overrides.  Omitted keys inherit the archive-wide `min_zoom` / `max_zoom`
  defaults.  Overrides are translated into a deterministic GDAL `CONF`
  creation option.  Unknown layer names, non-integer zoom values,
  out-of-range zooms, and effective min > max all raise the new
  `InvalidLayerZoomError` before any GDAL object is created.
- `InvalidLayerZoomError` is a new public exception raised when a
  `layer_zooms` entry is invalid.
- `LayerZoomSpec` is the typed per-layer override dict exported from the
  package for use in type annotations.
- `pyarrow>=14.0` is now a required dependency.  The library uses GDAL
  3.12.2's `Layer.WritePyArrow` to write features in bounded columnar batches
  (65,536 features per batch by default) instead of a per-feature OGR
  `CreateFeature` loop.  All property types (int, float, bool, string,
  datetime, JSON), null handling, geometry encoding, boundary filtering, and
  atomic output semantics are preserved.  Synthetic benchmarks on macOS arm64
  show 2–14% wall-time improvement at 1,000–10,000 features; the primary
  bottleneck remains GDAL's tile-encoding pipeline.

### Changed

- Package metadata and repository documentation now link to the live
  single-page documentation site.

## [0.1.0] - 2026-08-20

### Added

- `import geodataframe_to_pmtiles as gpm; gpm.write(...)` writes one named
  GeoDataFrame or a mapping of named GeoDataFrames to PMTiles. There is no
  `write_pmtiles` compatibility alias.
- Optional TileJSON attribution, deterministic JSON encoding for structured
  properties, and native MVT booleans (including nullable pandas booleans).
- Automatic reprojection from any explicit, resolvable CRS to EPSG:4326 without
  mutating inputs.

### Changed

- The default overflow policy rejects GDAL-reported feature drops and
  size-driven geometry recoding before a path or stream destination changes;
  `on_overflow="unsafe"` is the explicit lossy opt-out.
- Features wholly outside Web Mercator's ±85.05112877980659° latitude extent
  are warned about and skipped; a layer with no remaining features raises
  `EmptyLayerError`, while boundary-crossing geometries are passed to GDAL for
  clipping.
- The reproducible point benchmark records modest, workload-specific reference
  measurements rather than making a general throughput or capacity claim.

# Contributing

Install the development dependencies from a clone:

```sh
make install
```

Install the local hooks if desired:

```sh
uv run pre-commit install
```

Run the fast, non-mutating checks while developing:

```sh
make check
```

Run the complete local verification suite before opening a pull request:

```sh
make verify
```

`gpm.write()` needs a native GDAL runtime with the PMTiles driver. For
integration testing, install GDAL from conda-forge (or your system packages)
and point `GDAL_PYTHON` at that environment's Python, as described in
[RELEASING.md](RELEASING.md).

The supported GDAL window is the four newest GDAL feature releases plus any version pinned by a downstream project. When a new feature release ships, add it to the matrix and drop the oldest. To do that, edit the
`plan` job in `.github/workflows/continuous-deployment.yaml`, which also holds
the per-pull-request subset and the full grid (run on demand from the Actions
tab, and on release tags). Nothing runs on a schedule.

On Intel macOS (`macos-15-intel`), the GDAL 3.12 and 3.13 jobs install shapely
and pyogrio from conda-forge, not PyPI. The GDAL 3.10 and 3.11 jobs use the
PyPI wheels, which work there. The PyPI wheels carry their own copy of GEOS. On Intel Macs, one
piece of C++ type information is shared between that copy and the GEOS that
conda-forge GDAL uses, whichever loads first winning. With GDAL 3.12 or later
(GEOS 3.15) and shapely 2.2.0 (GEOS 3.14) imported first, every clip fails with
`Noder does not support curved paths` and features go missing from tiles.
`write()` raises `GeometryClippingError` and `check()` fails when this happens. Linux, Windows and Apple
silicon are not affected. See
[issue #61](https://github.com/palewire/geodataframe-to-pmtiles/issues/61).

## Documentation

The documentation source is in `docs/` and is built by the repository's
documentation workflow. Build it locally with:

```sh
make docs-check
```

The concise, single-page site is published at
[`https://palewi.re/docs/geodataframe-to-pmtiles/`](https://palewi.re/docs/geodataframe-to-pmtiles/).
See
[`TEMPLATE_SETUP.md`](TEMPLATE_SETUP.md) and [`RELEASING.md`](RELEASING.md).

## Releasing

Follow [`RELEASING.md`](RELEASING.md). It documents the tag-derived version
scheme, native GDAL validation, external PyPI Trusted Publishing
prerequisite, and the actions that require explicit human approval.

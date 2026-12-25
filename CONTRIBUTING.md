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
 Intel macOS (osx-64) is not in the matrix: in a full-grid run on
2026-12-25, conda-forge GDAL 3.12 and 3.13 on osx-64 returned empty tiles for
geometry that crosses the Web Mercator or antimeridian limits (five tests in
`tests/test_boundary.py`, plus the climate fixture check), and a 300,000-polygon
test hit its 60 second timeout on the slow Intel runner. The same GDAL versions
pass on macOS arm64, Linux and Windows, so this looks like an upstream build
difference. The cause has not been confirmed.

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

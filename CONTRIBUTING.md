# Contributing

Start with the desktop build in [README.md](README.md). Python 3.11+, Pillow, and a C++17 compiler are sufficient for the authoring tools. Node.js 22+ runs the hosting build and validation without installing npm dependencies. Android and iOS changes need an Expo development app and the respective platform toolchain.

## Find the code

| Directory | Purpose |
| --- | --- |
| `mobile/cardly-scanner/core` | Shared C++ matching engine and pack reader |
| `mobile/cardly-scanner/android`, `ios` | Native Expo wrappers |
| `tools` | Catalog import, reference acquisition, pack building, calibration, benchmarks, and publishing |
| `hosting` | Sites Worker that serves packs from R2 |
| `docs` | Catalog format, hosting details, and data provenance notes |
| `benchmarks` | Historical results and labels; original images are external |

## Local validation

Build the core using the README commands, then run:

```powershell
python -m compileall -q tools
python -m tools.index --help
python -m tools.catalog --help
node hosting/scripts/build.mjs
node hosting/scripts/validate-artifact.mjs
```

For matching changes, build a small pack from images you have permission to use, scan known positives and negatives, and report the pack size, ranking, acceptance results, and platform. Keep calibration captures separate from evaluation captures. Historical benchmark labels refer to files outside this repository and cannot run from a fresh clone alone.

Keep pull requests focused. Explain the behavior change, how you checked it, and any effect on pack compatibility or mobile integration. Changes to native wrappers should be exercised in a development build on the affected platform; the desktop checks do not verify mobile compilation.

## Data and deployment

Use `.local/` or `work/` for personal catalogs, reference images, captures, and generated packs. Do not commit those inputs or credentials. Downloading public packs needs no publishing token; see [hosting](docs/hosting.md). Production publishing is a maintainer action and is unnecessary for ordinary development.

Source code and documentation are licensed under the [MIT License](LICENSE). By submitting a contribution, you agree to license it under the same terms. Only contribute material you have the right to provide under those terms. Third-party data and artwork have separate terms described in [the source audit](docs/licenses.md).

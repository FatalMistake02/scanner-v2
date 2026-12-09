# Cardly Scanner v2

Contributor setup and code layout are in [CONTRIBUTING.md](CONTRIBUTING.md). This repository contains the engine and tools, including the hosting Worker; release packs are hosted separately through [Sites and R2](docs/hosting.md). Reference images, authoring data, and private capture fixtures are excluded. Source code and documentation are available under the [MIT License](LICENSE). Third-party data, artwork, and dependencies retain their separate terms.

An offline recognizer for individual trading cards. The same C++17 engine runs on Android, iOS, and the desktop authoring tool. It ranks full-card visual references, including the print layout, color, and markings around the art. An image can return ranked candidates for confirmation, or it can meet the pack's score and runner-up gap requirements for automatic acceptance.

Pokémon and Magic can each use one pack containing English and Japanese. The engine uses the catalog's IDs and pixels, so the authoring format also accepts other games, languages, and print variants. Adding cards means enrolling their reference images. Optional training fits acceptance thresholds against your own labeled phone captures. The mobile scan runs entirely on the device.

## Build the desktop tools

Windows with Python 3.11 or newer:

```powershell
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt ziglang==0.14.1
New-Item -ItemType Directory -Force .build | Out-Null
& $py -m ziglang c++ -O3 -std=c++17 -shared -DCARDLY_EXPORT mobile/cardly-scanner/core/cardly.cpp -o .build/cardly_scanner.dll
$core = '.build/cardly_scanner.dll'
```

With a C++17 compiler and CMake, configure from `mobile/cardly-scanner/core` and build in Release mode. Pass the resulting `.dll`, `.dylib`, or `.so` as `--library` in the commands below.

On a Windows machine that restricts unmanaged DLLs, use a library signed under your existing application control policy or run the authoring tools on macOS or Linux.

## Add cards or rebuild a pack

1. Assemble clean, full-card references. Give visually distinct print variants their own stable IDs. Add multiple photos under the same ID for differing lighting or faces. Use the [catalog format and import commands](docs/catalog.md) to reuse Cardly IDs and add new languages or games. For multiple images in one JSONL row, run `tools/catalog.py validate` to normalize it before building.
2. Build one pack per game. Include the languages that should compete in the same scan. Keep the authoring JSONL and image directory for your next update.

```powershell
& $py -m tools.index build --library $core --catalog work/catalog.jsonl --game pokemon --language en --language ja --out .local/pokemon/cards-2026-11-15.1.cardly
& $py -m tools.index build --library $core --catalog work/catalog.jsonl --game mtg --language en --language ja --out .local/mtg/cards-2026-11-15.1.cardly
& $py -m tools.index scan --library $core --pack .local/pokemon/cards-2026-11-15.1.cardly --image phone-photo.jpg
```

Append new catalog rows and rerun `build` when new sets arrive. Unchanged images reuse the local descriptor cache. Outputs are replaced after a successful build. A pack contains IDs, numeric descriptors, and acceptance settings. Keep names, images, and collection data in the app's own catalog.

For identical-looking regular and foil versions, photos may be insufficient to establish the finish. Set the same `equivalence` on the separate IDs to disable automatic acceptance for that group. The consuming app can also let the user choose a finish in its ordinary variant picker.

For a visually distinguishable variant in Cardly-Mobile, use `<catalog-card-id>#variant=<URL-encoded-variant-id>` as the reference ID. Use the variant ID from the app's catalog, and label benchmark photos with that complete reference ID. The app resolves the card and applies the recognized variant if the catalog lists it.

## Train and measure on phone captures

Create JSONL labels with `image` relative to the labels file and `id` set to the expected pack ID. Use `id: null` for blanks, unsupported cards, and other negatives. Use `expected: "review"` when the expected action is confirmation, such as two visually indistinguishable versions. Supply `group` for repeated photos of the same physical card. Optional `quad` is four points `[x,y]` in EXIF-oriented source pixels in TL, TR, BR, BL order. Leave it absent to measure automatic detection.

```powershell
& $py -m tools.index calibrate --library $core --pack .local/pokemon/cards-2026-11-15.1.cardly --labels work/calibration-photos.jsonl --out .local/pokemon/cards-2026-11-15.2.cardly
& $py -m tools.benchmark --library $core --pack .local/pokemon/cards-2026-11-15.2.cardly --labels work/held-out-photos.jsonl
```

Calibration fits a minimum visual score and minimum gap to the next distinct ID. Use separate physical cards or capture sessions for calibration and the final benchmark. Include similar prints, foils, glare, sleeves, partial views, and cards outside the pack in both sets. The benchmark reports ranking, automatic acceptance, false accepts, and latency after image decode. The score measures visual similarity.

See the [validation snapshot](benchmarks/README.md) for the flatbed smoke test, simulated captures, and Android emulator timing.

## Use the pack in Expo, Android, or iOS

The [native module](mobile/cardly-scanner/README.md) accepts a local pack and a photo URI in an Expo development build. It decodes images and matches them on a native background queue. Native apps can pass upright frame pixels directly using `core/cardly.h` on both platforms. For the quickest loop, keep the pack open, submit one frame at a time, and pass detected corners when the camera pipeline has them. The core's automatic detector expects one centered portrait card and a clear view of its edges.

For the Cardly-Mobile integration, generate a checksum manifest in the same directory as each final pack. Use a fresh versioned binary filename when replacing a pack.

```powershell
& $py -m tools.index manifest --library $core --pack .local/pokemon/cards-2026-11-15.2.cardly --out .local/pokemon/manifest.json --game pokemon --language en --language ja --version 2026-11-15.2
& $py -m tools.index manifest --library $core --pack .local/mtg/cards-2026-11-15.1.cardly --out .local/mtg/manifest.json --game mtg --language en --language ja --version 2026-11-15.1
```

Cardly Mobile uses `https://storage.cardlyapp.net/recognition-v2` by default. The Sites host uses R2 to stream packs to the app. Set a `SCANNER_PUBLISH_TOKEN` secret in Sites and provide the same value in your local environment before running the publisher. It verifies the pack, uploads it in parts, then publishes its manifest.

```powershell
& $py tools/publish_pack.py .local/pokemon/manifest.json
& $py tools/publish_pack.py .local/mtg/manifest.json
```

For local testing, set `EXPO_PUBLIC_RECOGNITION_V2_BASE_URL` to a base URL that serves `<base-url>/pokemon/` and `<base-url>/mtg/`. IDs must resolve in the Cardly catalog. Existing Pokémon IDs retain their English ID or `japan:` prefix. Magic IDs use `mtg:en:<uuid>` or `mtg:ja:<uuid>`. Keep a release pack separate from local test assets.

Review the [source and license audit](docs/licenses.md) before distributing image-derived packs. The first-party engine includes no third-party source, model weights, or card artwork. Third-party catalog, reference image, and dependency terms still apply to the materials you choose to ship.

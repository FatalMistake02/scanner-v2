# Cardly Scanner for Expo and native apps

Copy this directory into the Expo app as `modules/cardly-scanner`. Keep `core` inside the module. Expo autolinks the native package from `modules` and requires a new Android or iOS development build. The existing camera screen can keep its permission and preview code.

```ts
import { open, scan, close } from './modules/cardly-scanner';

await open(packFileUri);
const candidates = await scan(photo.uri);
const first = candidates[0];

if (first?.accepted) {
  // Look up first.id in the app's catalog.
} else {
  // Present the candidates for confirmation or allow a rescan.
}

// Call when leaving the scanner if its pack is no longer needed.
await close();
```

`open` takes a local absolute path or `file://` URI and memory-maps the index. Keep the active file intact for the duration of the session. Use a new local filename for a new version and finish verifying its download before calling `open`. A failed replacement keeps the current pack usable. Keep the pack open across scans to avoid remapping it for each photo.

The `sha256(path)` export hashes a local pack in chunks on the native worker. Compare it with the checksum published alongside the pack before activation.

`scan` accepts an absolute photo path or `file://` URI. Android also supports `content://` photo URIs. The native worker decodes a bounded-size, EXIF-oriented image and returns up to five ranked candidates. Each result contains `id`, `score`, and `accepted`. Treat a missing or unaccepted top result as uncertain. A score is a similarity measure and should not be presented as a probability.

You can supply an exact card crop as `scan(uri, { x, y, width, height })`. Express those values from 0 to 1 relative to the oriented **photo**, with the origin at its top left. If a preview guide is letterboxed or center-cropped, transform its screen coordinates to the photo first. Omit the crop to let the core locate the centered card.

## Native camera frames

Include `core/cardly.h` and compile `core/cardly.cpp` with C++17. Use the same binary pack and matching API on both platforms. Open the index before starting camera analysis and close it after the last scan completes.

```cpp
char error[512]{};
CardlyIndex* index = cardly_index_open(pack_path, error, sizeof(error));
if (index == nullptr) {
    // Surface error to the caller.
    return;
}

CardlyMatch matches[5]{};
int count = cardly_scan(index, pixels, width, height, row_bytes, channels,
                        nullptr, 5, matches);
// Copy result IDs for any use beyond this index's lifetime.
cardly_index_close(index);
```

Pass upright grayscale, RGB, or RGBA pixels and their true row stride. If a native detector already knows the card's corners, pass eight floats in TL, TR, BR, BL order in source pixel coordinates. Keep the input buffer locked or retained until `cardly_scan` returns, then deliver only the result to the UI. CameraX ImageAnalysis and AVFoundation video data output can feed this API from a worker that drops queued frames while busy. To preserve color evidence, convert camera YUV or BGRA buffers to RGB/RGBA before calling the core.

The Expo wrapper above accepts still-photo URIs. Continuous camera analysis requires a native camera callback or a frame plugin in the consuming app.

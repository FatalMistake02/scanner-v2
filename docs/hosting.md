# Packs and hosting

The recognition engine runs on the device. Its `.cardly` pack contains reference IDs, numerical visual descriptors, and acceptance thresholds. This implementation does not download a neural-network model. The app maintains display names, artwork, and collection information in its own catalog.

The production download host is the **Cardly Storage** Site at `https://storage.cardlyapp.net`, backed by an R2 bucket exposed to its Worker as `BUCKET`. The Worker source is in `hosting/worker/index.js`; its Sites project configuration is in `hosting/.openai/hosting.json`.

| Resource | Location |
| --- | --- |
| Pokemon release manifest | `https://storage.cardlyapp.net/recognition-v2/pokemon/manifest.json` |
| Magic release manifest | `https://storage.cardlyapp.net/recognition-v2/mtg/manifest.json` |
| Pack binary | Resolve `index.url` relative to its manifest URL |
| Source images, authoring catalogs, descriptor caches, capture fixtures | Maintainer's local storage; excluded from Git |
| App's card metadata and artwork | Separate catalog; not bundled into a recognition pack |

Both manifest paths are supported by the Worker. A supported path does not establish that a release has been uploaded. Check the HTTP response when downloading. Verify the binary's byte count and SHA-256 against `index.bytes` and `index.sha256` before opening it, and keep the versioned filename intact while it is in use.

For local development, build your own small pack using the README and catalog instructions. You do not need production write access. The mobile app can use `EXPO_PUBLIC_RECOGNITION_V2_BASE_URL` to select another pack host; that setting is a public download URL, never a credential.

## Maintainer publishing

Configure `SCANNER_PUBLISH_TOKEN` as a secret in Sites and supply it to the local publisher through the environment. Never put its value in source, a manifest, a public Expo variable, or an issue. `tools/publish_pack.py` accepts `--base` for an alternative HTTPS origin. It verifies the local checksum, uploads the binary in parts, and publishes the manifest last. Use a new binary filename for every release.

The existing Sites project ID is deployment metadata, not a credential. Contributors deploying their own host should use their own Site, R2 binding, and secret. Do not point test uploads at production.

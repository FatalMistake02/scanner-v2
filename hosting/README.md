# Cardly scanner pack storage

This Worker is included in the scanner repository so contributors can inspect the download and publishing protocol and deploy their own host. Its source is MIT licensed. Production bucket contents and publishing credentials are managed separately and are not part of the repository. See [hosting details](../docs/hosting.md) before deploying.

This Sites Worker serves downloadable scanner manifests and versioned binaries from the `BUCKET` R2 binding. The app reads `/recognition-v2/pokemon/manifest.json` or `/recognition-v2/mtg/manifest.json`. Each manifest points to an immutable binary in the same directory. A manifest appears after its complete binary has been uploaded.

Run `npm run build` and `npm run validate` to prepare and check the deployment output. Configure `SCANNER_PUBLISH_TOKEN` as a secret in Sites to enable authenticated uploads. Use `tools/publish_pack.py` in the scanner-v2 workspace to publish a verified local release pack. The script uploads the binary in 8 MiB parts and sends the manifest last. Give each release a new binary filename.

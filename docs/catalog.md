# Reference catalogs

The Cardly tools use local card images and a UTF-8 JSON Lines catalog. Each line is one JSON object. A relative image path starts at the folder containing that catalog. An absolute image path also works. Keep the source images and authoring catalog outside the mobile pack.

The first Pokémon release uses `.local/pokemon-first/images` as its reusable image cache. Keep the `en` and `ja` folders when rebuilding or adding sets. Run the downloader against that same `--images` directory to reuse the verified files and download missing ones. If a source replaces a reference, update that individual cached file. The pack builder can reuse unchanged image descriptors from `.local/descriptors.sqlite3`.

```jsonl
{"id":"pokemon:en:example-001","game":"pokemon","language":"en","image":"references/en/example-001.png","name":"Example","set":"example","number":"001"}
{"id":"pokemon:ja:sample-008","game":"pokemon","language":"ja","images":["references/ja/front.png","references/ja/warm-light.jpg"],"number":"008"}
{"id":"mtg:en:sample-042","game":"mtg","language":"en","image":"references/mtg/sample-042.png","set":"sample","number":"042"}
```

| Field | Meaning |
| --- | --- |
| `id` | Globally unique, stable ID for a printing or a separately recognizable variant. Reuse it for multiple photos or faces of that same identity. |
| `game` | Lowercase game slug such as `pokemon` or `mtg`. Add new games by supplying a new slug. |
| `language` | Language code such as `en`, `ja`, or `zh-hant`. |
| `image` | Local image file. Use a sharp photo cropped to the full card or a clean reference image. |
| `images` | Optional array of local images. The validator expands it into repeated rows with the same ID, one image per row. |
| `quad` | Optional four points `[[x,y],[x,y],[x,y],[x,y]]` in top-left, top-right, bottom-right, bottom-left order. Coordinates are in pixels of the upright reference image. Use separate rows when the points vary by image. |
| `name`, `set`, `number` | Optional display and lookup fields. Keep the collector number as a string to preserve leading zeroes and letters. |
| `variant` | Optional label for a distinct version, such as `first-edition` or `reverse-holo`. Give separate variants their own IDs. |
| `equivalence` | Optional shared label when multiple IDs are visually indistinguishable in the supported camera view. Use one label per group. |
| `source`, `rights` | Optional provenance, such as a source name and record ID, an agreement reference, or a note about permissions for an image collection. |

Multiple reference images can capture different lighting or camera angles. To recognize a finish as a separate variant, supply photos that capture its visible differences. Start with the common front, then add separate records for stamped, foil, alternate-art or other variants with visually distinct references. A single reference shared by multiple finishes cannot establish which finish was scanned.

## Validate and merge

```powershell
python tools/catalog.py validate pokemon.jsonl mtg.jsonl extra-variants.jsonl --output work/catalog.jsonl
```

The validator checks that every reference resolves to a local file. It expands the image arrays, deduplicates matching IDs, paths and corners, checks for conflicting identity fields, and prints reference counts. With no `--output`, it checks the inputs and reports counts. With an output, it writes normalized JSONL with absolute image paths. Add a new game or language by preparing another JSONL and including it here.

## Import the current Cardly Pokémon catalog

The importer reads the Cardly manifest and both Pokémon card metadata files from the repository's `main` branch by default. It checks their byte counts, SHA-256 hashes, and card counts, then writes a combined metadata JSONL with Cardly's English and `japan:` IDs. The provenance report records the catalog version and counts by language, including missing image URLs and image hosts. Card references still come from your local image collection. [Cardly card database](https://github.com/Cardlyapp/cards-database)

```powershell
python tools/cardly_catalog.py --output .local/cardly-catalog/pokemon.source.jsonl --provenance-output .local/cardly-catalog/pokemon.provenance.json
python tools/catalog.py legacy .local/cardly-catalog/pokemon.source.jsonl --images "D:/catalogs/pokemon" --output work/pokemon.jsonl
```

Add `--revision <full-git-commit-sha>` to reproduce a specific repository revision. Use `--snapshot <repository-root>` instead to read a local copy with its published manifest and card metadata files. The importer preserves known variant metadata for reference. Enroll individual variants with a distinct local image and the variant ID from the Cardly catalog.

Compare the normalized references used to build a pack with the current metadata. The report lists missing and extra printing IDs per language and records the source and enrollment checksums. A printing counts as represented when either its base ID or an enrolled `#variant=` ID matches. The report counts variant-only printings separately. The command reads metadata without accessing images.

```powershell
python tools/pokemon_coverage.py .local/cardly-catalog/pokemon.source.jsonl work/pokemon.jsonl --source-provenance .local/cardly-catalog/pokemon.provenance.json --output work/pokemon-coverage.json
```

## Import the previous Cardly catalog

Use the old region-aware catalog when it is available.

```powershell
python tools/catalog.py legacy "C:/Cardly/Cardly-Scanner/.recognition/pokemon/cards.source.json" --images "D:/catalogs/pokemon" --output work/pokemon.jsonl
```

The importer checks `<images>/<language>/<source_id>.<extension>`, then `<images>/<source_id>.<extension>`. It also recognizes the old trainer's `<sha256-of-image-URL>.jpg` filenames and explicit local `image` paths in the old metadata. Point `--images` at the old trainer's cache if you have it. The adapter preserves existing Cardly IDs such as `sm115-49` and `japan:SV6a-050`. Check that your filenames identify both the printing and its language. A set and collector number can be shared across languages.

This catalog snapshot contains 21,068 international and 12,781 Japanese metadata entries. The older combined catalog contains 44,891 entries and lacks the region field. Its ambiguous records are reported as unknown language. Use `--assume-language` only for unlabeled rows whose language you have verified. Old embedding arrays and SQLite caches contain vectors. The import requires local images to generate a new pack.

If a source permits your use of its images, cache its legacy references before importing. Select the image host and choose an output folder for the cache. For example, this starts with up to 100 references from the TCGdex asset host.

```powershell
python tools/fetch_refs.py "C:/Cardly/Cardly-Scanner/.recognition/pokemon/cards.source.json" --images .local/references --host assets.tcgdex.net --limit 100
python tools/catalog.py legacy "C:/Cardly/Cardly-Scanner/.recognition/pokemon/cards.source.json" --images .local/references --output work/pokemon.jsonl
```

The fetcher verifies images and skips valid files on later runs. It defaults to two requests per second per host with one download in flight. `--prefer-small` tries the smaller full-card reference first. `--jobs` overlaps downloads while `--rate` caps starts per host. It stops sending requests to a host if it receives a rate-limit response. See `fetch-failures.jsonl` in the cache for failures and records served only by other hosts. Repeat the commands with a larger limit or omit `--limit` to fill the cache as needed. TCG Collector's terms restrict copying from its service. For those rows, use separately obtained local images if you have the relevant rights. [TCGdex API usage](https://tcgdex.dev/faq) · [TCG Collector terms](https://www.tcgcollector.com/legal/terms-of-service)

## Import Magic printings from Scryfall

Point the adapter at a local copy of Scryfall's **All Cards** bulk export for multilingual printings and at your local image collection. The adapter reads a JSON array or JSONL, with optional gzip compression.

```powershell
python tools/catalog.py scryfall all-cards.json --images "D:/catalogs/mtg" --output work/mtg.jsonl
```

Name each image by its Scryfall printing UUID, for example `<uuid>.png`. A folder per language, such as `ja/<uuid>.png`, also works. For a double-faced card, use `<uuid>-front.png` and `<uuid>-back.png`. Both faces resolve to the same printing ID, such as `mtg:ja:<uuid>`. The adapter includes paper printings in English and Japanese by default. Repeat `--language` to choose a different set of languages. The metadata supports printings and identifiers. Use extra JSONL records and distinct local references for finish variants you need to identify individually. [Scryfall bulk data](https://scryfall.com/docs/api/bulk-data) · [Scryfall card fields](https://github.com/scryfall/api-types/blob/main/src/objects/Card/CardFields.ts)

For a permitted image cache from that snapshot, the fetcher reads its full-card image URLs and saves each reference under the expected language and printing ID. It uses the snapshot in place of separate API lookups and skips images Scryfall marks as missing or placeholders. A double-faced card counts as two references for `--limit`. [Scryfall API usage guidance](https://scryfall.com/docs/faqs/i-m-having-trouble-accessing-the-scryfall-api-or-i-m-blocked-17)

```powershell
python tools/fetch_refs.py all-cards.json --format scryfall --images .local/mtg-references --host cards.scryfall.io --limit 100
python tools/catalog.py scryfall all-cards.json --images .local/mtg-references --output work/mtg.jsonl
```

## Import new Pokémon sets from TCGdex

Save the card list for the language you want and name your local images `<tcgdex-id>.<extension>`. The adapter takes one language per input. It also accepts a JSONL file of full card records and retains the standard English and Japanese Cardly ID formats.

```powershell
python tools/catalog.py tcgdex cards-ja.json --language ja --images "D:/catalogs/pokemon" --output work/pokemon-ja.jsonl
```

The card list contains one record per card. TCGdex's full records also list finish availability. Supply separate local photographs and JSONL rows for finishes you can distinguish in scans. [TCGdex card list](https://tcgdex.dev/rest/cards) · [TCGdex variant fields](https://tcgdex.dev/reference/card#variants)

The importers report missing local references and use whatever images are available. Optional `--rights` records an image collection's provenance in the catalog. See the [source and license audit](licenses.md) for the terms behind the metadata and images.

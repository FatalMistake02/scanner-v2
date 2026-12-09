"""Read the published Cardly Pokémon catalog and normalize its reference metadata."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Iterable
import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


RAW_REPOSITORY = "https://raw.githubusercontent.com/Cardlyapp/cards-database"
MANIFEST_PATH = "pokemon/manifest.json"
REGIONS = (
    ("en", "international", "pokemon/data-english/cards.json"),
    ("ja", "japan", "pokemon/data-japanese/cards.json"),
)


def read_remote(base: str, path: str, size: int) -> bytes:
    request = Request(f"{base}/{path}", headers={
        "Accept": "application/json",
        "User-Agent": "CardlyScannerCatalog/2.0",
    })
    with urlopen(request, timeout=60) as response:
        return response.read(size + 1)


def read_local(root: Path, path: str, size: int) -> bytes:
    with (root / path).open("rb") as stream:
        return stream.read(size + 1)


def image_url(value: object) -> str | None:
    if isinstance(value, str):
        try:
            url = urlsplit(value)
        except ValueError:
            return None
        if url.scheme == "https" and url.hostname and url.username is None:
            return value
    return None


def normalize_card(card: object, language: str, region: str) -> dict:
    if not isinstance(card, dict) or not isinstance(card.get("id"), str) or not card["id"]:
        raise ValueError(f"Missing card ID in the {region} catalog")
    source_id = card["id"]
    if language == "ja":
        source_id = source_id.removeprefix("japan:")
    if not source_id or (language == "en" and source_id.startswith("japan:")):
        raise ValueError(f"Invalid card ID {card['id']!r} in the {region} catalog")
    images = card.get("images")
    if not isinstance(images, dict):
        images = {}
    small = image_url(card.get("image_small_url")) or image_url(images.get("small"))
    large = image_url(card.get("image_large_url")) or image_url(images.get("large"))
    result = {
        "id": f"japan:{source_id}" if language == "ja" else source_id,
        "source_id": source_id,
        "catalog_region": region,
        "language": language,
        "name": card.get("name"),
        "set_id": card.get("set_id"),
        "set_name": card.get("set_name"),
        "number": str(card["number"]) if card.get("number") is not None else None,
        "image_large_url": large,
        "image_small_url": small,
    }
    for field in ("variants", "variants_detailed"):
        if card.get(field):
            result[field] = card[field]
    return result


def load_catalog(read: Callable[[str, int], bytes], origin: str) -> tuple[list[dict], dict]:
    manifest_limit = 1024 * 1024
    raw_manifest = read(MANIFEST_PATH, manifest_limit)
    if len(raw_manifest) > manifest_limit:
        raise ValueError("Catalog manifest exceeds 1 MiB")
    manifest = json.loads(raw_manifest)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("regions"), dict):
        raise ValueError("Catalog manifest is missing its region descriptors")
    version = manifest.get("version")
    if not isinstance(version, str) or not version:
        raise ValueError("Catalog manifest is missing its version")

    cards: list[dict] = []
    seen = set()
    reports = {}
    for language, region, path in REGIONS:
        entry = manifest["regions"].get(region)
        descriptor = entry.get("cards") if isinstance(entry, dict) else None
        if not isinstance(descriptor, dict) or descriptor.get("path") != path:
            raise ValueError(f"Catalog manifest is missing the expected entry for {path}")
        size = descriptor.get("bytes")
        digest = descriptor.get("sha256")
        count = entry.get("cardCount")
        if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError(f"Catalog manifest has an invalid size or SHA-256 for {path}")
        if type(count) is not int or count <= 0:
            raise ValueError(f"Catalog manifest has an invalid card count for {path}")
        payload = read(path, size)
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError(f"Catalog integrity check failed for {path}")
        records = json.loads(payload)
        if not isinstance(records, list) or len(records) != count:
            raise ValueError(f"Catalog card count does not match the manifest for {path}")

        missing = 0
        hosts: Counter[str] = Counter()
        for record in records:
            card = normalize_card(record, language, region)
            card_id = card["id"]
            if card_id in seen:
                raise ValueError(f"Duplicate Cardly ID {card_id!r} in {path}")
            seen.add(card_id)
            image_hosts = {urlsplit(card[key]).hostname for key in ("image_large_url", "image_small_url") if card[key]}
            if not image_hosts:
                missing += 1
            else:
                hosts.update(image_hosts)
            cards.append(card)
        reports[language] = {
            "cardCount": count,
            "cardsWithImageUrls": count - missing,
            "cardsWithoutImageUrls": missing,
            "imageHosts": dict(sorted(hosts.items())),
            "file": descriptor,
        }

    return sorted(cards, key=lambda card: card["id"]), {
        "source": origin,
        "manifestPath": MANIFEST_PATH,
        "manifestSha256": hashlib.sha256(raw_manifest).hexdigest(),
        "manifestSchemaVersion": manifest.get("schemaVersion"),
        "manifestVersion": version,
        "publishedAt": manifest.get("publishedAt"),
        "tcgdexRelease": manifest.get("tcgdexRelease"),
        "cardCount": len(cards),
        "languages": reports,
    }


def write_lines(path: Path, lines: Iterable[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as stream:
        scratch = Path(stream.name)
        try:
            for line in lines:
                stream.write(line + "\n")
            stream.close()
            scratch.replace(path)
        finally:
            stream.close()
            scratch.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--revision", help="40-character Git commit SHA from Cardlyapp/cards-database")
    source.add_argument("--snapshot", type=Path, help="local repository root containing pokemon/manifest.json")
    parser.add_argument("--output", type=Path, required=True, help="legacy-compatible metadata JSONL output")
    parser.add_argument("--provenance-output", type=Path, help="optional JSON file with verified source and coverage counts")
    args = parser.parse_args()
    if args.revision and not re.fullmatch(r"[0-9a-fA-F]{40}", args.revision):
        parser.error("--revision must be a full Git commit SHA")
    if args.provenance_output and args.output.resolve() == args.provenance_output.resolve():
        parser.error("--output and --provenance-output must differ")

    try:
        if args.snapshot:
            root = args.snapshot.resolve()
            inputs = {(root / path).resolve() for path in (MANIFEST_PATH, *(entry[2] for entry in REGIONS))}
            if any(output and output.resolve() in inputs for output in (args.output, args.provenance_output)):
                parser.error("Output paths must not overwrite metadata in the source snapshot")
            cards, report = load_catalog(lambda path, size: read_local(root, path, size), str(root))
        else:
            revision = args.revision.lower() if args.revision else "main"
            base = f"{RAW_REPOSITORY}/{revision}"
            cards, report = load_catalog(lambda path, size: read_remote(base, path, size), base)
        write_lines(args.output, (json.dumps(card, ensure_ascii=False, separators=(",", ":")) for card in cards))
        if args.provenance_output:
            write_lines(args.provenance_output, [json.dumps(report, ensure_ascii=False, indent=2)])
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")

    for language, counts in report["languages"].items():
        print(f"{language}: {counts['cardCount']:,} cards, {counts['cardsWithoutImageUrls']:,} without image URLs")
    print(f"Wrote {len(cards):,} metadata rows from catalog {report['manifestVersion']} to {args.output}")


if __name__ == "__main__":
    main()

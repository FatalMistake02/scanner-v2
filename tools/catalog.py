"""Prepare local reference catalogs without downloading or copying card images."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable, Iterator
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from typing import TextIO
from urllib.parse import urlsplit


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}
GAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
LANGUAGE_PATTERN = re.compile(r"[a-z]{2,8}(?:-[a-z0-9]{1,8})*\Z")
DEFAULT_LANGUAGES = ("en", "ja")


def open_text(path: Path) -> TextIO:
    if path.suffix.lower() == ".gz":
        return gzip.open(path, "rt", encoding="utf-8-sig")
    return path.open(encoding="utf-8-sig")


def jsonl_rows(path: Path) -> Iterator[dict]:
    with open_text(path) as stream:
        for line_number, line in enumerate(stream, 1):
            if line.strip():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{path}:{line_number}: {error.msg}") from error
                if not isinstance(row, dict):
                    raise ValueError(f"{path}:{line_number}: expected a JSON object")
                yield row


def json_array_rows(path: Path) -> Iterator[dict]:
    # Scryfall's all-language bulk file is too large to load as one Python object.
    decoder = json.JSONDecoder()
    chunk_size = 64 * 1024
    with open_text(path) as stream:
        buffer = ""
        position = 0

        def next_character() -> str:
            nonlocal buffer, position
            while True:
                while position < len(buffer):
                    if not buffer[position].isspace():
                        return buffer[position]
                    position += 1
                buffer = stream.read(chunk_size)
                position = 0
                if not buffer:
                    return ""

        if next_character() != "[":
            raise ValueError(f"{path}: expected a JSON array")
        position += 1
        if next_character() != "]":
            while True:
                if next_character() != "{":
                    raise ValueError(f"{path}: expected an object in the JSON array")
                while True:
                    try:
                        row, position = decoder.raw_decode(buffer, position)
                        break
                    except json.JSONDecodeError as error:
                        extra = stream.read(chunk_size)
                        if not extra or len(buffer) - position > 4 * 1024 * 1024:
                            raise ValueError(f"{path}: invalid bulk JSON object: {error.msg}") from error
                        buffer = buffer[position:] + extra
                        position = 0
                yield row
                separator = next_character()
                if separator == "]":
                    break
                if separator != ",":
                    raise ValueError(f"{path}: expected a comma or closing bracket")
                position += 1
        position += 1
        if next_character():
            raise ValueError(f"{path}: unexpected content after the JSON array")


def source_rows(path: Path) -> Iterator[dict]:
    if path.name.lower().removesuffix(".gz").endswith(".jsonl"):
        return jsonl_rows(path)
    return json_array_rows(path)


def required_text(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{row.get('id', '<unidentified row>')}: expected a non-empty string for {key}")
    return value.strip()


def normalized_rows(path: Path) -> Iterator[dict]:
    for row in jsonl_rows(path):
        for key in ("id", "game", "language"):
            row[key] = required_text(row, key)
        row["game"] = row["game"].lower()
        row["language"] = row["language"].lower()
        if not GAME_PATTERN.fullmatch(row["game"]):
            raise ValueError(f"{row['id']}: game must be a slug such as pokemon or mtg")
        if not LANGUAGE_PATTERN.fullmatch(row["language"]):
            raise ValueError(f"{row['id']}: invalid language code {row['language']!r}")
        for key in ("variant", "equivalence"):
            if key in row and row[key] is not None:
                row[key] = required_text(row, key)
        quad = row.get("quad")
        if quad is not None and (
            not isinstance(quad, list) or len(quad) != 4 or any(
                not isinstance(point, list) or len(point) != 2 or any(
                    type(coordinate) not in (int, float) or not math.isfinite(coordinate)
                    for coordinate in point
                )
                for point in quad
            )
        ):
            raise ValueError(f"{row['id']}: quad must contain four finite [x, y] points")
        images = row.pop("images", [])
        if not isinstance(images, list):
            raise ValueError(f"{row['id']}: images must be an array of local file paths")
        if "image" in row:
            images.insert(0, row.pop("image"))
        if not images:
            raise ValueError(f"{row['id']}: provide an image or a nonempty images array")
        for image in images:
            if not isinstance(image, str) or not image.strip() or "://" in image:
                raise ValueError(f"{row['id']}: image must be a local file path")
            resolved = (path.parent / image).resolve()
            if not resolved.is_file():
                raise ValueError(f"{row['id']}: image file does not exist: {resolved}")
            yield {**row, "image": str(resolved)}


class LocalImages:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.files: dict[tuple[str, str], list[Path]] = {}
        if not self.root.is_dir():
            raise ValueError(f"Image folder does not exist: {self.root}")
        for path in sorted(self.root.rglob("*")):
            if path.suffix.lower() not in IMAGE_EXTENSIONS or not path.is_file():
                continue
            relative = path.relative_to(self.root)
            key = (relative.parent.as_posix().casefold(), relative.stem.casefold())
            self.files.setdefault(key, []).append(path)

    def find(self, stem: str, language: str = "") -> list[Path]:
        if language:
            found = self.files.get((language.casefold(), stem.casefold()))
            if found:
                return found
        return self.files.get((".", stem.casefold()), [])


def legacy_image_urls(row: dict) -> list[str]:
    values = (row.get("image_large_url"), row.get("image_small_url"))
    return list(dict.fromkeys(
        value.replace("/content/content/", "/content/")
        for value in values if isinstance(value, str) and value
    ))


def legacy_language(row: dict, urls: list[str]) -> str | None:
    language = row.get("language")
    if isinstance(language, str) and LANGUAGE_PATTERN.fullmatch(language.lower()):
        return language.lower()
    region = row.get("catalog_region")
    if region == "international":
        return "en"
    if region == "japan":
        return "ja"
    if str(row.get("id", "")).startswith("japan:"):
        return "ja"
    for url in urls:
        location = urlsplit(url)
        asset_language = location.path.split("/", 2)[1] if location.path.startswith("/") else ""
        if location.hostname == "assets.tcgdex.net" and LANGUAGE_PATTERN.fullmatch(asset_language):
            return asset_language
    return None


def legacy_local_paths(images: LocalImages, source_id: str, language: str, urls: list[str]) -> Iterator[list[Path]]:
    yield images.find(source_id, language)
    for url in urls:
        yield images.find(hashlib.sha256(url.encode("utf-8")).hexdigest())


def legacy_rows(args: argparse.Namespace, stats: Counter) -> Iterator[dict]:
    images = LocalImages(args.images)
    selected = set(args.language or DEFAULT_LANGUAGES)
    for row in source_rows(args.input):
        original_id = required_text(row, "id")
        source_id = str(row.get("source_id") or original_id.removeprefix("japan:"))
        urls = legacy_image_urls(row)
        language = legacy_language(row, urls) or args.assume_language
        if language is None:
            stats["unknown language"] += 1
            continue
        if language not in selected:
            continue
        paths = next((found for found in legacy_local_paths(images, source_id, language, urls) if found), [])
        explicit = row.get("image")
        if isinstance(explicit, str) and "://" not in explicit:
            explicit_path = (args.input.parent / explicit).resolve()
            if explicit_path.is_file():
                paths = [explicit_path]
        if not paths:
            stats[f"{language} without a local image"] += 1
            continue
        card = {
            "id": original_id,
            "game": "pokemon",
            "language": language,
            "name": row.get("name"),
            "set": row.get("set_id"),
            "number": row.get("number"),
            "source": {"catalog": "cardly-legacy", "id": original_id},
        }
        if urls:
            card["source"]["image_urls"] = urls
        for key in ("variant", "equivalence"):
            if row.get(key):
                card[key] = row[key]
        if args.rights:
            card["rights"] = args.rights
        for image in dict.fromkeys(paths):
            yield {**card, "image": str(image)}


def scryfall_rows(args: argparse.Namespace, stats: Counter) -> Iterator[dict]:
    images = LocalImages(args.images)
    selected = set(args.language or DEFAULT_LANGUAGES)
    for row in source_rows(args.input):
        language = required_text(row, "lang").lower()
        if language not in selected or "paper" not in (row.get("games") or []):
            continue
        scryfall_id = required_text(row, "id")
        front = [*images.find(scryfall_id, language), *images.find(f"{scryfall_id}-front", language)]
        back = images.find(f"{scryfall_id}-back", language) if row.get("card_faces") else []
        if not (front or back):
            stats[f"{language} without a local image"] += 1
            continue
        card = {
            "id": f"mtg:{language}:{scryfall_id}",
            "game": "mtg",
            "language": language,
            "name": row.get("printed_name") or row.get("name"),
            "set": row.get("set"),
            "number": row.get("collector_number"),
            "source": {"catalog": "scryfall", "id": scryfall_id},
        }
        if row.get("scryfall_uri"):
            card["source"]["url"] = row["scryfall_uri"]
        if args.rights:
            card["rights"] = args.rights
        for face, paths in (("front", front), ("back", back)):
            for image in paths:
                yield {**card, "image": str(image), "face": face}


def tcgdex_rows(args: argparse.Namespace, stats: Counter) -> Iterator[dict]:
    images = LocalImages(args.images)
    if len(args.language or []) != 1:
        raise ValueError("Supply one --language matching the saved TCGdex card list")
    language = args.language[0]
    for row in source_rows(args.input):
        source_id = required_text(row, "id")
        paths = images.find(source_id, language)
        if not paths:
            stats[f"{language} without a local image"] += 1
            continue
        number = str(row["localId"]) if row.get("localId") is not None else None
        card_set = row.get("set") or {}
        set_id = card_set.get("id") if isinstance(card_set, dict) else None
        if not set_id and number and source_id.endswith(f"-{number}"):
            set_id = source_id.removesuffix(f"-{number}")
        if language == "en":
            identity = source_id
        elif language == "ja":
            identity = f"japan:{source_id}"
        else:
            identity = f"pokemon:{language}:{source_id}"
        card = {
            "id": identity,
            "game": "pokemon",
            "language": language,
            "name": row.get("name"),
            "set": set_id,
            "number": number,
            "source": {"catalog": "tcgdex", "id": source_id},
        }
        if row.get("image"):
            card["source"]["image_url"] = row["image"]
        if args.rights:
            card["rights"] = args.rights
        for image in paths:
            yield {**card, "image": str(image)}


def write_catalog(rows: Iterable[dict], output: Path | None, stats: Counter) -> int:
    identities: dict[str, tuple] = {}
    seen: set[tuple[str, str, str]] = set()
    temporary = None
    try:
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            temporary = NamedTemporaryFile(
                "w", encoding="utf-8", newline="\n", dir=output.parent, delete=False
            )
        for row in rows:
            identity = row["id"]
            if "\0" in identity or len(identity.encode("utf-8")) > 512:
                raise ValueError("Card ID must use up to 512 UTF-8 bytes and contain no NUL")
            classification = tuple(row.get(key) for key in ("game", "language", "variant", "equivalence"))
            if identities.setdefault(identity, classification) != classification:
                raise ValueError(f"{identity}: repeated id changes its game, language, variant or equivalence")
            reference = (identity, row["image"], json.dumps(row.get("quad"), separators=(",", ":")))
            if reference in seen:
                continue
            seen.add(reference)
            stats[f"{row['game']}/{row['language']} references"] += 1
            if temporary is not None:
                temporary.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        if not seen:
            raise ValueError("No records with local reference images")
        if temporary is not None and output is not None:
            temporary.close()
            Path(temporary.name).replace(output)
    finally:
        if temporary is not None:
            temporary.close()
            Path(temporary.name).unlink(missing_ok=True)
    return len(identities)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="validate and optionally normalize or merge JSONL catalogs")
    validate.add_argument("input", nargs="+", type=Path)
    validate.add_argument("--output", type=Path)
    adapters = {
        "legacy": legacy_rows,
        "scryfall": scryfall_rows,
        "tcgdex": tcgdex_rows,
    }
    for name in adapters:
        adapter = commands.add_parser(name, help=f"import {name} metadata against local references")
        adapter.add_argument("input", type=Path)
        adapter.add_argument("--images", type=Path, required=True)
        adapter.add_argument("--output", type=Path, required=True)
        language_help = "required language of the card list" if name == "tcgdex" else "repeatable, default: en and ja"
        adapter.add_argument("--language", action="append", type=str.lower, help=language_help)
        adapter.add_argument("--rights", help="optional provenance note for this collection of reference images")
        if name == "legacy":
            adapter.add_argument("--assume-language", type=str.lower, help="use only for unlabeled rows from a known language")
    args = parser.parse_args()
    stats: Counter = Counter()
    try:
        if args.command == "validate":
            rows = (row for path in args.input for row in normalized_rows(path))
        else:
            for language in [*(args.language or []), getattr(args, "assume_language", None)]:
                if language is not None and not LANGUAGE_PATTERN.fullmatch(language):
                    raise ValueError(f"invalid language code {language!r}")
            rows = adapters[args.command](args, stats)
        identities = write_catalog(rows, args.output, stats)
    except (ValueError, OSError, EOFError) as error:
        for kind, count in sorted(stats.items()):
            print(f"{count:>7,}  {kind}", file=sys.stderr)
        print(f"Catalog error: {error}", file=sys.stderr)
        return 1
    for kind, count in sorted(stats.items()):
        print(f"{count:>7,}  {kind}")
    print(f"{identities:>7,}  card or variant identities")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

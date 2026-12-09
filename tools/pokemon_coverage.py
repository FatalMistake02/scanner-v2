"""Compare the Cardly Pokémon source catalog against enrolled reference metadata."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from cardly_catalog import write_lines
from catalog import DEFAULT_LANGUAGES, jsonl_rows, required_text, source_rows


def describe_file(path: Path) -> dict:
    with path.open("rb") as stream:
        return {"path": str(path), "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def base_identity(identity: str) -> str:
    base, separator, variant = identity.rpartition("#variant=")
    return base if base and separator and variant else identity


def coverage(source: Path, enrolled: list[Path], source_provenance: Path | None) -> dict:
    expected = {language: set() for language in DEFAULT_LANGUAGES}
    enrolled_ids = {language: set() for language in DEFAULT_LANGUAGES}
    for row in source_rows(source):
        language = required_text(row, "language").lower()
        if language in expected:
            expected[language].add(required_text(row, "id"))

    for path in enrolled:
        for row in jsonl_rows(path):
            if required_text(row, "game").lower() != "pokemon":
                continue
            language = required_text(row, "language").lower()
            if language in enrolled_ids:
                enrolled_ids[language].add(required_text(row, "id"))

    counts = {}
    for language in DEFAULT_LANGUAGES:
        known = expected[language]
        ids = enrolled_ids[language]
        enrolled_printings = {base_identity(identity) for identity in ids}
        represented = known & enrolled_printings
        exact = known & ids
        missing = known - represented
        extra = enrolled_printings - known
        counts[language] = {
            "sourcePrintingCount": len(known),
            "representedPrintingCount": len(represented),
            "baseIdEnrolledCount": len(exact),
            "variantOnlyPrintingCount": len(represented - exact),
            "missingPrintingCount": len(missing),
            "extraPrintingCount": len(extra),
            "missingIds": sorted(missing),
            "extraIds": sorted(extra),
        }

    source_details = describe_file(source)
    if source_provenance:
        publication = json.loads(source_provenance.read_text(encoding="utf-8-sig"))
        if not isinstance(publication, dict):
            raise ValueError("Source provenance must be a JSON object")
        source_details["provenance"] = {**describe_file(source_provenance), "publication": publication}
    return {
        "schemaVersion": 1,
        "source": source_details,
        "enrolled": [describe_file(path) for path in enrolled],
        "languages": counts,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="metadata from tools/cardly_catalog.py")
    parser.add_argument("enrolled", type=Path, nargs="+", help="normalized reference JSONL used to build the pack")
    parser.add_argument("--source-provenance", type=Path, help="optional provenance from tools/cardly_catalog.py")
    parser.add_argument("--output", type=Path, required=True, help="coverage report JSON")
    args = parser.parse_args()
    inputs = [args.source, *args.enrolled]
    if args.source_provenance:
        inputs.append(args.source_provenance)
    if args.output.resolve() in {path.resolve() for path in inputs}:
        parser.error("--output must differ from the input paths")

    try:
        report = coverage(args.source, args.enrolled, args.source_provenance)
        write_lines(args.output, [json.dumps(report, ensure_ascii=False, indent=2)])
    except (ValueError, OSError) as error:
        parser.exit(1, f"{error}\n")

    for language, result in report["languages"].items():
        print(f"{language}: {result['representedPrintingCount']:,}/{result['sourcePrintingCount']:,} represented, "
              f"{result['missingPrintingCount']:,} missing, {result['extraPrintingCount']:,} extra")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()

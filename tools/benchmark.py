"""Measure candidate ranking, acceptance and latency on labeled card images."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
from statistics import median
from time import perf_counter

from PIL import Image, ImageOps

from .index import Scanner


@dataclass(frozen=True)
class Label:
    image: Path
    card_id: str | None
    variant_id: str | None
    review: bool
    quad: list[list[float]] | None
    group: str


def load_labels(path: Path) -> list[Label]:
    labels = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            image = record["image"]
            card_id = record["id"]
            expected = record.get("expected")
            variant_id = record.get("variant_id")
            quad = record.get("quad")
            group = record.get("group", image)
            if not isinstance(image, str) or not image or not isinstance(group, str) or not group:
                raise ValueError("image and group must be nonempty strings")
            if card_id is not None and (not isinstance(card_id, str) or not card_id):
                raise ValueError("id must be a nonempty string or null")
            if expected not in (None, "review"):
                raise ValueError('expected must be omitted or "review"')
            if variant_id is not None and (not card_id or not isinstance(variant_id, str) or not variant_id):
                raise ValueError("variant_id requires a nonempty variant ID and card ID")
            if quad is not None and (
                not isinstance(quad, list) or len(quad) != 4 or any(
                    not isinstance(point, list) or len(point) != 2 or any(
                        type(coordinate) not in (int, float) or not math.isfinite(coordinate)
                        for coordinate in point
                    ) for point in quad
                )
            ):
                raise ValueError("quad must contain four finite [x, y] points")
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise ValueError(f"{path}:{line_number}: {error}") from error
        labels.append(Label(path.parent / image, card_id, variant_id, expected == "review", quad, group))
    if not labels:
        raise ValueError(f"No benchmark labels in {path}")
    return labels


def rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def benchmark(scanner: Scanner, labels: list[Label]) -> dict:
    samples = []
    for label in labels:
        with Image.open(label.image) as source:
            image = ImageOps.exif_transpose(source)
            started = perf_counter()
            results = scanner.scan(image, limit=5, quad=label.quad)
            elapsed_ms = (perf_counter() - started) * 1000

        top = results[0] if results else {}
        accepted = bool(top.get("accepted"))
        target_id = label.variant_id or label.card_id
        top1 = target_id is not None and top.get("id") == target_id
        samples.append({
            "image": str(label.image),
            "group": label.group,
            "expected_id": label.card_id,
            "expected_variant_id": label.variant_id,
            "expected_review": label.review,
            "top1_correct": top1,
            "top5_correct": target_id is not None and any(candidate["id"] == target_id for candidate in results),
            "accepted": accepted,
            "accepted_correctly": accepted and top1 and not label.review,
            "latency_ms": elapsed_ms,
            "candidates": results,
        })

    positives = [sample for sample in samples if sample["expected_id"] is not None]
    negatives = [sample for sample in samples if sample["expected_id"] is None]
    reviews = [sample for sample in samples if sample["expected_review"]]
    accepted = [sample for sample in samples if sample["accepted"]]
    variants = [sample for sample in positives if sample["expected_variant_id"] is not None]
    accepted_variants = [sample for sample in variants if sample["accepted"]]
    latencies = sorted(sample["latency_ms"] for sample in samples)
    return {
        "image_count": len(samples),
        "group_count": len({label.group for label in labels}),
        "positive_count": len(positives),
        "negative_count": len(negatives),
        "review_count": len(reviews),
        "top1_accuracy": rate(sum(sample["top1_correct"] for sample in positives), len(positives)),
        "top5_accuracy": rate(sum(sample["top5_correct"] for sample in positives), len(positives)),
        "accepted_count": len(accepted),
        "acceptance_coverage": rate(len(accepted), len(samples)),
        "acceptance_precision": rate(sum(sample["accepted_correctly"] for sample in accepted), len(accepted)),
        "negative_false_accept_rate": rate(sum(sample["accepted"] for sample in negatives), len(negatives)),
        "review_accept_rate": rate(sum(sample["accepted"] for sample in reviews), len(reviews)),
        "variant_labeled_count": len(variants),
        "variant_accepted_count": len(accepted_variants),
        "variant_acceptance_precision": rate(sum(sample["accepted_correctly"] for sample in accepted_variants), len(accepted_variants)),
        "first_scan_ms": samples[0]["latency_ms"],
        "median_scan_ms": median(latencies),
        "p95_scan_ms": latencies[math.ceil(len(latencies) * 0.95) - 1],
        "samples": samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", required=True, type=Path, help="Compiled native scanner library")
    parser.add_argument("--pack", required=True, type=Path, help="Recognition pack to evaluate")
    parser.add_argument("--labels", required=True, type=Path, help="JSONL labels with images relative to the labels file")
    args = parser.parse_args()
    labels = load_labels(args.labels)
    with Scanner(args.library, args.pack) as scanner:
        print(json.dumps(benchmark(scanner, labels), indent=2, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()

"""Cache reference images from a local Cardly or Scryfall catalog."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
import hashlib
from http.client import HTTPException
from io import BytesIO
import json
import math
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image

from catalog import (
    DEFAULT_LANGUAGES,
    LANGUAGE_PATTERN,
    LocalImages,
    legacy_image_urls,
    legacy_language,
    legacy_local_paths,
    required_text,
    source_rows,
)


FILE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
MAX_BYTES = 20 * 1024 * 1024
STEM = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,150}(?<!\.)\Z")
WINDOWS_DEVICES = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.IGNORECASE)


def host(url: str) -> str | None:
    location = urlsplit(url)
    if location.scheme == "https" and location.username is None and location.password is None:
        return location.hostname
    return None


class SameHostRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        if host(newurl) != host(request.full_url):
            raise HTTPError(request.full_url, code, "Redirected to a different host", headers, response)
        return super().redirect_request(request, response, code, message, headers, newurl)


class ReferenceFetcher:
    def __init__(self, hosts: set[str], rate: float, timeout: float = 20) -> None:
        self.hosts = hosts
        self.interval = 1 / rate
        self.timeout = timeout
        self.last_request: dict[str, float] = {}
        self.limited_hosts: set[str] = set()
        self.lock = Lock()
        self.opener = build_opener(SameHostRedirect())

    def start_request(self, hostname: str) -> bool:
        while True:
            with self.lock:
                if hostname in self.limited_hosts:
                    return False
                now = monotonic()
                wait = self.last_request.get(hostname, 0) + self.interval - now
                if wait <= 0:
                    self.last_request[hostname] = now
                    return True
            sleep(wait)

    def fetch(self, urls: list[str], root: Path, language: str, source_id: str) -> Path:
        failures = []
        for url in urls:
            hostname = host(url)
            if hostname not in self.hosts:
                failures.append(f"{hostname or '<unavailable>'}: host was not selected")
                continue
            if not self.start_request(hostname):
                failures.append(f"{hostname}: rate limited during this run")
                continue
            try:
                request = Request(url, headers={"User-Agent": "CardlyReferenceCache/1.0", "Accept": "image/*"})
                with self.opener.open(request, timeout=self.timeout) as response:
                    data = response.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES:
                    raise ValueError("image exceeds the download size limit")
                suffix = image_suffix(BytesIO(data))
                if STEM.fullmatch(source_id) and not WINDOWS_DEVICES.match(source_id):
                    destination = root / language / f"{source_id}.{suffix}"
                else:
                    destination = root / f"{hashlib.sha256(url.encode()).hexdigest()}.{suffix}"
                store_file(destination, data)
                return destination
            except HTTPError as error:
                if error.code == 429:
                    with self.lock:
                        self.limited_hosts.add(hostname)
                failures.append(f"{hostname}: HTTP {error.code}")
                error.close()
            except (HTTPException, OSError, ValueError, Image.DecompressionBombError) as error:
                failures.append(f"{hostname}: {error}")
        raise ValueError("; ".join(dict.fromkeys(failures)) or "no source image URL")


def image_suffix(source: Path | BytesIO) -> str:
    with Image.open(source) as image:
        format = image.format
        if format not in FILE_FORMATS or min(image.size) < 64:
            raise ValueError("expected a PNG, JPEG or WebP reference with at least 64 pixels per side")
        image.load()
    return FILE_FORMATS[format]


def store_file(destination: Path, data: bytes) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("wb", dir=destination.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temporary.replace(destination)
        finally:
            stream.close()
            temporary.unlink(missing_ok=True)


@dataclass
class Reference:
    id: str
    language: str
    stem: str
    urls: list[str]
    existing: list[Path]


def legacy_references(source: Path, images: LocalImages, languages: set[str], stats: Counter) -> Iterator[Reference]:
    for row in source_rows(source):
        identity = required_text(row, "id")
        urls = legacy_image_urls(row)
        language = legacy_language(row, urls)
        if language is None:
            stats["unknown language"] += 1
            continue
        if language not in languages:
            continue
        stem = str(row.get("source_id") or identity.removeprefix("japan:"))
        paths = [path for group in legacy_local_paths(images, stem, language, urls) for path in group]
        yield Reference(identity, language, stem, urls, paths)


def scryfall_image_urls(row: dict) -> list[str]:
    if row.get("image_status") in ("missing", "placeholder"):
        return []
    urls = row.get("image_uris") or {}
    return list(dict.fromkeys(
        value
        for field in ("large", "normal", "png", "small")
        if isinstance(value := urls.get(field), str) and value
    ))


def scryfall_references(source: Path, images: LocalImages, languages: set[str]) -> Iterator[Reference]:
    for row in source_rows(source):
        language = required_text(row, "lang").lower()
        if language not in languages or "paper" not in (row.get("games") or []):
            continue
        printing = required_text(row, "id")
        identity = f"mtg:{language}:{printing}"
        faces = row.get("card_faces") or []
        if row.get("image_uris") or not faces:
            paths = [*images.find(printing, language), *images.find(f"{printing}-front", language)]
            yield Reference(identity, language, printing, scryfall_image_urls(row), paths)
        else:
            for face, side in zip(faces, ("front", "back")):
                stem = f"{printing}-{side}"
                urls = [] if row.get("image_status") in ("missing", "placeholder") else scryfall_image_urls(face)
                paths = images.find(stem, language)
                if side == "front":
                    paths = [*paths, *images.find(printing, language)]
                yield Reference(identity, language, stem, urls, paths)


def cache_references(args: argparse.Namespace) -> Counter:
    args.images.mkdir(parents=True, exist_ok=True)
    images = LocalImages(args.images)
    fetcher = ReferenceFetcher(set(args.host), args.rate, args.timeout)
    languages = set(args.language or DEFAULT_LANGUAGES)
    stats: Counter = Counter()
    requests = 0
    seen = set()
    report_path = args.images / "fetch-failures.jsonl"
    if report_path.resolve() == args.input.resolve():
        raise ValueError("Input catalog and failure report must be different files")
    if args.format == "scryfall":
        references = scryfall_references(args.input, images, languages)
    else:
        references = legacy_references(args.input, images, languages, stats)
    with report_path.open("w", encoding="utf-8") as report, ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {}

        def write_failure(reference, error):
            report.write(json.dumps({
                "id": reference.id,
                "language": reference.language,
                "stem": reference.stem,
                "error": error,
            }, ensure_ascii=False) + "\n")

        def collect_finished():
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in finished:
                reference = pending.pop(future)
                try:
                    future.result()
                    stats["downloaded"] += 1
                    if args.progress_every and stats["downloaded"] % args.progress_every == 0:
                        print(f"Cached {stats['downloaded']:,} images this run", file=sys.stderr, flush=True)
                except ValueError as failure:
                    stats["download failed"] += 1
                    write_failure(reference, str(failure))

        for reference in references:
            key = reference.id, reference.stem
            if key in seen:
                continue
            seen.add(key)
            cached = False
            for path in reference.existing:
                try:
                    image_suffix(path)
                    cached = True
                    break
                except (OSError, ValueError, Image.DecompressionBombError):
                    continue
            if cached:
                stats["already cached"] += 1
                continue
            permitted = [
                url for url in reference.urls
                if host(url) in fetcher.hosts and "default-card-image" not in url
            ]
            if not permitted:
                stats["no URL on selected hosts"] += 1
                write_failure(reference, "no card image URL on a selected host")
                continue
            if args.limit and requests >= args.limit:
                break
            requests += 1
            if args.prefer_small:
                permitted.reverse()
            future = pool.submit(fetcher.fetch, permitted, images.root, reference.language, reference.stem)
            pending[future] = reference
            if len(pending) >= args.jobs:
                collect_finished()
        while pending:
            collect_finished()
    print(f"Per-card failures: {report_path}")
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="legacy cards.source.json or Scryfall All Cards snapshot")
    parser.add_argument("--format", choices=("legacy", "scryfall"), default="legacy")
    parser.add_argument("--images", type=Path, required=True, help="directory for validated local references")
    parser.add_argument("--host", action="append", required=True, type=str.lower, help="HTTPS image hosts to include, repeatable")
    parser.add_argument("--language", action="append", type=str.lower, help="catalog languages to include, default en and ja")
    parser.add_argument("--rate", type=float, default=2, help="maximum requests per second per host, default 2")
    parser.add_argument("--jobs", type=int, default=1, choices=range(1, 33), metavar="1-32", help="simultaneous downloads, default 1")
    parser.add_argument("--prefer-small", action="store_true", help="try the smaller full-card image before other sizes")
    parser.add_argument("--timeout", type=float, default=20, help="socket timeout in seconds, default 20")
    parser.add_argument("--progress-every", type=int, default=250, help="print progress every N downloads, or 0 to disable")
    parser.add_argument("--limit", type=int, help="maximum uncached references to try this run")
    args = parser.parse_args()
    if not math.isfinite(args.rate) or not 0 < args.rate <= 24:
        parser.error("--rate must be greater than zero and at most 24")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive reference count")
    if args.progress_every < 0:
        parser.error("--progress-every must be zero or a positive count")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive")
    if any(not LANGUAGE_PATTERN.fullmatch(language) for language in (args.language or [])):
        parser.error("--language must be a language code")
    try:
        stats = cache_references(args)
    except (OSError, ValueError, EOFError) as error:
        print(f"Fetch error: {error}", file=sys.stderr)
        return 1
    for label, count in sorted(stats.items()):
        print(f"{count:>7,}  {label}")
    return int(bool(stats["download failed"]))


if __name__ == "__main__":
    raise SystemExit(main())

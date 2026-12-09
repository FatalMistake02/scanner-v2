"""Build, extend, scan, and calibrate a Cardly recognition pack."""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
from dataclasses import dataclass
import hashlib
import io
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import tempfile
from itertools import islice
from typing import Iterable

from PIL import Image, ImageOps


HEADER = struct.Struct('<8s7I28x')
MAGIC = b'CRDLYV2\0'
VERSION = 1
COARSE = 288
FINE = 1536
ROW = struct.Struct('<II')
DEFAULT_THRESHOLD = 0.76
DEFAULT_MARGIN = 0.035
MAX_SIDE = 1280


class Match(C.Structure):
    _fields_ = [('id', C.c_char_p), ('score', C.c_float), ('accepted', C.c_int)]


class Core:
    def __init__(self, library: Path):
        self.dll = C.CDLL(str(library.resolve()))
        self.dll.cardly_index_open.argtypes = [C.c_char_p, C.c_char_p, C.c_size_t]
        self.dll.cardly_index_open.restype = C.c_void_p
        self.dll.cardly_index_close.argtypes = [C.c_void_p]
        self.dll.cardly_index_close.restype = None
        pixels = [C.c_char_p, C.c_int, C.c_int, C.c_int, C.c_int, C.POINTER(C.c_float)]
        self.dll.cardly_scan.argtypes = [C.c_void_p, *pixels, C.c_int, C.POINTER(Match)]
        self.dll.cardly_scan.restype = C.c_int
        self.dll.cardly_describe.argtypes = [*pixels, C.c_char_p, C.c_size_t]
        self.dll.cardly_describe.restype = C.c_int

    def describe(self, image: Image.Image, quad) -> bytes:
        if quad is None:
            x, y = image.width - 1, image.height - 1
            quad = [(0, 0), (x, 0), (x, y), (0, y)]
        output = C.create_string_buffer(COARSE + FINE)
        count = self.dll.cardly_describe(*image_args(image, quad), output, len(output))
        if count != len(output):
            raise ValueError('invalid reference image or card quadrilateral')
        return output.raw


def image_args(image: Image.Image, quad):
    original_x, original_y = image.width - 1, image.height - 1
    if max(image.size) > MAX_SIDE:
        image = image.copy()
        image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.BILINEAR)
    if image.mode != 'RGB':
        if 'A' in image.getbands() or 'transparency' in image.info:
            rgba = image.convert('RGBA')
            image = Image.new('RGB', rgba.size, 'white')
            image.paste(rgba, mask=rgba.getchannel('A'))
        else:
            image = image.convert('RGB')
    points = None
    if quad is not None:
        if original_x <= 0 or original_y <= 0 or len(quad) != 4 or any(len(point) != 2 for point in quad):
            raise ValueError('quad must contain four [x, y] points in source pixel coordinates')
        scale_x = (image.width - 1) / original_x
        scale_y = (image.height - 1) / original_y
        points = (C.c_float * 8)(*(v for x, y in quad for v in (x * scale_x, y * scale_y)))
    return image.tobytes(), image.width, image.height, image.width * 3, 3, points


class Scanner:
    def __init__(self, library: Path, pack: Path):
        self.core = Core(library)
        error = C.create_string_buffer(1024)
        self.index = self.core.dll.cardly_index_open(str(pack.resolve()).encode('utf-8'), error, len(error))
        if not self.index:
            raise ValueError(error.value.decode('utf-8', errors='replace'))

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()

    def close(self):
        if self.index:
            self.core.dll.cardly_index_close(self.index)
            self.index = None

    def scan(self, image: Image.Image, *, limit: int = 5, quad=None) -> list[dict]:
        if not self.index or not 1 <= limit <= 20:
            raise ValueError('scan requires an open pack and a limit from 1 to 20')
        matches = (Match * limit)()
        count = self.core.dll.cardly_scan(self.index, *image_args(image, quad), limit, matches)
        if count < 0:
            raise ValueError('invalid input image or card quadrilateral')
        return [{'id': row.id.decode('utf-8'), 'score': row.score, 'accepted': bool(row.accepted)}
                for row in matches[:count]]


@dataclass(frozen=True)
class Reference:
    id: str
    image: Path
    quad: list | None


def load_catalog(path: Path, games: list[str], languages: list[str]):
    refs = []
    cards = {}
    with path.open(encoding='utf-8-sig') as source:
        for lineno, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                keys = ('id', 'game', 'language', 'image')
                if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k] for k in keys):
                    raise ValueError(f'required nonempty text fields: {", ".join(keys)}')
                if games and row['game'] not in games or languages and row['language'] not in languages:
                    continue
                id = row['id']
                if '\0' in id or len(id.encode('utf-8')) > 512:
                    raise ValueError('invalid card id')
                if any(row.get(key) is not None and (not isinstance(row[key], str) or not row[key])
                       for key in ('equivalence', 'variant')):
                    raise ValueError('equivalence and variant must be nonempty text when present')
                identity = tuple(row.get(k) for k in ('game', 'language', 'equivalence', 'variant'))
                if id in cards and identity != cards[id]:
                    raise ValueError(f'conflicting metadata for {id!r}')
                cards[id] = identity
                refs.append(Reference(id, path.parent / row['image'], row.get('quad')))
            except (TypeError, ValueError) as error:
                raise ValueError(f'{path}:{lineno}: {error}') from error
    if not refs:
        raise ValueError(f'no matching references in {path}')
    return refs, cards


def encode_key(reference: Reference, image: bytes, core_hash: bytes) -> str:
    identity = hashlib.sha256(core_hash)
    identity.update(json.dumps(reference.quad, separators=(',', ':')).encode())
    identity.update(image)
    return identity.hexdigest()


def header(count: int, id_bytes: int, threshold: float, margin: float) -> bytes:
    if not (0 < count and 0 < id_bytes and 0 <= threshold <= 1 and 0 <= margin <= 1):
        raise ValueError('invalid pack length or thresholds')
    return HEADER.pack(MAGIC, VERSION, count, COARSE, FINE, id_bytes, round(threshold * 10000), round(margin * 10000))


def write_pack(output: Path, pack_header: bytes, files: Iterable):
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix=output.name + '.', dir=output.parent, delete=False) as stream:
        name = Path(stream.name)
        try:
            stream.write(pack_header)
            for file in files:
                if isinstance(file, bytes) or isinstance(file, bytearray):
                    stream.write(file)
                else:
                    shutil.copyfileobj(file, stream)
            stream.close()
            name.replace(output)
        finally:
            stream.close()
            name.unlink(missing_ok=True)


def build(args):
    refs, cards = load_catalog(args.catalog, args.game, args.language)
    offsets = {}
    ids = bytearray()
    groups = defaultdict(set)
    for id, (game, language, group, _) in cards.items():
        offsets[id] = len(ids)
        ids.extend(id.encode('utf-8') + b'\0')
        if group:
            groups[game, group].add(id)
    ambiguous = set().union(*(group for group in groups.values() if len(group) > 1))
    if HEADER.size + len(refs) * (COARSE + FINE + ROW.size) + len(ids) > 2**31:
        raise ValueError('pack exceeds 2 GiB; split the catalog by game or language')

    core = Core(args.library)
    # A cache produced with a different implementation must be rebuilt.
    core_hash = hashlib.sha256(args.library.read_bytes()).digest()
    args.cache.parent.mkdir(parents=True, exist_ok=True)
    with (sqlite3.connect(args.cache) as cache, ThreadPoolExecutor(max_workers=args.jobs) as pool,
          tempfile.TemporaryFile() as coarse, tempfile.TemporaryFile() as fine, tempfile.TemporaryFile() as rows):
        cache.execute('CREATE TABLE IF NOT EXISTS descriptors (key TEXT PRIMARY KEY, value BLOB NOT NULL)')

        def compute(ref, content):
            try:
                with Image.open(io.BytesIO(content)) as opened:
                    return core.describe(ImageOps.exif_transpose(opened), ref.quad)
            except (OSError, ValueError, TypeError) as error:
                raise ValueError(f'{ref.image}: {error}') from error

        hit_count = 0
        count = 0
        iterator = iter(refs)
        while batch := tuple(islice(iterator, args.jobs * 4)):
            pending = []
            for ref in batch:
                data = ref.image.read_bytes()
                key = encode_key(ref, data, core_hash)
                cached = cache.execute('SELECT value FROM descriptors WHERE key = ?', (key,)).fetchone()
                if cached and len(cached[0]) == COARSE + FINE:
                    pending.append((ref, key, cached[0], None))
                    hit_count += 1
                else:
                    pending.append((ref, key, None, pool.submit(compute, ref, data)))
            for ref, key, data, future in pending:
                if future is not None:
                    data = future.result()
                    cache.execute('INSERT OR REPLACE INTO descriptors VALUES (?, ?)', (key, data))
                coarse.write(data[:COARSE])
                fine.write(data[COARSE:])
                rows.write(ROW.pack(offsets[ref.id], ref.id in ambiguous))
                count += 1
            cache.commit()
        for stream in (coarse, fine, rows):
            stream.seek(0)
        write_pack(args.out, header(count, len(ids), args.threshold, args.margin), (coarse, fine, rows, ids))
    print(json.dumps({'pack': str(args.out), 'cards': len(cards), 'references': count,
                      'ambiguous_cards': len(ambiguous), 'cached_references': hit_count,
                      'bytes': args.out.stat().st_size}))


def pack_metadata(pack: Path):
    with pack.open('rb') as source:
        magic, version, count, coarse, fine, id_bytes, threshold, margin = HEADER.unpack(source.read(HEADER.size))
        if (magic, version, coarse, fine) != (MAGIC, VERSION, COARSE, FINE):
            raise ValueError('unsupported Cardly pack')
        source.seek(HEADER.size + count * (COARSE + FINE))
        table = source.read(count * ROW.size)
        ids = source.read(id_bytes)
        ambiguous = set()
        for offset, flags in ROW.iter_unpack(table):
            if flags:
                ambiguous.add(ids[offset:ids.index(b'\0', offset)].decode('utf-8'))
    return count, id_bytes, ambiguous


def choose_thresholds(samples, min_precision, max_false_accept):
    positives = sum(valid for _, _, valid, _ in samples)
    negatives = sum(negative for _, _, _, negative in samples)
    if not positives or not negatives:
        raise ValueError('calibration requires correctly ranked positives and negative or review images')
    thresholds = range(4500, 10001, 100)
    margins = range(0, 4001, 100)
    # Accumulate coverage from highest scores down for each candidate margin.
    best = None
    ranked = sorted(samples, reverse=True)
    for margin in margins:
        correct = errors = false_accepts = i = 0
        for threshold in reversed(thresholds):
            while i < len(ranked) and ranked[i][0] >= threshold / 10000:
                _, gap, valid, negative = ranked[i]
                i += 1
                if gap > margin / 10000:
                    correct += valid
                    errors += not valid
                    false_accepts += negative
            if not correct or correct / (correct + errors) < min_precision or false_accepts / negatives > max_false_accept:
                continue
            candidate = (correct, -errors, threshold, margin, false_accepts)
            if best is None or candidate > best:
                best = candidate
    if best is None:
        raise ValueError('no threshold and margin met the requested precision and false-accept targets')
    correct, neg_errors, threshold, margin, false_accepts = best
    return threshold / 10000, margin / 10000, correct, -neg_errors, false_accepts


def calibrate(args):
    from .benchmark import load_labels

    samples = []
    with Scanner(args.library, args.pack) as scanner:
        count, id_bytes, ambiguous = pack_metadata(args.pack)
        for label in load_labels(args.labels):
            negative = label.card_id is None or label.review
            with Image.open(label.image) as image:
                hits = scanner.scan(ImageOps.exif_transpose(image), limit=2, quad=label.quad)
            top = hits[0]
            blocked = top['id'] in ambiguous
            score = -1 if blocked else top['score']
            gap = score - (hits[1]['score'] if len(hits) > 1 else 0)
            target_id = label.variant_id or label.card_id
            samples.append((score, gap, not negative and top['id'] == target_id and not blocked, negative))
    threshold, margin, correct, errors, false_accepts = choose_thresholds(samples, args.min_precision, args.max_false_accept)
    with args.pack.open('rb') as source:
        source.seek(HEADER.size)
        if args.pack.resolve() == args.out.resolve():
            raise ValueError('calibrated output must use a new path')
        write_pack(args.out, header(count, id_bytes, threshold, margin), (source,))
    print(json.dumps({'pack': str(args.out), 'threshold': threshold, 'margin': margin,
                      'accepted_correctly': correct, 'accepted_incorrectly': errors,
                      'negative_or_review_accepted': false_accepts, 'label_count': len(samples)}))


def manifest(args):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}', args.version):
        raise ValueError('version must be a safe path segment')
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', args.game):
        raise ValueError('game must be a lowercase slug')
    if any(not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', language) for language in args.language):
        raise ValueError('languages must be lowercase language codes')
    if args.pack.resolve().parent != args.out.resolve().parent or args.pack.resolve() == args.out.resolve():
        raise ValueError('place manifest.json next to its binary pack, using distinct filenames')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', args.pack.name):
        raise ValueError('pack filename must be a safe URL segment')
    with Scanner(args.library, args.pack), args.pack.open('rb') as source:
        data = {
            'schemaVersion': 1,
            'packVersion': args.version,
            'game': args.game,
            'languages': sorted(set(args.language)),
            'index': {'url': args.pack.name, 'bytes': args.pack.stat().st_size,
                      'sha256': hashlib.file_digest(source, 'sha256').hexdigest()},
        }
    write_pack(args.out, b'', ((json.dumps(data, indent=2) + '\n').encode(),))
    print(json.dumps({'manifest': str(args.out), **data}))


def probability(value):
    parsed = float(value)
    if not math.isfinite(parsed) or not 0 <= parsed <= 1:
        raise argparse.ArgumentTypeError('must be in [0,1]')
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    add = sub.add_parser('build', help='Enroll local images into an offline pack')
    add.set_defaults(run=build)
    add.add_argument('--catalog', required=True, type=Path)
    add.add_argument('--game', action='append', default=[])
    add.add_argument('--language', action='append', default=[])
    add.add_argument('--out', required=True, type=Path)
    add.add_argument('--cache', default=Path('.local/descriptors.sqlite3'), type=Path)
    add.add_argument('--jobs', default=4, type=int, choices=range(1, 33), metavar='1-32')
    add.add_argument('--threshold', default=DEFAULT_THRESHOLD, type=probability)
    add.add_argument('--margin', default=DEFAULT_MARGIN, type=probability)
    scan = sub.add_parser('scan', help='Recognize one local image')
    scan.add_argument('--pack', required=True, type=Path)
    scan.add_argument('--image', required=True, type=Path)
    scan.set_defaults(run=scan_file)
    train = sub.add_parser('calibrate', help='Fit acceptance thresholds on labeled phone captures')
    train.set_defaults(run=calibrate)
    train.add_argument('--pack', required=True, type=Path)
    train.add_argument('--labels', required=True, type=Path)
    train.add_argument('--out', required=True, type=Path)
    train.add_argument('--min-precision', default=0.99, type=probability)
    train.add_argument('--max-false-accept', default=0.01, type=probability)
    deploy = sub.add_parser('manifest', help='Write a mobile manifest beside a complete pack')
    deploy.set_defaults(run=manifest)
    deploy.add_argument('--pack', required=True, type=Path)
    deploy.add_argument('--out', required=True, type=Path)
    deploy.add_argument('--game', required=True)
    deploy.add_argument('--language', action='append', required=True)
    deploy.add_argument('--version', required=True)
    for command in (add, scan, train, deploy):
        command.add_argument('--library', required=True, type=Path)
    args = parser.parse_args()
    try:
        args.run(args)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f'{error}\n')


def scan_file(args):
    with Scanner(args.library, args.pack) as scanner, Image.open(args.image) as image:
        print(json.dumps(scanner.scan(ImageOps.exif_transpose(image)), indent=2))


if __name__ == '__main__':
    main()

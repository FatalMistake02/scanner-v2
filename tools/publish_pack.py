"""Upload a scanner pack and then publish its manifest."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import BinaryIO
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


DEFAULT_BASE = "https://storage.cardlyapp.net"
PART_BYTES = 8 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024
PACK_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\.cardly")


def read_manifest(path: Path) -> tuple[bytes, dict]:
    with path.open("rb") as stream:
        content = stream.read(MAX_MANIFEST_BYTES + 1)
    if not 0 < len(content) <= MAX_MANIFEST_BYTES:
        raise ValueError("Manifest must be between 1 byte and 16 KiB")
    manifest = json.loads(content)
    if not isinstance(manifest, dict):
        raise ValueError("Manifest must be a JSON object")
    version = manifest.get("packVersion")
    languages = manifest.get("languages")
    if (
        type(manifest.get("schemaVersion")) is not int
        or manifest["schemaVersion"] != 1
        or manifest.get("game") not in ("pokemon", "mtg")
        or not isinstance(version, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", version)
        or not isinstance(languages, list)
        or not all(isinstance(language, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", language)
                   for language in languages)
        or not {"en", "ja"} <= set(languages)
    ):
        raise ValueError("Expected a v1 Pokémon or MTG manifest with English and Japanese")
    index = manifest.get("index")
    if (
        not isinstance(index, dict)
        or not isinstance(index.get("url"), str)
        or not PACK_NAME.fullmatch(index["url"])
        or type(index.get("bytes")) is not int
        or not 0 < index["bytes"] <= 2**31
        or not isinstance(index.get("sha256"), str)
        or not re.fullmatch(r"[a-f0-9]{64}", index["sha256"])
    ):
        raise ValueError("Expected a local .cardly filename, size and lowercase SHA-256 in index")
    return content, manifest


def https_origin(value: str) -> str:
    origin = urlsplit(value)
    if (
        origin.scheme != "https"
        or not origin.hostname
        or origin.username is not None
        or origin.password is not None
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
    ):
        raise ValueError("--base must be an HTTPS origin")
    return f"https://{origin.netloc}"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Publisher:
    def __init__(self, base: str, token: str) -> None:
        self.base = https_origin(base)
        self.token = token
        self.opener = build_opener(NoRedirect())

    def request(self, method: str, url: str, data: bytes | None = None, *, content_type=None):
        headers = {"User-Agent": "CardlyPackPublisher/1.0"}
        if method != "GET":
            headers["X-Cardly-Publish-Token"] = self.token
        if content_type:
            headers["Content-Type"] = content_type
        if data is not None:
            headers["Content-Length"] = str(len(data))
        return self.opener.open(Request(url, data=data, headers=headers, method=method), timeout=120)

    def request_json(self, method: str, url: str, data: bytes, content_type=None) -> dict:
        with self.request(method, url, data, content_type=content_type) as response:
            result = json.loads(response.read(65537))
        if not isinstance(result, dict):
            raise ValueError("Expected an object from scanner storage")
        return result

    def verify_existing(self, url: str, index: dict) -> None:
        digest = hashlib.sha256()
        count = 0
        with self.request("GET", url) as response:
            while chunk := response.read(PART_BYTES):
                count += len(chunk)
                if count > index["bytes"]:
                    raise ValueError("An existing pack has different contents. Use a new filename.")
                digest.update(chunk)
        if count != index["bytes"] or digest.hexdigest() != index["sha256"]:
            raise ValueError("An existing pack has different contents. Use a new filename.")

    def upload(self, url: str, source: BinaryIO, index: dict) -> None:
        try:
            initialized = self.request_json("POST", url, b"")
        except HTTPError as error:
            if error.code != 409:
                raise
            error.close()
            self.verify_existing(url, index)
            print(f"Verified existing binary {index['url']}")
            return
        upload_id = initialized.get("uploadId")
        if not isinstance(upload_id, str) or not upload_id:
            raise ValueError("Scanner storage did not return an upload ID")
        upload_url = f"{url}?{urlencode({'uploadId': upload_id})}"
        parts = []
        digest = hashlib.sha256()
        count = 0
        try:
            while chunk := source.read(PART_BYTES):
                number = len(parts) + 1
                count += len(chunk)
                if count > index["bytes"]:
                    raise ValueError("Local binary changed while uploading")
                digest.update(chunk)
                part_url = f"{upload_url}&part={number}"
                part = self.request_json("PUT", part_url, chunk, "application/octet-stream")
                etag = part.get("etag")
                if part.get("partNumber") != number or not isinstance(etag, str) or not etag:
                    raise ValueError(f"Scanner storage returned invalid metadata for part {number}")
                parts.append({"partNumber": number, "etag": etag})
            if count != index["bytes"] or digest.hexdigest() != index["sha256"]:
                raise ValueError("Local binary changed while uploading")
            body = json.dumps({"parts": parts}, separators=(",", ":")).encode("utf-8")
            completed = self.request_json("POST", upload_url, body, "application/json")
            if completed.get("bytes") != count:
                raise ValueError("Scanner storage reported an unexpected completed binary size")
        except BaseException:
            try:
                with self.request("DELETE", upload_url):
                    pass
            except OSError:
                print("Could not abort the incomplete upload", file=sys.stderr)
            raise
        print(f"Uploaded {len(parts)} parts ({count:,} bytes)")

    def publish(self, path: Path) -> str:
        content, manifest = read_manifest(path)
        index = manifest["index"]
        release = f"{self.base}/recognition-v2/{manifest['game']}"
        pack = path.parent / index["url"]
        with pack.open("rb") as source:
            if (
                os.fstat(source.fileno()).st_size != index["bytes"]
                or hashlib.file_digest(source, "sha256").hexdigest() != index["sha256"]
            ):
                raise ValueError("Local binary size or SHA-256 differs from the manifest")
            source.seek(0)
            self.upload(f"{release}/{index['url']}", source, index)
        url = f"{release}/manifest.json"
        result = self.request_json("PUT", url, content, "application/json")
        if result.get("published") != manifest["packVersion"]:
            raise ValueError("Scanner storage did not confirm the expected manifest version")
        return url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="manifest generated by tools.index")
    parser.add_argument("--base", default=DEFAULT_BASE, help="scanner storage HTTPS origin")
    args = parser.parse_args()
    token = os.environ.get("SCANNER_PUBLISH_TOKEN")
    if not token:
        parser.error("Set SCANNER_PUBLISH_TOKEN before publishing")
    try:
        url = Publisher(args.base, token).publish(args.manifest)
    except HTTPError as error:
        error.close()
        print(f"Scanner storage rejected the request (HTTP {error.code})", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(f"Publish error: {error}", file=sys.stderr)
        return 1
    print(f"Published {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

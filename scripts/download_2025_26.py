"""Download or verify Neil Johnson's published 2025-26 NBA tracking archive."""

import argparse
import contextlib
import datetime as dt
import email.utils
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zipfile


SOURCE = "https://downloads.neilball.org/NBA-2025-26-Available-Tracking.zip"
NAME = "NBA-2025-26-Available-Tracking.zip"
SIZE = 5_170_096_251
SHA256 = "2450b2fafb66698b39a89592c6ac3767c7ba0c3e4581b1a65042041e0f7ea0b0"
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[1] / "data"
CHUNK_SIZE = 1 << 20
TRANSIENT_HTTP = {408, 429, 500, 502, 503, 504}
UPSTREAM_PREFIX = "NBA-2025-26-all-Tracking/"
MANIFEST_NAME = "SHA256SUMS.json"
# The publisher's manifest covers the other 6,067 files. The following
# control-file digests were measured in the pinned, unmodified publisher ZIP.
CONTROL = {
    MANIFEST_NAME: "72f7983d1c1223e692c6de8e91156e88afeec78820c55d63bc2ede854c640867",
    "PART-01.json": "a49bf6a8f13c856384cea7ecb34c0629c071705275c2537ef93f7a21560a6e5b",
    "PART-02.json": "b4fcb9a8b36f353728049f001d9862f511e29d24feb5af3bf21020d58a44b37a",
    "PART-03.json": "73e21fcc06cda52577c0f9b0e3d18b6ae287ff9c998c44b69d75202c9e8bb358",
    "PART-04.json": "ceaaee3f94595189058ee2ef4bd6474d672420ffff71b84eca93f2da2d3047f7",
    "PART-05.json": "535dad8f9201d76f983597c139c5a582c99ae7a57c710c99bb27c0741a03a181",
    "PART-06.json": "215723d2f787fd6b455989f9f491a31194c6c3181856527164cae5b3d7597634",
    "PART-07.json": "13da94b4070f39510a0e181b9f910e48c9ba8bb4e10a3ae3a2245bb8d6365ce8",
    "PART-08.json": "426db95487fd691f7733e651c7cecee40e698594582fd1cd17e1250938d406d5",
    "PART-09.json": "ac5e268b76cddad1504c3be4aff77319302e8bd438070923df07c834eca05f1c",
    "PART-10.json": "43cab379beb360a3fccc54ed5ffc654ab60a0677dc25be9131a2bee78f5fd13c",
    "PART-11.json": "c6182fcde0d7610b9d7e88fe991d2f9f4c1f64d0915fe7ce708e68e8ce1cf3fa",
    "PART-12.json": "33d72ea45be41224769abc6ea8e42b7be7d9fcd7ca164f55b98b5f89a71cb384",
}


def expected_members(raw_manifest):
    if hashlib.sha256(raw_manifest).hexdigest() != CONTROL[MANIFEST_NAME]:
        raise ValueError("Publisher manifest SHA-256 mismatch.")
    return {**json.loads(raw_manifest), **CONTROL}


def verify_file(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 mismatch for {path}. Existing file was preserved.")


def verify_tree(directory):
    members = expected_members((directory / MANIFEST_NAME).read_bytes())
    for name, expected in members.items():
        verify_file(directory / name, expected)
    print(f"Verified {len(members):,} original publisher files in {directory}.")


def restore_tree(archive_path, directory):
    """Fill absent files from a verified ZIP. Retain existing files and stop at a mismatch."""
    directory.mkdir(parents=True, exist_ok=True)
    external_cache = Path(tempfile.gettempdir()) / "nba-tracking-archive"
    external_cache.mkdir(parents=True, exist_ok=True)
    lock_key = hashlib.sha256(os.fsencode(directory.resolve())).hexdigest()[:24]
    with download_lock(external_cache / (lock_key + ".lock")), zipfile.ZipFile(archive_path) as archive:
        members = expected_members(archive.read(UPSTREAM_PREFIX + MANIFEST_NAME))
        restored = 0
        for name, expected in members.items():
            target = directory / name
            if target.exists():
                verify_file(target, expected)
                continue
            if not target.resolve().is_relative_to(directory.resolve()):
                raise ValueError(f"Refusing to restore outside {directory}: {target}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, suffix=".part") as output:
                stage = Path(output.name)
            try:
                digest = hashlib.sha256()
                with archive.open(UPSTREAM_PREFIX + name) as src, stage.open("wb") as dst:
                    while block := src.read(CHUNK_SIZE):
                        dst.write(block)
                        digest.update(block)
                if digest.hexdigest() != expected:
                    raise ValueError(f"Publisher member SHA-256 mismatch: {name}")
                os.replace(stage, target)
                restored += 1
            finally:
                stage.unlink(missing_ok=True)
        print(f"Restored {restored:,} files. Verified all {len(members):,} original publisher files.")


def verify(path, size=SIZE, sha256=SHA256):
    if path.stat().st_size != size:
        raise ValueError(f"Unexpected size for {path}. Expected {size:,} bytes.")
    with path.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != sha256:
        raise ValueError(f"SHA-256 mismatch for {path}. Found {actual}, expected {sha256}.")


def open_range(url, requested):
    request = Request(url, headers={
        "Accept-Encoding": "identity",
        "Range": "bytes=" + requested,
        "User-Agent": "NBA-tracking-archive/1.0",
    })
    return urlopen(request, timeout=90)


def checked_range(response, offset, size):
    content_range = response.headers.get("Content-Range", "")
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
    if not match:
        raise ValueError(f"Invalid Content-Range header: {content_range!r}")
    start, end, total = map(int, match.groups())
    if start != offset or not start <= end < size or total != size:
        raise ValueError(f"Unexpected response interval {content_range!r} at offset {offset:,}.")
    return end + 1


def probe(url=SOURCE, size=SIZE):
    with open_range(url, "0-7") as response:
        if response.status != 206 or checked_range(response, 0, size) != 8:
            raise ValueError("Publisher did not confirm the expected archive length and a byte-range response.")
        if not response.read(8).startswith(b"PK\x03\x04"):
            raise ValueError("Publisher's response does not start with a ZIP file header.")
    print(f"Publisher confirms {size:,} bytes and supports resumable downloads.")


@contextlib.contextmanager
def download_lock(path):
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise OSError(f"Another process may be downloading this archive. Lock: {path}") from error
        yield
        # Closing the descriptor releases the lock, including after interruption.


def retry_delay(error, attempt):
    value = error.headers.get("Retry-After") if isinstance(error, HTTPError) else None
    if value:
        if value.isdigit():
            return max(1, int(value))
        try:
            when = email.utils.parsedate_to_datetime(value)
            return max(1, (when - dt.datetime.now(dt.timezone.utc)).total_seconds())
        except (ValueError, OverflowError, TypeError):
            pass
    return min(60, 2 ** (attempt + 1))


def receive(url, part, offset, size):
    with open_range(url, f"{offset}-") as response:
        if response.status == 206:
            end = checked_range(response, offset, size)
        elif response.status == 200:
            if offset:
                raise ValueError("Publisher did not honor the resume request. The partial file was preserved.")
            end = size
        else:
            raise ValueError(f"Unexpected HTTP status {response.status}.")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("Publisher applied a content encoding incompatible with byte offsets.")
        length = response.headers.get("Content-Length")
        if length is not None and int(length) != end - offset:
            raise ValueError("Publisher's Content-Length conflicts with the expected byte interval.")
        with part.open("ab") as out:
            pos = offset
            while pos < end:
                block = response.read(min(CHUNK_SIZE, end - pos))
                if not block:
                    raise EOFError(f"Connection ended at {pos:,} bytes. Saved bytes can be resumed.")
                out.write(block)
                pos += len(block)
                if pos // (256 << 20) > (pos - len(block)) // (256 << 20):
                    print(f"{pos:,} / {size:,} bytes ({100 * pos / size:.0f}%)", flush=True)
    return end


def download(target, url=SOURCE, size=SIZE, sha256=SHA256):
    if target.exists():
        verify(target, size, sha256)
        print(f"Already verified: {target}")
        return
    cache = target.parent / ".downloads"
    cache.mkdir(parents=True, exist_ok=True)
    part = cache / (target.name + ".part")
    with download_lock(cache / (target.name + ".lock")):
        if target.exists():
            verify(target, size, sha256)
            return
        offset = part.stat().st_size if part.exists() else 0
        if offset > size:
            raise ValueError(f"{part} exceeds the expected size. Move it aside before rerunning.")
        if offset:
            print(f"Resuming from {offset:,} bytes.", flush=True)
        failures = 0
        while offset < size:
            try:
                offset = receive(url, part, offset, size)
                failures = 0
            except (HTTPError, URLError, TimeoutError, ConnectionError, http.client.HTTPException, EOFError) as error:
                if isinstance(error, HTTPError) and error.code not in TRANSIENT_HTTP:
                    raise
                if failures >= 4:
                    raise
                delay = retry_delay(error, failures)
                failures += 1
                print(f"{error}  Retrying after {delay:.0f} seconds.", file=sys.stderr, flush=True)
                time.sleep(delay)
                offset = part.stat().st_size if part.exists() else 0
        verify(part, size, sha256)
        if target.exists():
            verify(target, size, sha256)
        else:
            os.replace(part, target)
    print(f"Saved and verified: {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR,
                        help="Directory containing season folders (default: the bundle's data/).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--probe", action="store_true", help="Check the publisher's range response using eight bytes.")
    mode.add_argument("--verify-only", action="store_true", help="Verify the extracted publisher files, or a saved ZIP, offline.")
    parser.add_argument("--archive", type=Path, help="Use this existing original ZIP as the source for missing repository files.")
    parser.add_argument("--check-members", action="store_true",
                        help="Also check ZIP member CRCs when verifying a ZIP. Extracted files always receive individual SHA-256 checks.")
    args = parser.parse_args()
    if args.probe and (args.check_members or args.archive):
        parser.error("--probe only checks the online source")
    if args.probe:
        probe()
        return
    season = args.data_dir.expanduser() / "2025-26"
    directory = season / Path(NAME).stem
    legacy = season / NAME
    target = args.archive.expanduser() if args.archive else legacy
    if directory.is_dir():
        try:
            verify_tree(directory)
            return
        except FileNotFoundError:
            if args.verify_only:
                raise
    if args.verify_only or args.archive or legacy.is_file():
        verify(target)
        print(f"Verified original archive {target} ({SIZE:,} bytes, SHA-256 {SHA256}).")
    else:
        target = Path(tempfile.gettempdir()) / "nba-tracking-archive" / NAME
        download(target)
    if args.check_members:
        with zipfile.ZipFile(target) as archive:
            bad = archive.testzip()
            if bad is not None:
                raise ValueError(f"ZIP member failed its CRC check: {bad}")
            print(f"CRC checked {len(archive.infolist()):,} ZIP members.")
    if not args.verify_only:
        restore_tree(target, directory)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, EOFError, http.client.HTTPException, zipfile.BadZipFile) as error:
        sys.exit(str(error))

"""Verify the files listed in the snapshot manifest, in a ZIP or after extraction."""
import argparse
import hashlib
from pathlib import Path, PurePosixPath
import sys
import zipfile


def manifest_entries(lines):
    seen = set()
    for line in lines:
        digest, name = line.rstrip("\r\n").split("  ", 1)
        path = PurePosixPath(name)
        if (len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)
                or path.is_absolute() or ".." in path.parts or "\\" in name or name in seen):
            raise ValueError(f"Invalid manifest entry for {name}")
        seen.add(name)
        yield digest, name


def verify(open_member, manifest, prefix):
    checked = 0
    errors = 0
    for expect, name in manifest_entries(manifest):
        if prefix and not (name == prefix or name.startswith(prefix.rstrip("/") + "/")):
            continue
        try:
            with open_member(name) as member:
                actual = hashlib.file_digest(member, "sha256").hexdigest()
            if actual != expect:
                raise ValueError("SHA-256 mismatch")
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            errors += 1
        checked += 1
    if not checked:
        raise ValueError("No manifest entries matched")
    print(f"Checked {checked} snapshot files. Failures: {errors}.")
    return int(errors > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--zip", type=Path, help="Verify directly inside a ZIP64 distribution.")
    where.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1],
                       help="Extracted directory containing MANIFEST.sha256.")
    parser.add_argument("--prefix", help="Check one relative file or directory, such as data/2026-27.")
    args = parser.parse_args()
    if args.zip:
        with zipfile.ZipFile(args.zip) as archive:
            names = archive.namelist()
            manifest = archive.read("MANIFEST.sha256").decode("utf-8").splitlines()
            expected = {name for _, name in manifest_entries(manifest)} | {"MANIFEST.sha256"}
            if len(names) != len(set(names)) or set(names) != expected:
                raise ValueError("ZIP members differ from the release manifest")
            return verify(archive.open, manifest, args.prefix)
    root = args.root.resolve()
    manifest = (root / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines()
    return verify(lambda name: (root / name).open("rb"), manifest, args.prefix)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
        sys.exit(str(exc))

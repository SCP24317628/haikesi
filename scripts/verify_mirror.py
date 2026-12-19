"""Verify a CDN manifest and local installer before a public upload."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    args = parser.parse_args(argv)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    installer = args.installer
    if manifest.get("schema") != 1 or manifest.get("filename") != "Haikesi-Setup.exe":
        raise SystemExit("manifest schema or filename is invalid")
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise SystemExit("manifest version is invalid")
    download = manifest.get("download")
    if not isinstance(download, str) or urlsplit(download).scheme != "https":
        raise SystemExit("manifest download URL must be HTTPS")
    digest = hashlib.sha256(installer.read_bytes()).hexdigest()
    if manifest.get("size") != installer.stat().st_size or manifest.get("sha256") != digest:
        raise SystemExit("manifest does not match installer")
    print(json.dumps({"version": version, "size": installer.stat().st_size, "sha256": digest}, ensure_ascii=False))


if __name__ == "__main__":
    main()

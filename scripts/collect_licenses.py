"""Collect installed distribution notices without network access.

Run with the same Python environment used to freeze the application. Copies
license/notice files and package metadata; writes a SHA-256 inventory. Includes
build/test dependencies explicitly, so the inventory never implies that every
installed wheel is shipped in the executable.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as metadata
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = {"pyinstaller", "pyinstaller-hooks-contrib", "altgraph", "pefile", "pywin32-ctypes", "setuptools", "packaging"}
TEST = {"pytest", "iniconfig", "pluggy", "pygments"}


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def is_notice(path: str) -> bool:
    name = Path(path).name.lower()
    if Path(name).suffix in {".py", ".pyc", ".pyd", ".dll"}:
        return False
    return bool(re.search(r"licen[cs]e|copying|notice|copyright|attribution", name))


def collect(output: Path) -> dict:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    inventory = {"schema": 1, "python": sys.version, "distributions": [], "extra_files": [], "missing_notices": []}
    for dist in sorted(metadata.distributions(), key=lambda d: canonical(d.metadata.get("Name", ""))):
        name = dist.metadata.get("Name", "unknown")
        key = canonical(name)
        folder = output / "packages" / (key + "-" + dist.version)
        folder.mkdir(parents=True, exist_ok=True)
        metadata_text = dist.read_text("METADATA") or ""
        (folder / "METADATA.txt").write_text(metadata_text, encoding="utf-8")
        row = {
            "name": name, "version": dist.version,
            "role": "test" if key in TEST else "build" if key in BUILD else "runtime-or-transitive",
            "license_expression": dist.metadata.get("License-Expression"),
            "license_metadata": dist.metadata.get("License"),
            "project_urls": dist.metadata.get_all("Project-URL") or [],
            "requires": dist.metadata.get_all("Requires-Dist") or [],
            "notices": [],
        }
        for entry in dist.files or ():
            if not is_notice(str(entry)):
                continue
            source = Path(dist.locate_file(entry)).resolve()
            if not source.is_file():
                continue
            parts = [part for part in Path(str(entry)).parts if part not in {"..", ".", ""}]
            target = folder.joinpath(*parts)
            if not target.resolve().is_relative_to(folder.resolve()):
                raise ValueError("Unsafe notice path in distribution")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            row["notices"].append({"path": target.relative_to(output).as_posix(), "sha256": digest(target)})
        if not row["notices"]:
            inventory["missing_notices"].append(name)
        inventory["distributions"].append(row)

    extras = [
        (Path(sys.base_prefix) / "LICENSE.txt", "Python/LICENSE.txt"),
        (ROOT / "haikesi/vision/LICENSE-AramHex.txt", "AramHex/LICENSE.txt"),
        (ROOT / "haikesi/vision/NOTICE.md", "AramHex/MODIFICATIONS.md"),
    ]
    for source, relative in extras:
        if not source.is_file():
            inventory["missing_notices"].append(relative)
            continue
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        inventory["extra_files"].append({"path": relative, "sha256": digest(target)})

    models = []
    expected = {
        "PP-OCRv6_det_small.onnx": "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f",
        "PP-OCRv6_rec_small.onnx": "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884",
        "ch_ppocr_mobile_v2.0_cls_mobile.onnx": "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c",
    }
    # Keep the authoritative model notice/registry alongside source identities.
    try:
        rapid = metadata.distribution("rapidocr")
        registry = Path(rapid.locate_file("rapidocr/default_models.yaml"))
        target = output / "models" / "rapidocr-default_models.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(registry, target)
    except (metadata.PackageNotFoundError, OSError):
        inventory["missing_notices"].append("rapidocr/default_models.yaml")
    for model in sorted((ROOT / "resources/models").glob("*.onnx")):
        sha = digest(model)
        models.append({"file": model.name, "sha256": sha, "bytes": model.stat().st_size,
                       "license": "Apache-2.0", "unmodified": True,
                       "matches_release_record": sha == expected.get(model.name)})
    inventory["models"] = models
    supplemental = output / "supplemental"
    inventory["supplemental_files"] = [
        {"path": file.relative_to(output).as_posix(), "sha256": digest(file)}
        for file in sorted(supplemental.rglob("*")) if file.is_file()
    ] if supplemental.is_dir() else []
    if (supplemental / "FlatBuffers-LICENSE.txt").is_file():
        inventory["missing_notices"] = [name for name in inventory["missing_notices"] if name != "flatbuffers"]
    (output / "inventory.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8")
    return inventory


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/licenses")
    args = parser.parse_args()
    result = collect(args.output)
    print(json.dumps({"packages": len(result["distributions"]), "models": len(result["models"]),
                      "missing_notices": result["missing_notices"]}, ensure_ascii=True))
    if any(not model["matches_release_record"] for model in result["models"]):
        raise SystemExit("OCR model hash does not match the frozen licensing source record")

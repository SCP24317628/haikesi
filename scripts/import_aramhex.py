"""Reproduce the pinned, non-commercial AramHex data subset for this beta."""
import hashlib
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import requests

URL = "https://raw.githubusercontent.com/czgreat/aramhex-data/data-v27/"
SOURCE = "https://github.com/czgreat/aramhex-data/tree/data-v27"
OUT = Path(__file__).resolve().parents[1] / "resources" / "aramhex"
MANIFEST = "1d97c6dff1e0259e04d69b6df2d66ad3ee07558330086f6836b76eeca14c3386"
LICENSE = "41003d4a74749c0220e33dd415042164b5a1093ed401f36277234f772d22d3d0"
FILES = ("meta.json", "hero_augments.json", "hero_augment_items.json", "augments.json")


def verified(path, checksum, size=None):
    resp = requests.get(URL + path, timeout=(5, 25))
    resp.raise_for_status()
    body = resp.content
    if (size is not None and len(body) != size) or hashlib.sha256(body).hexdigest() != checksum:
        raise ValueError(f"Checksum mismatch for {path}")
    return body


def compact(row, threshold):
    n, w = row["games"], row["wins"]
    if (type(n) is not int or type(w) is not int or not 0 <= w <= n or not n
            or row["low_sample"] is not (n < threshold)
            or abs(row.get("win_rate", w/n) - w/n) > 0.00000051):
        raise ValueError("Invalid game counts or rate")
    return [n, w]


def build(manifest, data):
    m = data["meta.json"]
    if (manifest["seq"] != 27 or m["mode"] != "normal" or m["patch"] != manifest["patch"]
            or m["window"] != manifest["window"] or m["license"] != "CC BY-NC 4.0"):
        raise ValueError("Unexpected mode, patch, window or license")
    limit = m["low_sample_threshold"]
    source = data["hero_augments.json"]
    items = data["hero_augment_items.json"]
    definitions = data["augments.json"]
    if len(source) != m["heroes"] or set(items) != set(source):
        raise ValueError("Incomplete data")
    stats, builds = {}, {}
    for h, rows in source.items():
        if not h.isdecimal() or not rows or set(rows) - definitions.keys():
            raise ValueError("Unrecognized hero or augment")
        stats[h] = {aid: compact(row, limit) for aid, row in rows.items()}
        builds[h] = []
        for r in items[h]["3081"]["items"]:
            if not r["item"].isdecimal() or not r["name"]:
                raise ValueError("Invalid first item")
            builds[h].append([*compact(r, limit), r["item"], r["name"],
                              "" if r["style"] == "不拆" else r["style"]])
    destiny = m["components"]["destiny"]
    meta = dict(patch=m["patch"], seq=manifest["seq"], stat_date=m["snapshot_at"][:10],
                mode=m["mode"], matches=m["matches"]["valid"], low_sample_threshold=limit,
                source_url=SOURCE, license=m["license"], window=m["window"],
                pooled=destiny["pooled"], excluded=destiny["excluded_heroes"],
                source_hashes={f: manifest["files"][f]["sha256"] for f in FILES})
    return dict(meta=meta, stats=stats, builds=builds,
                names={aid: r["name"] for aid, r in definitions.items()})


def main():
    manifest = json.loads(verified("latest.json", MANIFEST))

    def fetch(filename):
        entry = manifest["files"][filename]
        return json.loads(verified(manifest["path"] + "/" + filename, entry["sha256"], entry["size"]))

    with ThreadPoolExecutor(max_workers=4) as pool:
        data = dict(zip(FILES, pool.map(fetch, FILES)))
    license_text = verified("LICENSE", LICENSE)
    snapshot = build(manifest, data)
    body = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()
    OUT.mkdir(exist_ok=True, parents=True)
    (OUT / "LICENSE.txt").write_bytes(license_text)
    tmp = OUT / "snapshot.tmp"
    tmp.write_bytes(body)
    tmp.replace(OUT / "snapshot.json")
    print(len(snapshot["stats"]), sum(map(len, snapshot["stats"].values())),
          sum(map(len, snapshot["builds"].values())), hashlib.sha256(body).hexdigest())


if __name__ == "__main__":
    main()

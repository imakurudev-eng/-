"""Build lossless per-venue lookups in the Pages staging tree only."""

import gzip
import hashlib
import json
import sys
from pathlib import Path


SOURCE_NAMES = ("local_affinity.json", "local_course_counts.json")
BUNDLE_NAMES = ("boatrace_data.json", "racer_features.json", "model_params.json", "model_eval.json", "eval_history.json")


def history_receipt(data):
    return hashlib.sha256(b"".join(hashlib.sha256((data / name).read_bytes()).digest()
                                   for name in SOURCE_NAMES)).hexdigest()


def stage(root):
    data = root / "data"
    base = json.loads((data / "boatrace_data.json").read_bytes())
    affinity = json.loads((data / "local_affinity.json").read_bytes())
    courses = json.loads((data / "local_course_counts.json").read_bytes())
    day = base["meta"].get("features_as_of") or base["meta"]["model_as_of"]
    if affinity.pop("_as_of") != day or courses["as_of"] != day:
        raise ValueError("Local history dates are inconsistent")

    by_venue = {
        s["jcd"]: {"jcd": s["jcd"], "as_of": day, "affinity": {}, "courses": {}}
        for s in base["stadiums"]
    }
    for name, records in (("affinity", affinity), ("courses", courses["counts"])):
        for reg, venues in records.items():
            if reg.startswith("_"):
                continue
            for jcd, value in venues.items():
                by_venue[jcd][name][reg] = value

    receipt = history_receipt(data)
    output = data / "venues"
    output.mkdir(exist_ok=True)
    ids = []
    for jcd, payload in sorted(by_venue.items()):
        raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        if len(gzip.compress(raw, mtime=0)) >= 500 * 1024:
            raise ValueError(f"Venue {jcd} exceeds the JSON budget")
        tag = hashlib.sha256(raw).hexdigest()[:16]
        ids.append(f"{jcd}-{tag}")
        (output / f"{ids[-1]}.json").write_bytes(raw)
    page = root / "index.html"
    mark = 'name="venue-files" content=""'
    html = page.read_text()
    if html.count(mark) != 1:
        raise ValueError("Expected one venue manifest")
    bundle = hashlib.sha256()
    assets = {}
    for name in BUNDLE_NAMES:
        assets[name] = (data / name).read_bytes()
        bundle.update(hashlib.sha256(assets[name]).digest())
    tag = bundle.hexdigest()[:16]
    generation = data / "generation" / tag
    generation.mkdir(parents=True, exist_ok=True)
    for name, raw in assets.items():
        (generation / name).write_bytes(raw)
    html = html.replace(mark, f'name="venue-files" content="{" ".join(ids)}"')
    html = html.replace('name="boat-data-generation" content=""', f'name="boat-data-generation" content="{tag}"')
    html = html.replace('./data/boatrace_data.json', f'./data/generation/{tag}/boatrace_data.json')
    html = html.replace('</head>', f'<meta name="boat-history-receipt" content="{receipt}" />\n</head>')
    page.write_text(html)
    for name in SOURCE_NAMES:
        (data / name).unlink()



if __name__ == "__main__":
    stage(Path(sys.argv[1]) / "boatrace")

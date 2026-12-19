"""Build lossless per-venue lookups in the Pages staging tree only."""

import gzip
import hashlib
import json
import sys
from pathlib import Path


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
    page.write_text(html.replace(mark, f'name="venue-files" content="{" ".join(ids)}"'))


if __name__ == "__main__":
    stage(Path(sys.argv[1]) / "boatrace")

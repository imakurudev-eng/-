"""Build lossless per-venue lookups in the Pages staging tree only."""

import gzip
import hashlib
import json
import sys
from pathlib import Path


SOURCE_NAMES = ("local_affinity.json", "local_course_counts.json")
BUNDLE_NAMES = ("boatrace_data.json", "racer_features.json", "model_params.json", "refine_params.json", "rough_water.json",
                "form_state.json", "long_forecast.json",
                "model_eval.json", "eval_history.json")
RATING_STATE = ("ratings", "motors", "motor_last_days")  # of racer_features.json, read by the page from model v7 on


def history_receipt(data):
    return hashlib.sha256(b"".join(hashlib.sha256((data / name).read_bytes()).digest()
                                   for name in SOURCE_NAMES)).hexdigest()


# race_records.py and shadow/capture.py record a forecast only while these are served byte for byte as in the repository.
COMPARED = {"race-model.mjs", "ratings.mjs", "refine.mjs"}


def without_comments(code):
    """A script without the lines that hold only a // comment: the published copy need not carry them."""
    return "".join(line for line in code.splitlines(keepends=True) if not line.lstrip().startswith("//"))


def stage(root):
    data = root / "data"
    base = json.loads((data / "boatrace_data.json").read_bytes())
    affinity = json.loads((data / "local_affinity.json").read_bytes())
    courses = json.loads((data / "local_course_counts.json").read_bytes())
    day = base["meta"].get("features_as_of") or base["meta"]["model_as_of"]
    if affinity.pop("_as_of") != day or courses["as_of"] != day:
        raise ValueError("Local history dates are inconsistent")

    today_path = data / "today_races.json"
    today_raw = today_path.read_bytes() if today_path.exists() else b""
    today_obj = json.loads(today_raw) if today_raw else {}
    venues_today = today_obj.get("venues") or {}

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
    # The daily form of a race of today comes with its venue. The page loads the whole form_state.json for any other race.
    form = json.loads((data / "form_state.json").read_bytes())
    for jcd, races in venues_today.items():
        ids = {str(b[1]) for race in races for b in race[3]}
        by_venue[jcd]["form"] = {
            name: {key: v for key, v in table.items() if (key in ids if name in ("racers", "meets") else key[:2] == jcd)}
            if isinstance(table, dict) else table for name, table in form.items()
        }
    long = json.loads((data / "long_forecast.json").read_bytes())
    if long["date"] == today_obj.get("date"):
        for jcd, races in long["venues"].items():
            by_venue[jcd]["long"] = {**long, "venues": {jcd: races}}

    receipt = history_receipt(data)
    output = data / "venues"
    output.mkdir(exist_ok=True)
    ids = []
    for jcd, payload in sorted(by_venue.items()):
        raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        if len(gzip.compress(raw, mtime=0)) >= 300 * 1024:
            raise ValueError(f"Venue {jcd} exceeds the 300 KiB JSON budget")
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
    if today_raw:
        bundle.update(hashlib.sha256(today_raw).digest())
    tag = bundle.hexdigest()[:16]
    generation = data / "generation" / tag
    generation.mkdir(parents=True, exist_ok=True)
    for name, raw in assets.items():
        (generation / name).write_bytes(raw)

    active_date = ""
    if today_raw:
        active_date = str(today_obj.get("date") or "")
        today_ids = sorted({
            int(b[1]) for races in venues_today.values() for r in races for b in r[3]
        })
        quick_ids = {4320, 4238, 4418, 3941, 4502, 4571, 4926, 3415}
        keep_ids = set(today_ids) | quick_ids
        keep_strs = {str(i) for i in keep_ids}
        active_venues = set(venues_today.keys())
        if today_ids:
            active_base = dict(base)
            active_racers = [r for r in base["racers"] if r[0] in keep_ids]
            active_base["racers"] = active_racers or base["racers"][:1]
            active_base["meta"] = {
                **base["meta"],
                "active_only": True,
                "active_date": active_date,
                "active_ids": sorted(keep_ids),
                "form_as_of": form["as_of"],
            }
            active_base_raw = json.dumps(active_base, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(gzip.compress(active_base_raw, mtime=0)) >= 500 * 1024:
                raise ValueError("boatrace_active.json exceeds the JSON budget")
            (generation / "boatrace_active.json").write_bytes(active_base_raw)

            full_feat = json.loads(assets["racer_features.json"])
            active_feat = {}
            rated = json.loads(assets["model_params.json"])["version"] >= 7
            for k, v in full_feat.items():
                if k in RATING_STATE and not rated:
                    continue
                if k in ("racers", "recent", "tactical", "ratings") and isinstance(v, dict):
                    active_feat[k] = {rid: val for rid, val in v.items() if rid in keep_strs}
                elif k in ("motors", "motor_last_days") and isinstance(v, dict):
                    active_feat[k] = {mk: val for mk, val in v.items() if mk.split("-", 1)[0] in active_venues}
                else:
                    active_feat[k] = v
            active_feat_raw = json.dumps(active_feat, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if len(gzip.compress(active_feat_raw, mtime=0)) >= 500 * 1024:
                raise ValueError("racer_features_active.json exceeds the JSON budget")
            (generation / "racer_features_active.json").write_bytes(active_feat_raw)
        else:
            active_date = ""

    html = html.replace(mark, f'name="venue-files" content="{" ".join(ids)}"')
    html = html.replace('name="boat-data-generation" content=""', f'name="boat-data-generation" content="{tag}"')
    if active_date:
        html = html.replace('name="boat-active-roster" content=""', f'name="boat-active-roster" content="{active_date}"')
        html = html.replace('./data/boatrace_data.json', f'./data/generation/{tag}/boatrace_active.json')
    else:
        html = html.replace('./data/boatrace_data.json', f'./data/generation/{tag}/boatrace_data.json')
    html = html.replace('</head>', f'<meta name="boat-history-receipt" content="{receipt}" />\n</head>')
    page.write_text(html)
    for name in SOURCE_NAMES:
        (data / name).unlink()
    for script in (*root.glob("*.js"), *root.glob("*.mjs")):
        if script.name not in COMPARED:
            script.write_text(without_comments(script.read_text()))

if __name__ == "__main__":
    stage(Path(sys.argv[1]) / "boatrace")

"""Record paired, prospective predictions from an already published version."""

import argparse
import hashlib
import itertools
import json
import math
import sqlite3
import subprocess
import sys
import urllib.request
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from race_snapshots import observations
from train_models import meet_grade

JST = timezone(timedelta(hours=9))
PINS = {
    "boatrace": (
        "fe767165cd7c551d73afcb10fed9ee61fa16830650aaa963f7167cfa399b7e50",
        "f03079ced9192a4526b0af95a7afdfd5b47c5ebe4ba84113099cdf02348abf21",
    ),
    "jra": (
        "71c66d7bf40c8b49e8269a9d1b2e83c648890e73d42336ac6eb3a296aac69d32",
        "1c94abcdacc0142de54f7e95c7860ebf9e56d0c54f66a0f305d4f839dc41dc8b",
    ),
}


def encode(x):
    return json.dumps(
        x, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def stamp(t):
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def parsed(s):
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError("Unzoned timestamp")
    return t.astimezone(UTC)


def check_pages(app, *, v7=False):
    files = ["data/model_params.json", "race-model.mjs", "data/today_races.json"]
    if app == "boatrace":
        files += [
            "data/" + n + ".json"
            for n in (
                "boatrace_data",
                "local_affinity",
                "local_course_counts",
                "racer_features",
            )
        ]
        if v7:
            files.append("ratings.mjs")
    hashes = {}
    partitioned = False
    if app == "boatrace":
        sys.path.insert(0, str(ROOT / "scripts"))
        from stage_venues import SOURCE_NAMES, history_receipt
        receipt = history_receipt(ROOT / app / "data")
        page = f"https://imakurudev-eng.github.io/-/{app}/index.html?v={receipt[:16]}"
        with urllib.request.urlopen(page, timeout=15) as res:
            partitioned = f'name="boat-history-receipt" content="{receipt}"'.encode() in res.read()
    for name in files:
        if app == "boatrace" and name == "race-model.mjs" and not v7:
            path = "frozen/race-model-v6.mjs"
        elif app == "jra" and name == "race-model.mjs":
            path = "frozen/race-model-v3.mjs"
        else:
            path = name
        raw = (ROOT / app / path).read_bytes()
        if partitioned and name in ("data/local_affinity.json", "data/local_course_counts.json"):
            hashes[name] = digest(raw)
            continue
        url = f"https://imakurudev-eng.github.io/-/{app}/{path}"
        with urllib.request.urlopen(url, timeout=15) as res:
            if res.url != url or res.read(len(raw) + 1) != raw:
                raise RuntimeError(f"Pages version mismatch: {name}")
        hashes[name] = digest(raw)
    if not v7 and tuple(hashes[x] for x in files[:2]) != PINS[app]:
        raise RuntimeError("Frozen model or inference code changed")
    return hashes


def ratings(db, day):
    # Exclude the entire target day, including earlier meetings and races.
    rows = db.execute(
        """SELECT r.race_date,r.race_id,e.horse_id,coalesce(e.finish,99)
        FROM races r JOIN entries e USING(race_id)
        WHERE r.race_date < ? AND r.surface IN ('芝','ダート')
        AND (e.finish IS NOT NULL OR e.finish_status IN ('中止','失格'))
        ORDER BY r.race_date,r.race_id,e.umaban""",
        (day,),
    )
    z = defaultdict(float)
    counts = defaultdict(int)
    for _, batch in itertools.groupby(rows, lambda x: x[0]):
        updates = []
        for _, race in itertools.groupby(batch, lambda x: x[1]):
            field = [(i, f) for _, _, i, f in race]
            if len(field) < 5 or not all(i for i, _ in field):
                continue
            for i, f in field:
                residual = sum(
                    (f < g) + 0.5 * (f == g) - 1 / (1 + math.exp(z[j] - z[i]))
                    for j, g in field
                    if j != i
                )
                updates.append(
                    (
                        i,
                        0.8
                        * residual
                        / (len(field) - 1)
                        / math.sqrt(1 + counts[i] / 5),
                    )
                )
        for i, u in updates:
            z[i] += u
            counts[i] += 1
    return z


def event(day, venue, number, clock, ids, fetched, deadline, minutes):
    scheduled = datetime.fromisoformat(day + "T" + clock + "+09:00")
    return {
        "day": day,
        "venue": venue,
        "number": number,
        "clock": clock,
        "ids": ids,
        "cutoff": stamp(scheduled - timedelta(minutes=minutes)),
        "fetched": fetched,
        "deadline": deadline or "",
    }


def boat_cards(data, day):
    def read(name):
        return json.loads((ROOT / "boatrace/data" / f"{name}.json").read_bytes())

    base = read("boatrace_data")
    dates = [
        base["meta"]["to"],
        read("racer_features")["as_of"],
        read("local_course_counts")["as_of"],
        read("local_affinity")["_as_of"],
    ]
    if data["date"] != day or max(dates) >= day:
        return
    gender = {r[0]: r[5] for r in base["racers"]}
    for v, races in data["venues"].items():
        for no, clock, title, entries, *extra in races:
            if not clock or [e[0] for e in entries] != list(range(1, 7)):
                continue
            ids = [e[1] for e in entries]
            if len(set(ids)) != 6:
                continue
            dl = stamp(datetime.fromisoformat(day + "T" + clock + "+09:00"))
            r = event(day, v, no, clock, ids, data["fetched_at"], dl, 10)
            r.update(
                entries=entries,
                header=extra[0] if extra else data.get("headers", {}).get(v, {}).get(str(no), ""),
                grade=meet_grade(title, [gender.get(i) for i in ids]),
                source=f"https://www1.mbrace.or.jp/od2/B/{day[:7].replace('-', '')}/b{day[2:].replace('-', '')}.lzh",
            )
            yield r


def jra_cards(data, day, db):
    snapshots = observations(db, "jra_denma", day, day)
    if day not in data.get("days", {}):
        return
    z = ratings(db, day)
    for v, races in data["days"].get(day, {}).items():
        for card in races:
            if (
                card.get("result")
                or card.get("scratched")
                or card["surf"] not in ("芝", "ダート")
                or not card["time"]
                or not card.get("biases")
            ):
                continue
            field = card["horses"]
            ids = [[h["u"], h["hid"]] for h in field]
            if not 5 <= len(ids) <= 18 or not all(
                h.get("snap") and h["hid"] for h in field
            ):
                continue
            if len({i for _, i in ids}) != len(ids):
                continue
            no = card["rno"]
            keys = [
                "u",
                "w",
                "hid",
                "jid",
                "tid",
                "sex",
                "age",
                "wt",
                "alw",
                "blk",
                "st",
                "hw",
                "hwd",
                "sire",
                "dsire",
            ]
            entries = [[h.get(k) for k in keys] for h in field]
            for ft, dl, obj in snapshots.get((day, v, no), []):
                if (
                    obj["rid"] != card["rid"]
                    or obj["entries"] != entries
                    or obj.get("scratched")
                ):
                    continue
                if obj["context"] != [
                    card[k] for k in ("surf", "dist", "grade", "dir", "prize", "wtc")
                ]:
                    continue
                if (obj["cond"] or "良") != card["cond"]:
                    continue
                if obj.get("scheduled") and obj["scheduled"] != card["time"]:
                    continue
                if not (
                    obj.get("body_sha256")
                    and obj.get("scheduled")
                    and obj.get("history_before")
                    and obj["history_before"] <= day
                ):
                    dl = None
                r = event(day, v, no, card["time"], ids, ft, dl, 15)
                keep = ["surf", "dist", "grade", "cond", "prize", "wtc", "biases"]
                safe = {k: card[k] for k in keep}
                safe["horses"] = [{k: h.get(k) for k in keys + ["snap"]} for h in field]
                r.update(
                    card=safe,
                    z=[z[i] for _, i in ids],
                    source=card["dcn"],
                    source_sha=digest(encode(obj)),
                    body_sha=obj.get("body_sha256"),
                    history_before=obj.get("history_before"),
                    rid=card["rid"],
                    weights=sum(340 <= (h["hw"] or 0) <= 640 for h in field),
                )
                yield r
                break


def eligible(r, recorded):
    cutoff = parsed(r["cutoff"])
    return parsed(r["fetched"]) <= recorded <= cutoff and (
        not r["deadline"] or cutoff < parsed(r["deadline"])
    )


def predict(app, cards, *, candidate=None):
    result = subprocess.run(
        ["node", HERE / "predict.mjs"],
        cwd=ROOT,
        input=encode({"app": app, "races": cards, "candidate": candidate}),
        stdout=subprocess.PIPE,
        check=True,
    )
    return json.loads(result.stdout)


def conditional_records(app, cards, pairs):
    # Keep the original B1/J1 timestamps and pair hashes independent of this run.
    from trifecta.verify import CANDIDATES, verify

    batch = [
        [CANDIDATES[app], len(r["ids"]), p["mode"], p["pre"]]
        for r, p in zip(cards, pairs, strict=True)
        if p
    ]
    results = iter(verify(batch))
    at = datetime.now(UTC)
    records = []
    for r, p in zip(cards, pairs, strict=True):
        proof = next(results) if p else None
        if proof and eligible(r, at):
            records.append({**proof, "at": stamp(at)})
        else:
            records.append(None)
    return records


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("app", choices=PINS)
    ap.add_argument("--db", type=Path, default=ROOT / ".work/jra_history.sqlite")
    ap.add_argument("--v7", action="store_true", help="Capture the pinned BOATRATE v7 prospective cohort")
    ap.add_argument("--out", type=Path, default=ROOT / ".work/shadow")
    args = ap.parse_args()
    app = args.app
    day = datetime.now(JST).date().isoformat()
    if args.v7:
        if app != "boatrace":
            ap.error("--v7 requires boatrace")
        from v7_protocol import capture_v7
        capture_v7(day, args.out)
        return
    data = json.loads((ROOT / app / "data/today_races.json").read_bytes())
    if app == "jra":
        with sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True) as db:
            cards = list(jra_cards(data, day, db))
    else:
        cards = list(boat_cards(data, day))
    cards = [r for r in cards if eligible(r, datetime.now(UTC))]
    if not cards:
        print("No matched cards before cutoff")
        return
    if (
        digest((HERE / "b1.json").read_bytes())
        != "edb538c5ae350ff72625e265077b0e0968b6a05eaa19908797a4bdd29faa915f"
    ):
        raise ValueError("Changed B1 ratios")
    hashes = check_pages(app)
    seen = datetime.now(UTC)
    rev, committed = subprocess.check_output(
        ["git", "show", "-s", "--format=%H %cI", "HEAD"], cwd=ROOT, text=True
    ).split()
    if parsed(committed) > seen:
        raise ValueError("Future commit")
    pairs = predict(app, [dict(card, frozen_grade=True) for card in cards] if app == "boatrace" else cards)
    now = datetime.now(UTC)
    kept = strict = extra = 0
    try:
        proofs = conditional_records(app, cards, pairs)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"::warning::Conditional forecasts unavailable: {exc}")
        proofs = [None] * len(cards)
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / f"{day}-{app}.jsonl"
    with path.open("ab") as f:
        for r, p, proof in zip(cards, pairs, proofs, strict=True):
            if (
                not p
                or not eligible(r, now)
                or parsed(r["fetched"]) > parsed(committed)
            ):
                continue
            n = len(r["ids"])
            if any(
                len(q) != n * (n - 1) * (n - 2) or min(q) < 0 or abs(sum(q) - 1) > 1e-10
                for q in [p["pre"], p["alt"]]
            ):
                raise ValueError("Invalid distribution")
            record = {
                "app": app,
                "sha": rev,
                "committed": committed,
                "pages": stamp(seen),
                "predicted": stamp(now),
                "files": hashes,
                "input_sha": digest(encode(r)),
                "pair_sha": digest(encode(p)),
                "b1": digest((HERE / "b1.json").read_bytes()),
                "pair": p,
                "race": {k: v for k, v in r.items() if k not in ("card", "entries")},
            }
            if proof:
                record["conditional"] = proof
                extra += 1
            record["record_sha"] = digest(encode(record))
            f.write(encode(record) + b"\n")
            kept += 1
            strict += bool(r["deadline"])
    print(f"{app}: {extra} additional conditional forecasts")
    print(
        f"{app}: {kept} pairs, {strict} with explicit deadline, {kept - strict} reference only"
    )


if __name__ == "__main__":
    main()

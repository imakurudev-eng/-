"""Refresh the existing Pages data contract and publish compact model sidecars."""
import argparse
import gzip
import json
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from fetch_results_and_programs import connect
from official import today, write_json
from ratings_state import DisentangledRatingTracker, venue_programs
from train_models import FanHistory, History, ZERO, joined_race, season

TARGETS = ("win", "top2", "top3")
WIND = ("0-1m(無〜微風)", "2-3m(弱風)", "4-5m(中風)", "6m+(強風)")
WAVE = ("0-2cm(静水面)", "3-5cm(やや波)", "6cm+(高波・難水面)")
EXH = ("1位(一番時計)", "僅差(+0.01~0.03)", "それ以外")
ST = ("トップST", "好ST(+0.01~0.03)", "出遅れ(+0.04以上)")


def pct(value, count):
    return round(100 * value / count, 2) if count else 0


def entry_stats(row, key="n"):
    n, w, t2, t3 = row
    return {key: n, "win_pct": pct(w, n), "top2_pct": pct(t2, n), "top3_pct": pct(t3, n)}


def add(row, place):
    row[0] += 1
    if isinstance(place, int):
        for i in range(1, 4):
            row[i] += place <= i


def average(points):
    return round(sum(points) / len(points), 4) if points else 0


class Aggregates:
    def __init__(self):
        self.national = defaultdict(lambda: [0] * 4)
        self.winds = defaultdict(lambda: [0] * 4)
        self.waves = defaultdict(lambda: [0] * 4)
        self.exhibition = defaultdict(lambda: [0] * 4)
        self.starts = defaultdict(lambda: [0] * 4)
        self.grades = defaultdict(lambda: [0] * 4)
        self.payouts = defaultdict(list)
        self.combos = defaultdict(list)
        self.popularity = Counter()
        self.wak = Counter()
        self.fouls = Counter()
        self.methods = defaultdict(Counter)
        self.valid = 0

    def add(self, jcd, result, program):
        boats = [b for b in result["boats"] if b[3] is not None]
        if sum(b[2] == 1 for b in boats) != 1:
            return
        self.valid += 1
        st = [b[5] for b in boats if b[5] is not None and 0 <= b[5] <= 1]
        times = [b[4] for b in boats if b[4] is not None]
        grades = {b[1]: b[3] for b in program["boats"]} if program else {}
        wind, wave = map(int, result["conditions"][-2:]) if result.get("conditions") else (None, None)
        if wind is not None:
            self.winds[jcd, "raw"][0] += wind
            self.winds[jcd, "raw"][1] += 1
            self.waves[jcd, "raw"][0] += wave
            self.waves[jcd, "raw"][1] += 1
        payment = result["payouts"].get("3連単", [])
        if len(payment) >= 2 and payment[1].isdigit():
            number = int(payment[1])
            self.payouts[jcd].append(number)
            self.combos[payment[0]].append(number)
            self.popularity[jcd] += len(payment) > 3 and payment[3] == "1"
        for frame, reg, place, course, time, start in boats:
            add(self.national[course], place)
            self.wak[course] += frame == course
            self.fouls[course] += isinstance(place, str) and place.startswith("F")
            if place == 1 and result.get("method"):
                self.methods[course][result["method"]] += 1
            if wind is not None:
                add(self.winds[WIND[min(3, wind // 2)], course], place)
                add(self.waves[WAVE[min(2, wave // 3)], course], place)
            if start is not None and 0 <= start <= 1:
                delta = round(start - min(st), 2)
                add(self.starts[ST[0 if delta == 0 else 1 if delta < .04 else 2], course], place)
            if time is not None:
                delta = round(time - min(times), 2)
                add(self.exhibition[EXH[0 if delta == 0 else 1 if delta < .04 else 2], course], place)
            if reg in grades:
                add(self.grades[grades[reg], course], place)

    def apply(self, data):
        base = {}
        for course, row in sorted(self.national.items()):
            n, w, t2, t3 = row
            data["nat"][str(course)] = dict(entry_stats(row), second_pct=pct(t2-w, n), third_pct=pct(t3-t2, n),
                                           wakunari_pct=pct(self.wak[course], n), f_pct=pct(self.fouls[course], n),
                                           kimarite_pct={k: pct(v, w) for k, v in self.methods[course].items()})
            base[str(course)] = {k: round(v/n, 6) for k, v in zip(TARGETS, row[1:])}
        if len(base) != 6:
            raise RuntimeError("Aggregate omitted a course")
        data["params"]["nat_baseline"] = base
        data["wind"] = {k: [pct(self.winds[k, c][1], self.winds[k, c][0]) for c in range(1, 7)] for k in WIND}
        data["wave"] = {k: [pct(self.waves[k, c][1], self.waves[k, c][0]) for c in range(1, 7)] for k in WAVE}
        for key, source, groups in (("exh", self.exhibition, EXH), ("st_impact", self.starts, ST),
                                    ("racer_grades", self.grades, ("A1", "A2", "B1", "B2"))):
            if key == "racer_grades":
                data[key] = {g: {str(c): entry_stats(source[g, c], "entries") for c in range(1, 7)} for g in groups}
            else:
                data[key] = {str(c): {g: entry_stats(source[g, c]) for g in groups} for c in range(1, 7)}
        data["top_combos"] = [{"combo": c, "cnt": len(points), "pct": pct(len(points), self.valid),
                               "avg_pay": round(average(points))} for c, points in
                              sorted(self.combos.items(), key=lambda x: (-len(x[1]), x[0]))[:15]]
        all_pay = [p for points in self.payouts.values() for p in points]
        data["payout"] = {"n": len(all_pay), "mean": round(average(all_pay)),
                          "manshu_pct": pct(sum(p >= 10000 for p in all_pay), len(all_pay))}


def racer_rows(fan, history, day):
    eligible = [(period, rows) for period, rows in fan.periods if rows[0][11] <= day.isoformat()]
    period, active = eligible[-1]
    output = []
    model_features = {}
    recent_features = {}
    tactical_features = {}
    day_ord = day.toordinal()
    for reg, name, kana, branch, grade, gender, age, ability, _, st, *_ in active:
        courses, features = [], []
        for c in range(1, 7):
            (window, wr, _), _, _, counts = fan.racer(reg, c, day.isoformat())
            six, year, three = counts
            courses.append([*window[2], year[1], year[0], year[2], year[3], six[1], six[0], three[1], three[0]])
            features.append(window[:2])
        methods = history.methods[reg]
        n, escape, sashi, sweep = methods[0]
        entries = [history.entry.get((reg, frame), ZERO) for frame in range(4, 7)]
        outer = sum(row[0] for row in entries)
        forward = sum(row[3] for row in entries)
        advance = [pct(escape, n), pct(sashi, n), pct(sweep, n), pct(methods[1][1], methods[1][0]), pct(forward, outer)]
        details = [pct(m[k], m[0]) for m in methods[2:4] for k in (1, 2)]
        change = [round(r[1] / (r[0] + 24), 4) for r in (history.entry.get((reg, f), ZERO) for f in range(1, 7))]
        output.append([reg, name, kana, branch, grade, gender, age, ability, round(wr, 3), round(wr, 3),
                       st, courses, advance, None, details, change])
        model_features[reg] = features
        recent_features[reg] = history.recent_stats(reg, day_ord)
        tactical_features[reg] = history.tactical(reg)
    output.sort(key=lambda row: (-row[8], row[0]))
    return period, output, model_features, recent_features, tactical_features


def local_rows(history, active):
    output = defaultdict(dict)
    direct_output = defaultdict(dict)
    for (reg, jcd), values in sorted(history.local.items()):
        if reg not in active:
            continue
        n = values[0]
        direct = [history.direct.get((reg, jcd, c), ZERO) for c in range(1, 7)]
        residual = [round(x / (n + 32), 5) for x in values[5:]]
        output[reg][jcd] = [*values[:4], round(values[4] / n, 3), *residual]
        direct_output[reg][jcd] = direct
    return output, direct_output


def rate_columns(rows):
    return [[pct(row[i], row[0]) for row in rows] for i in range(1, 4)]


def venues(db, data, history, aggregates):
    official = dict(db.execute("SELECT jcd,payload FROM stadium"))
    for stadium in data["stadiums"]:
        jcd = stadium["jcd"]
        current = json.loads(official[jcd])
        counts = [history.venue.get((jcd, c), ZERO) for c in range(1, 7)]
        official_recent = list(zip(*(row[:3] for row in current["recent"])))
        for suffix, values, last in zip(("w", "2", "3"), rate_columns(counts), range(1, 4)):
            stadium["an_" + suffix] = values
            stadium["r3_" + suffix] = [round(sum(row[:last]), 2) for row in zip(*official_recent)]
        stadium["seas"] = {k: [row[0] for row in v] for k, v in current.items() if k != "recent"}
        stadium["history"] = counts
        stadium["season_history"] = {k: [history.season.get((jcd, k, c), ZERO) for c in range(1, 7)]
                                     for k in stadium["seas"]}
        wind, wave = history.weather_values(jcd)
        stadium.update(wind=wind, wave=wave, weather_proxy=history.weather_proxy(jcd), avg3t=round(average(aggregates.payouts[jcd])),
                       manshu=pct(sum(p >= 10000 for p in aggregates.payouts[jcd]), len(aggregates.payouts[jcd])),
                       pop1=pct(aggregates.popularity[jcd], len(aggregates.payouts[jcd])))
        rows = current["recent"]
        stadium["km"] = [rows[0][6], rows[1][8], rows[1][7], rows[2][7], rows[2][9], rows[3][7], rows[3][9]]


def ranking(racers, local, stadiums, history):
    groups = defaultdict(list)
    names = {s["jcd"]: s["name"] for s in stadiums}
    for r in racers:
        reg, name, _, branch, grade, gender, _, ability, wr, _, st, courses, adv, *_ = r
        profile = dict(reg_no=reg, name=name, grade=grade, branch=branch, gender=gender)
        if sum(c[6] for c in courses) >= 15:
            stats = [sum(c[i] for c in courses) for i in (6, 5, 7, 8)]
            info = dict(profile, win_rate=wr, avg_st=st, ability=ability, **entry_stats(stats, "starts"))
            groups["overall"].append(info)
            if gender == "F":
                groups["women"].append(info)
        for i, c in enumerate(courses, 1):
            if c[6] >= 15:
                groups[f"c{i}"].append(dict(profile, avg_st=c[4], **entry_stats([c[6], c[5], c[7], c[8]], "entries")))
        m = history.methods[reg][1]
        if m[0] >= 15:
            row = dict(profile, nigashi_pct=adv[3], sashi_pct=pct(m[2], m[0]), makuri_pct=pct(m[3], m[0]), c2_n=m[0])
            groups["nigashi_high"].append(row)
            groups["nigashi_low"].append(row)
        n = sum(history.entry.get((reg, frame), ZERO)[0] for frame in range(4, 7))
        if n >= 15:
            groups["maezuke"].append(dict(profile, outer_n=n, maezuke_pct=adv[4]))
        for jcd, values in local.get(reg, {}).items():
            n, w, _, t3 = values[:4]
            if n >= 20 and values[5] > 0:
                obs = pct(w, n)
                diff = round(values[5] * 100, 2)
                groups["local_kings"].append(dict(profile, stadium=names[jcd], obs_win_pct=obs,
                                                    exp_win_pct=round(obs - diff, 2), diff_pt=diff,
                                                    top3_pct=pct(t3, n), n=n))
    keys = {"overall": "win_rate", "women": "win_rate", "nigashi_high": "nigashi_pct",
            "nigashi_low": "nigashi_pct", "maezuke": "maezuke_pct", "local_kings": "diff_pt"}
    return {group: sorted(rows, key=lambda r: r[keys.get(group, "win_pct")],
                          reverse=group != "nigashi_low")[:10 if group in ("overall", "women", "local_kings") else 8] for group, rows in groups.items()}


def export(db, work, output, as_of):
    data = json.loads((output / "boatrace_data.json").read_text())
    report = json.loads((work / "model_eval.json").read_text())
    promoted = report.get("promotion", {}).get("promoted", True)
    if promoted:
        model_date = report["history"][1]
    else:
        champion = json.loads((output / "model_params.json").read_text())
        previous_report = json.loads((output / "model_eval.json").read_text())
        model_date = champion["as_of"]
        if model_date != previous_report["history"][1]:
            raise ValueError("Champion coefficients and evaluation dates disagree")
    start, end = report["history"]
    y = as_of or date.fromisoformat(end) + timedelta(days=1)
    fan = FanHistory(db)
    history, statistics = History(), Aggregates()
    tracker = DisentangledRatingTracker()
    rating_exclusions = Counter()
    previous_rating_day = None
    for iso, jcd, raw, b in db.execute("""
      SELECT k.race_date,k.jcd,k.payload,b.payload FROM archive k
      LEFT JOIN archive b ON b.kind='B' AND (b.race_date,b.jcd,b.rno)=(k.race_date,k.jcd,k.rno)
      WHERE k.kind='K' ORDER BY k.race_date,k.jcd,k.rno"""):
        result = json.loads(raw)
        history.add(fan, date.fromisoformat(iso), jcd, result)
        program = json.loads(b) if b else None
        statistics.add(jcd, result, program)
        if iso < y.isoformat() and iso != previous_rating_day:
            for venue, entries_for_day in venue_programs(db, iso).items():
                tracker.begin_venue_day(venue, date.fromisoformat(iso), entries_for_day)
            previous_rating_day = iso
        if program and iso < y.isoformat():
            pair = joined_race(program, result, rating_exclusions)
            if pair:
                tracker.update(jcd, date.fromisoformat(iso), *pair)

    period, racers, model_features, recent_features, tactical_features = racer_rows(fan, history, y)
    local, direct = local_rows(history, {r[0] for r in racers})
    statistics.apply(data)
    venues(db, data, history, statistics)
    data["racers"] = racers
    data["rankings"] = ranking(racers, local, data["stadiums"], history)
    data["meta"] = {"races": statistics.valid, "entries": sum(row[0] for row in statistics.national.values()),
                    "from": start, "to": end, "active_racers": len(racers), "fan_period": period,
                    "model_as_of": model_date, "features_as_of": end, "stadiums_as_of": db.execute(
                        "SELECT value FROM state WHERE key='stadiums_as_of'").fetchone()[0]}
    write_json(output / "boatrace_data.json", data)
    write_json(output / "local_affinity.json", {"_as_of": end, **local})
    write_json(output / "local_course_counts.json", {"as_of": end, "counts": direct})
    rated_racers, rated_motors = tracker.export(y)
    rated_racers = {str(r[0]): rated_racers[str(r[0])] for r in racers if str(r[0]) in rated_racers}
    def compact(mapping):
        return {k: [round(v, 6) for v in values] for k, values in mapping.items()}
    write_json(output / "racer_features.json", {
        "ratings": compact(rated_racers), "motors": compact(rated_motors),
        **tracker.publication(y),
        "as_of": end,
        "racers": model_features,
        "recent": recent_features,
        "tactical": tactical_features,
    })
    if len(gzip.compress((output / "racer_features.json").read_bytes(), mtime=0)) >= 320 * 1024:
        raise ValueError("BOATRATE racer features with ratings exceed 320 KiB")
    if promoted:
        write_json(output / "model_params.json", json.loads((work / "model_params.json").read_text()))
        write_json(output / "model_eval.json", report)
    for name in ("boatrace_data", "local_affinity", "local_course_counts", "racer_features", "model_params", "model_eval"):
        size = len(gzip.compress((output / f"{name}.json").read_bytes(), mtime=0))
        print(f"{name}.json gzip: {size:,} bytes")
        if size > 500 * 1024:
            print(f"::warning::{name}.json exceeds the 500 KiB target")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=".work/boatrace_history.sqlite")
    parser.add_argument("--work", default=".work", type=Path)
    parser.add_argument("--output", default="boatrace/data", type=Path)
    parser.add_argument("--as-of", type=date.fromisoformat, default=today())
    args = parser.parse_args()
    export(connect(args.db), args.work, args.output, args.as_of)

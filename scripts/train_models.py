"""Walk-forward features, per-course regularized logits and a frozen 60-day test."""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from functools import lru_cache
from itertools import groupby

import numpy as np
from scipy.optimize import minimize
from scipy.special import expit
from scipy.stats import rankdata

from fetch_results_and_programs import connect
import rank_model as rank

TARGETS = ("win", "top2", "top3")
SEASONS = ("winter", "spring", "summer", "autumn")
BRANCHES = ["群馬", "埼玉", "東京", "東京", "東京", "静岡", "愛知", "愛知", "三重", "福井", "滋賀",
            "大阪", "兵庫", "徳島", "香川", "岡山", "広島", "山口", "山口", "福岡", "福岡", "福岡", "佐賀", "長崎"]
PRIOR = np.array([[.55, .73, .83], [.14, .38, .57], [.12, .33, .54],
                  [.10, .28, .47], [.065, .19, .36], [.025, .09, .23]])
FEATURES = ["intercept", "racer_6m", "racer_1y", "racer_3y", "win_rate", "ability", "course_st",
            "venue", "season", "local", "home", "entry_history",
            "sg", "g1", "women", "wind", "wave",
            "motor_absolute", "motor_relative", "motor_missing",
            "boat_absolute", "boat_relative", "boat_missing",
            "exhibition_delta", "exhibition_rank", "exhibition_missing"]
WIDTHS = (1, 17, 20, 23, len(FEATURES))
MODELS = ("baseline", "racer_venue_course", "motor", "equipment", "exhibition")
ZERO = (0, 0, 0, 0)
EMPTY = ([0, 0, 0, 0, 0.17],) * 3


def season(day):
    return SEASONS[(day.month % 12) // 3]


def meet_grade(title, genders):
    if re.search(r"\bSG\b|グランプリ|ボートレースダービー|全日本選手権|オーシャンカップ|ボートレースメモリアル|ボートレースクラシック|グランドチャンピオン|チャレンジカップ|ボートレースオールスター", title, re.I):
        return "SG"
    if re.search(r"G[ⅠI1]|開設.{0,5}周年記念|地区選手権|ヤングダービー|名人戦|マスターズチャンピオン", title, re.I):
        return "G1"
    if re.search(r"女子|レディース|オールレディース|ヴィーナス|クイーンズ", title) or genders == ["F"] * 6:
        return "women"
    return "general"


def logit(value):
    p = min(.9999, max(.0001, value))
    return math.log(p / (1 - p))


def shrunk(row, target, prior, strength):
    return (row[target + 1] + strength * prior) / (row[0] + strength)


def context(slots):
    motor = [s[2] for s in slots if s[2] is not None]
    exhibitions = [s[3] for s in slots if s[3] is not None]
    hulls = [s[4] for s in slots if s[4] is not None]
    return sum(motor) / len(motor) if motor else 35, exhibitions, sum(hulls) / len(hulls) if hulls else 35


def vector(slot, race_context, model_context, target, use_exhibition=True):
    frame, course, motor, exhibition, hull = slot
    racer, venue, seasonal, local, history, home, grade, wind, wave = model_context
    prior = PRIOR[course - 1, target]
    base = logit(prior)
    venue_p = shrunk(venue, target, prior, 180)
    season_p = shrunk(seasonal, target, venue_p, 90)
    windows, wr, ability = racer
    motor_mean, exhibitions, hull_mean = race_context
    has_exh = use_exhibition and len(exhibitions) >= 2 and exhibition is not None
    return [
        1, *[logit(shrunk(row, target, prior, 24)) - base for row in windows],
        wr - 5.45, (ability - 55) / 10 if ability > 0 else 0, (.17 - windows[2][4]) * 10,
        logit(venue_p) - base, logit(season_p) - logit(venue_p), local[target],
        home, history, grade == "SG", grade == "G1", grade == "women",
        (wind - 3) / 3, (wave - 2) / 3,
        (motor - 35) / 10 if motor is not None else 0,
        (motor - motor_mean) / 10 if motor is not None else 0, motor is None,
        (hull - 35) / 10 if hull is not None else 0,
        (hull - hull_mean) / 10 if hull is not None else 0, hull is None,
        (exhibition - min(exhibitions)) * 10 if has_exh else 0,
        sum(x < exhibition for x in exhibitions) / 5 if has_exh else 0, not has_exh,
    ]


class FanHistory:
    def __init__(self, db):
        self.racers = defaultdict(list)
        self.periods = []
        for period, items in groupby(db.execute("SELECT period,payload FROM fan ORDER BY period,reg"), lambda x: x[0]):
            self.periods.append((period, []))
            for _, payload in items:
                row = json.loads(payload)
                self.racers[row[0]].append(row)
                self.periods[-1][1].append(row)

    @lru_cache(maxsize=100_000)
    def term_totals(self, reg, course, last):
        rows = self.racers[reg][max(0, last - 7):last + 1][::-1]
        reference = date.fromisoformat(rows[0][10])
        age = [(reference - date.fromisoformat(r[10])).days for r in rows]
        windows, counts = [], []
        for half_life, count_periods in zip((183, 365, 1095), (1, 2, 6)):
            weighted = [0.] * 5
            raw = [0] * 4
            st_n = 0
            for i, r in enumerate(rows):
                n, k1, k2, k3, st = r[12][course - 1]
                weight = 2 ** (-age[i] / half_life)
                for j, value in enumerate((n, k1, k1 + k2, k1 + k2 + k3, n * st)):
                    weighted[j] += weight * value
                    if j < 4 and i < count_periods:
                        raw[j] += value
                st_n += n * weight if st > 0 else 0
            weighted[4] = round(weighted[4] / st_n, 4) if st_n else .17
            windows.append(weighted)
            counts.append(raw)
        wr = sum(r[8] for r in rows[:2]) / min(len(rows), 2)
        return windows, counts, wr, reference

    @lru_cache(maxsize=12_000)
    def racer(self, reg, course, day):
        history = self.racers[reg]
        last = next((i for i in range(len(history) - 1, -1, -1) if history[i][11] <= day), -1)
        if last < 0:
            return (EMPTY, 5.45, 0), "", "", []
        base, counts, wr, reference = self.term_totals(reg, course, last)
        elapsed = (date.fromisoformat(day) - reference).days
        weights = (2 ** (-elapsed / half_life) for half_life in (183, 365, 1095))
        windows = [[*[round(value * weight, 2) for value in row[:4]], row[4]]
                   for weight, row in zip(weights, base)]
        record = history[last]
        return (windows, wr, record[7]), record[3], record[5], counts


class History:
    def __init__(self):
        self.venue = defaultdict(lambda: [0] * 4)
        self.season = defaultdict(lambda: [0] * 4)
        self.local = defaultdict(lambda: [0] * 8)
        self.direct = defaultdict(lambda: [0] * 4)
        self.weather = defaultdict(lambda: [0] * 3)
        self.weather_latest = {}
        self.entry = defaultdict(lambda: [0, 0, 0, 0])
        self.methods = defaultdict(lambda: [[0, 0, 0, 0] for _ in range(6)])

    def weather_values(self, jcd):
        count, wind, wave = self.weather.get(jcd, (0, 0, 0))
        return (round(wind / count, 3), round(wave / count, 3)) if count else (3, 2)

    def weather_proxy(self, jcd):
        _, count, wind, wave = self.weather_latest.get(jcd, (None, 0, 0, 0))
        return (round(wind / count, 3), round(wave / count, 3)) if count else (3, 2)

    def context(self, fan, day, jcd, r, grade, course, frame):
        racer, branch, _, _ = fan.racer(r, course, day.isoformat())
        n, changed, _, _ = self.entry.get((r, frame), ZERO)
        local = self.local.get((r, jcd), (0,) * 8)
        residual = [round(k / (local[0] + 32), 5) for k in local[5:]]
        wind, wave = self.weather_proxy(jcd)
        return (racer, self.venue.get((jcd, course), ZERO), self.season.get((jcd, season(day), course), ZERO),
                residual, round(changed / (n + 24), 4), branch == BRANCHES[int(jcd) - 1], grade, wind, wave)

    def add(self, fan, day, jcd, result):
        boats = [b for b in result["boats"] if b[3] is not None]
        winners = [b for b in boats if b[2] == 1]
        if len(winners) != 1:
            return
        winner = winners[0]
        method = result.get("method")
        if result.get("conditions"):
            wind, wave = map(int, result["conditions"][-2:])
            weather = self.weather[jcd]
            weather[0] += 1
            weather[1] += wind
            weather[2] += wave
            previous, n, last_wind, last_wave = self.weather_latest.get(jcd, (None, 0, 0, 0))
            if previous != day:
                n, last_wind, last_wave = 0, 0, 0
            self.weather_latest[jcd] = day, n + 1, last_wind + wind, last_wave + wave
        for frame, reg, pos, course, _, st in boats:
            outcomes = [int(isinstance(pos, int) and pos <= k) for k in (1, 2, 3)]
            record = [1, *outcomes]
            for item in (self.venue[jcd, course], self.season[jcd, season(day), course],
                         self.direct[reg, jcd, course]):
                for i, value in enumerate(record):
                    item[i] += value
            local = self.local[reg, jcd]
            racer = fan.racer(reg, course, day.isoformat())[0][0][2]
            for i, value in enumerate(record):
                local[i] += value
            local[4] += st if st is not None and 0 <= st <= 1 else 0
            for i, value in enumerate(outcomes):
                local[5 + i] += value - shrunk(racer, i, PRIOR[course - 1, i], 24)
            entry = self.entry[reg, frame]
            for i, value in enumerate((1, int(frame != course), int(frame > 1), int(frame > course))):
                entry[i] += value
            m = self.methods[reg][course - 1]
            m[0] += 1
            if course == 1:
                flags = (pos == 1 and method == "逃げ", pos != 1 and method == "差し",
                         pos != 1 and method in ("まくり", "まくり差し"))
            elif course == 2:
                flags = (winner[3] == 1 and method == "逃げ", pos == 1 and method == "差し",
                         pos == 1 and method == "まくり")
            else:
                flags = (pos == 1 and method == "まくり", pos == 1 and method == "まくり差し", False)
            for i, flag in enumerate(flags, 1):
                m[i] += flag


def joined_race(program, result, counters):
    if not program:
        counters["without_program"] += 1
        return None
    b = {r[1]: r for r in program["boats"]}
    k = {r[1]: r for r in result["boats"]}
    if b.keys() != k.keys() or len(b) != 6:
        counters["not_exact_join"] += 1
        return None
    places = Counter(r[2] for r in k.values())
    if any(places[rank] != 1 for rank in (1, 2, 3)):
        counters["without_clear_finish"] += 1
        return None
    return sorted(b.values()), k


def dataset(db, fan, cutoff, base_end):
    query = """SELECT k.race_date,k.jcd,k.rno,k.payload,b.payload FROM archive k
               LEFT JOIN archive b ON b.kind='B' AND (b.race_date,b.jcd,b.rno)=(k.race_date,k.jcd,k.rno)
               WHERE k.kind='K' ORDER BY k.race_date,k.jcd,k.rno"""
    history = History()
    features, labels, dates = [], [], []
    examples = {}
    counters = defaultdict(int)
    for iso, group in groupby(db.execute(query), lambda r: r[0]):
        day = date.fromisoformat(iso)
        results = []
        for _, jcd, _, raw, b in group:
            result = json.loads(raw)
            results.append((jcd, result))
            program = json.loads(b) if b else None
            join = joined_race(program, result, counters)
            if not join:
                continue
            entries, finish = join
            if sum(f[4] is not None for f in finish.values()) < 2:
                counters["without_exhibition"] += 1
                continue
            grade = meet_grade(program["title"], [fan.racer(r[1], r[0], iso)[2] for r in entries])
            slots = [[r[0], r[0], r[5], finish[r[1]][4], r[7]] for r in entries]
            # Same-race K course, ST, weather, payout and finish are never predictors.
            # K exhibition times are observations made before the start.
            # Include partial manual exhibition inputs in training using a
            # deterministic mask independent of performance and finish order.
            if iso < base_end and len(features) % 8 == 0:
                count = 2 + (len(features) // 8) % 4
                start = (len(features) // 32) % 6
                slots = [slot if (i - start) % 6 < count else [*slot[:3], None, slot[4]] for i, slot in enumerate(slots)]
            race_context = context(slots)
            contexts = [history.context(fan, day, jcd, r[1], grade, r[0], r[0]) for r in entries]
            features.append(np.asarray([[vector(s, race_context, c, t) for t in range(3)]
                                        for s, c in zip(slots, contexts)], dtype=np.float32))
            labels.append([finish[r[1]][2] if isinstance(finish[r[1]][2], int) else 7 for r in entries])
            dates.append(iso)
            if iso >= cutoff and jcd not in examples and len(examples) < 4:
                examples[jcd] = (slots, contexts)
        # Frozen holdout state. Even earlier holdout labels cannot change a test feature.
        if iso < cutoff:
            for jcd, result in results:
                history.add(fan, day, jcd, result)
    return np.asarray(features, dtype=np.float32), np.asarray(labels), np.array(dates), counters, examples


def fit(x, y, course, target):
    offset = logit(PRIOR[course, target])
    regularization = np.full(x.shape[1], 0.0007)
    regularization[0] *= .05

    def objective(weights):
        z = x @ weights + offset
        loss = np.mean(np.logaddexp(0, z) - y * z)
        gradient = (x.T @ (expit(z) - y)) / len(y)
        return loss + np.dot(regularization, weights ** 2) / 2, gradient + regularization * weights

    result = minimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B",
                      options={"maxiter": 160, "ftol": 1e-10})
    if not result.success:
        raise RuntimeError(result.message)
    return result.x.round(7)


def predict_scores(weights, slots, contexts, mode):
    fixed = context(slots)
    predictions = []
    for slot, ctx in zip(slots, contexts):
        course = slot[1] - 1
        scores = []
        for target, coef in enumerate(weights[course]):
            features = vector(slot, fixed, ctx, target, mode == "live")
            p = logit(PRIOR[course, target]) + np.dot(coef, features[:len(coef)])
            scores.append(float(p))
        predictions.append(scores)
    return predictions


def normalize(win):
    p = np.clip(win, .0001, .9999)
    z = np.log(p / (1 - p))
    low, high = np.full(len(z), -20.), np.full(len(z), 20.)
    for _ in range(46):
        mid = (low + high) / 2
        more = expit(z + mid[:, None]).sum(axis=1) > 1
        high = np.where(more, mid, high)
        low = np.where(more, low, mid)
    p = expit(z + ((low + high) / 2)[:, None])
    return p / p.sum(axis=1, keepdims=True)


def displayed(predictions):
    p = np.array(predictions)
    p[:, :, 0] = normalize(p[:, :, 0])
    return np.maximum.accumulate(p, axis=2)


def live_fraction(count):
    return np.where(count < 3, 0., (count - 1) / 5)


def race_prediction(model, slots, contexts):
    fraction = float(live_fraction(sum(s[3] is not None for s in slots)))
    predictions = []
    for mode, key in (("pre", "pre_race_weights"), ("live", "live_weights")):
        logits = np.array([predict_scores(model[key], slots, contexts, mode)])
        heads = model["rank_heads"][mode]
        predictions.append(rank.distribution(logits, normalize(expit(logits[:, :, 0])), heads))
    return ((1-fraction)*predictions[0] + fraction*predictions[1])[0]


def metrics(prob, places, target):
    p = np.clip(prob.ravel(), 1e-8, 1-1e-8)
    y = (places <= target + 1).ravel()
    pos = int(y.sum())
    ranks = rankdata(p)
    auc = (ranks[y].sum() - pos * (pos + 1) / 2) / (pos * (len(y) - pos))
    groups = np.minimum(9, (p * 10).astype(int))
    ece = np.abs(np.bincount(groups, weights=p - y, minlength=10)).sum() / len(y)
    ordered = np.argsort(-prob, axis=1, kind="stable")
    best_two = np.take_along_axis(places, ordered[:, :2], axis=1)
    top1 = np.mean(best_two[:, 0] == 1)
    top2 = np.mean((best_two == 1).any(axis=1))
    exacta = np.mean((best_two == [1, 2]).all(axis=1))
    return {k: round(float(v), 6) for k, v in {
        "log_loss": -np.mean(y * np.log(p) + (~y) * np.log1p(-p)), "brier": np.mean((p-y)**2),
        "auc": auc, "ece": ece, "top1_hit": top1, "top2_contains_winner": top2,
        "ordered_top2_hit": exacta}.items()}


def train(db, fan):
    first, last = db.execute("SELECT MIN(race_date),MAX(race_date) FROM ingested WHERE kind='K'").fetchone()
    if first is None:
        raise RuntimeError("History is empty")
    cutoff = (date.fromisoformat(last) - timedelta(days=59)).isoformat()
    start = date.fromisoformat(cutoff)
    validation = (start - timedelta(days=60)).isoformat()
    calibration = (start - timedelta(days=90)).isoformat()
    base_end = (start - timedelta(days=120)).isoformat()
    x, place, dates, counts, examples = dataset(db, fan, cutoff, base_end)
    train_mask, test_mask = dates < base_end, dates >= cutoff
    if train_mask.sum() < 1000 or test_mask.sum() < 1000:
        raise RuntimeError("Insufficient paired races for the fixed 60-day test")
    train_x, test_x = x[train_mask], x[test_mask]
    train_y, test_y = place[train_mask], place[test_mask]
    weights = {}
    report = {}
    for label, width in zip(MODELS, WIDTHS):
        coef = [
            [fit(np.ascontiguousarray(train_x[:, c, t, :width], dtype=float), train_y[:, c] <= t + 1, c, t)
             for t in range(3)]
            for c in range(6)
        ]
        p = expit(np.einsum("rctf,ctf->rct", test_x[..., :width], np.asarray(coef)) + np.vectorize(logit)(PRIOR))
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}
        weights[label] = np.asarray(coef).tolist()
    # Absolute-only and relative-only motor fits are evaluated on the same holdout.
    for label, removed in (("motor_absolute_only", 18), ("motor_relative_only", 17)):
        columns = [i for i in range(WIDTHS[2]) if i != removed]
        coef = np.array([[fit(np.ascontiguousarray(train_x[:, c, t, columns], dtype=float),
                              train_y[:, c] <= t+1, c, t) for t in range(3)] for c in range(6)])
        p = expit(np.einsum("rctf,ctf->rct", test_x[..., columns], coef) + np.vectorize(logit)(PRIOR))
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}
    model = {"version": 3, "as_of": last, "features": FEATURES, "prior": PRIOR.tolist(),
             "pre_race_weights": weights["equipment"], "live_weights": weights["exhibition"],
             "rank_heads": {}}
    selection = {}
    assessments = {}
    candidates = {}
    head_rows = (dates >= base_end) & (dates < validation)
    check_rows = (dates >= validation) & (dates < cutoff)
    cal = dates[head_rows] >= calibration
    for mode, key in (("pre", "pre_race_weights"), ("live", "live_weights")):
        w = np.asarray(model[key])

        def scores(rows):
            z = np.einsum("rctf,ctf->rct", x[rows, ..., :w.shape[-1]], w) + np.vectorize(logit)(PRIOR)
            return z, normalize(expit(z[:, :, 0]))

        z, win = scores(head_rows)
        head_y = place[head_rows]
        power = rank.power_heads(win[cal], head_y[cal])
        direct = rank.fit_heads(z, win, head_y, cal)
        direct = rank.calibrate_concentration(z[cal], win[cal], head_y[cal], direct)
        candidates[mode] = {"power": power, "direct": direct}
        results = {}
        validity = {}
        for phase, rows in (("validation", check_rows), ("test", test_mask)):
            z, win = scores(rows)
            outcome = place[rows]
            legacy = displayed(expit(z))
            loss = {}
            stages = {}
            for name, heads in candidates[mode].items():
                tickets = rank.distribution(z, win, heads)
                stats, loss[name] = rank.rank_scores(tickets, outcome)
                stats["marginal"] = {t: metrics(probs, outcome, i) for i, (t, probs) in
                                     enumerate(zip(TARGETS, rank.marginal(tickets).transpose(2, 0, 1)))}
                stages[name] = stats
            standard = [[1.] + [0.] * 11, [1.] + [0.] * 15]
            stages["original_harville"], _ = rank.rank_scores(rank.distribution(z, win, standard), outcome)
            interval = rank.loss_interval(loss["direct"]-loss["power"], dates[rows])
            stages["direct_minus_power_ci95"] = interval
            old_ece = {TARGETS[i]: metrics(legacy[:, :, i], outcome, i)["ece"] for i in (1, 2)}
            d = stages["direct"]
            if phase == "validation":
                validity = {"loss_difference_ci95": interval,
                            "top15_gap": round(d["top15_mass"]-d["top15_hit"], 6),
                            "marginal_ece_change": {t: round(d["marginal"][t]["ece"]-v, 6)
                                                    for t, v in old_ece.items()}}
            results[phase] = stages
        selection[mode] = validity
        assessments[mode] = results
    # Select on the earlier 60 days only. The final 60 days never choose a model.
    approved = all(s["loss_difference_ci95"][1] < 0 and abs(s["top15_gap"]) <= .02
                   and max(s["marginal_ece_change"].values()) <= .005 for s in selection.values())
    active = "direct" if approved else "power"
    model["rank_method"] = active
    model["rank_heads"] = {mode: by_name[active] for mode, by_name in candidates.items()}
    test_tickets = {}
    for mode, key in (("pre", "pre_race_weights"), ("live", "live_weights")):
        w = np.asarray(model[key])
        z = np.einsum("rctf,ctf->rct", test_x[..., :w.shape[-1]], w) + np.vectorize(logit)(PRIOR)
        test_tickets[mode] = rank.distribution(z, normalize(expit(z[:, :, 0])), model["rank_heads"][mode])
    fraction = live_fraction((test_x[:, :, 0, -1] == 0).sum(axis=1))[:, None]
    mixed = (1-fraction)*test_tickets["pre"] + fraction*test_tickets["live"]
    policies = {}
    for label, tickets in (("equipment", test_tickets["pre"]), ("exhibition", mixed)):
        policies[label], _ = rank.rank_scores(tickets, test_y)
        marginals = rank.marginal(tickets)
        report[label] = {t: metrics(marginals[:, :, i], test_y, i) for i, t in enumerate(TARGETS)}
    evaluation = {"history": [first, last], "test": [cutoff, last], "train_races": int(train_mask.sum()),
                  "test_races": int(test_mask.sum()), "exclusions": dict(counts), "models": report,
                  "ranking": {"active": active, "head_start": base_end, "calibration_start": calibration,
                              "validation_start": validation, "selection": selection, "comparison": assessments,
                              "deployed": policies}}
    return model, evaluation, parity_fixtures(model, examples.values())


def parity_fixtures(model, examples):
    fixtures = []
    for index, (slots, contexts) in enumerate(examples):
        if index == 0:
            slots[0][2] = slots[1][4] = None
        if index == 1:
            slots[0][1], slots[1][1] = slots[1][1], slots[0][1]
        if index == 2:
            slots[0][2] = 0
        for count in range(7):
            inputs = [list(s) for s in slots]
            for i, s in enumerate(inputs):
                s[3] = (s[3] or 6.8) if i < count else None
            p = race_prediction(model, inputs, contexts)
            fixtures.append({"slots": inputs, "contexts": contexts, "probabilities": rank.marginal(p[None])[0].tolist(),
                             "tickets": p.tolist()})
    return fixtures


def verification_examples():
    # Deliberately keep the home flag and the historical entry rate distinct.
    # Use realistic feature values and both tagged and empty equipment fields.
    slots = [[i, i, 28 + i, 6.64 + .03*i, 33 + i] for i in range(1, 7)]
    contexts = [
        (([[20+i, 3, 8, 11, .15+i/100]]*3, 4.8+i/5, 51+i),
         [400, 90, 147, 160], [100, 17, 40, 57], [.02, -.06, .04],
         i/100, i % 2 == 0, "general", 2.5, 1.5)
        for i in range(1, 7)
    ]
    return [([list(slot) for slot in slots], contexts) for _ in range(3)]


def main():
    from pathlib import Path

    from official import write_json

    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--work", default=".work", type=Path)
    cli.add_argument("--verify-model", type=Path)
    args = cli.parse_args()
    if args.verify_model:
        model = json.loads(args.verify_model.read_text())
        write_json(args.work / "parity.json", parity_fixtures(model, verification_examples()))
        return
    db = connect(args.db)
    model, report, fixtures = train(db, FanHistory(db))
    for name, value in (("model_params", model), ("model_eval", report), ("parity", fixtures)):
        write_json(args.work / f"{name}.json", value)


if __name__ == "__main__":
    main()

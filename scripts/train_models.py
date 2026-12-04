"""Walk-forward features, joint conditional-logit win model, v4 rank head and a frozen 60-day test."""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from functools import lru_cache
from itertools import groupby

import numpy as np
from scipy.optimize import minimize, minimize_scalar
from scipy.special import expit, logsumexp, softmax
from scipy.stats import rankdata

from fetch_results_and_programs import connect
import rank_model as rank

TARGETS = ("win", "top2", "top3")
SEASONS = ("winter", "spring", "summer", "autumn")
BRANCHES = ["群馬", "埼玉", "東京", "東京", "東京", "静岡", "愛知", "愛知", "三重", "福井", "滋賀",
            "大阪", "兵庫", "徳島", "香川", "岡山", "広島", "山口", "山口", "福岡", "福岡", "福岡", "佐賀", "長崎"]
PRIOR = np.array([[.55, .73, .83], [.14, .38, .57], [.12, .33, .54],
                  [.10, .28, .47], [.065, .19, .36], [.025, .09, .23]])
FEATURES = [
    # [0:26] v3 baseline features
    "intercept", "racer_6m", "racer_1y", "racer_3y", "win_rate", "ability", "course_st",
    "venue", "season", "local", "home", "entry_history",
    "sg", "g1", "women", "wind", "wave",
    "motor_absolute", "motor_relative", "motor_missing",
    "boat_absolute", "boat_relative", "boat_missing",
    "exhibition_delta", "exhibition_rank", "exhibition_missing",
    # [26:34] Live B-file program features
    "prog_nat_wr", "prog_nat_wr_rel", "prog_nat_2ren",
    "prog_loc_wr", "prog_loc_missing", "prog_loc_2ren",
    "series_score", "series_rel",
    # [34:40] Walk-forward rolling recent form, ST, F, direct venue-course, momentum, maezuke
    "recent_form", "recent_st", "recent_f",
    "direct_venue_course", "wr_momentum", "self_maezuke",
    # [40:50] Opponent / neighbor / tactical race-structure interactions
    "fan_wr_rel", "ability_rel", "st_rel", "st_vs_inside", "st_vs_outside",
    "c1_nige", "c2_wall", "atk_threat", "outer_maezuke", "course_logit_rel",
    # [50:53] Richer live exhibition features
    "exh_z", "exh_vs_inside", "exh_vs_outside",
    # [53:58] Race dominance / seed-race structure
    "wr_vs_best_other", "wr_vs_c1", "field_std_wr", "is_fastest_exh", "motor_vs_best_other",
]
EXH_COLS = {23, 24, 25, 50, 51, 52, 56}
PRE_COLS = [i for i in range(len(FEATURES)) if i not in EXH_COLS]
LIVE_COLS = list(range(len(FEATURES)))
EXH_MISSING_IDX = 25
ABLATION_MODELS = (("baseline", 1), ("racer_venue_course", 17), ("motor", 20))
SERIES_PTS = {"1": 10.0, "2": 8.0, "3": 6.0, "4": 4.0, "5": 2.0, "6": 1.0}
ZERO = (0, 0, 0, 0)
EMPTY = ([0, 0, 0, 0, 0.17],) * 3
DEFAULT_RECENT = [0.0, 0.0, 0.0, 0.17, 0.0]
DEFAULT_TACTICAL = [0.55, 0.54, 0.11, 0.10, 0.05]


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


def parse_series(text):
    """Parse B-file series string (e.g. '3 132121', '4 F2') into EB-shrunk centered points."""
    if not text:
        return 0.0
    pts = 0.0
    n = 0
    for ch in str(text):
        if ch in SERIES_PTS:
            pts += SERIES_PTS[ch]
            n += 1
        elif ch in ("F", "L", "S", "K"):
            n += 1
    if n == 0:
        return 0.0
    avg = (pts + 3.0 * 5.1667) / (n + 3.0)
    return (avg - 5.1667) / 3.0


def context(slots):
    motor = [s[2] for s in slots if s[2] is not None]
    exhibitions = [s[3] for s in slots if s[3] is not None]
    hulls = [s[4] for s in slots if s[4] is not None]
    return sum(motor) / len(motor) if motor else 35, exhibitions, sum(hulls) / len(hulls) if hulls else 35


def vector(slot, race_context, model_context, target, use_exhibition=True):
    """Legacy v3 26-feature per-boat vector (retained for backwards-safe model verification)."""
    frame, course, motor, exhibition, hull = slot[:5]
    racer, venue, seasonal, local, history, home, grade, wind, wave = model_context[:9]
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


def race_features(slots, contexts, use_exhibition=True):
    """Build v4 58-feature tensor of shape (6, 3, 58) with entered-course neighbor interactions."""
    motors = [s[2] for s in slots if s[2] is not None]
    hulls = [s[4] for s in slots if s[4] is not None]
    mean_motor = sum(motors) / len(motors) if motors else 35.0
    mean_hull = sum(hulls) / len(hulls) if hulls else 35.0

    exhs = [s[3] for s in slots]
    valid_exhs = [e for e in exhs if e is not None]
    has_exh_race = use_exhibition and len(valid_exhs) >= 2
    min_exh = min(valid_exhs) if has_exh_race else 0.0
    mean_exh = sum(valid_exhs) / len(valid_exhs) if has_exh_race else 0.0
    std_exh = (
        max(0.03, math.sqrt(sum((e - mean_exh) ** 2 for e in valid_exhs) / len(valid_exhs)))
        if has_exh_race else 0.05
    )

    by_course = {s[1]: i for i, s in enumerate(slots)}
    fan_wrs = [c[0][1] for c in contexts]
    mean_fan_wr = sum(fan_wrs) / 6.0
    abilities = [c[0][2] if c[0][2] > 0 else 55.0 for c in contexts]
    mean_ability = sum(abilities) / 6.0

    prog_wrs = [
        s[5] if (len(s) > 5 and s[5] is not None and s[5] > 0) else fan_wrs[i]
        for i, s in enumerate(slots)
    ]
    mean_prog_wr = sum(prog_wrs) / 6.0
    field_std_wr = math.sqrt(sum((w - mean_prog_wr) ** 2 for w in prog_wrs) / 6.0)
    ser_scores = [parse_series(s[9] if len(s) > 9 else None) for s in slots]
    mean_series = sum(ser_scores) / 6.0

    recents = [c[9] if len(c) > 9 else DEFAULT_RECENT for c in contexts]
    tacticals = [c[10] if len(c) > 10 else DEFAULT_TACTICAL for c in contexts]
    directs = [c[11] if len(c) > 11 else ZERO for c in contexts]

    eff_sts = [0.5 * contexts[i][0][0][2][4] + 0.5 * recents[i][3] for i in range(6)]
    mean_st = sum(eff_sts) / 6.0

    c1_idx = by_course.get(1)
    c2_idx = by_course.get(2)
    c3_idx = by_course.get(3)
    c4_idx = by_course.get(4)
    c1_nige = (tacticals[c1_idx][0] - 0.55) if c1_idx is not None else 0.0
    c2_wall = (tacticals[c2_idx][1] - 0.54) if c2_idx is not None else 0.0
    c3_atk = (tacticals[c3_idx][2] - 0.11) if c3_idx is not None else 0.0
    c4_atk = (tacticals[c4_idx][3] - 0.10) if c4_idx is not None else 0.0
    outer_vals = [tacticals[by_course[k]][4] for k in (4, 5, 6) if k in by_course]
    outer_maezuke = (max(outer_vals) if outer_vals else 0.05) - 0.05

    c_logits = [
        [
            logit(shrunk(contexts[i][0][0][1], t, PRIOR[slots[i][1] - 1, t], 24)) - logit(PRIOR[slots[i][1] - 1, t])
            for t in range(3)
        ]
        for i in range(6)
    ]
    mean_c_logits = [sum(c_logits[i][t] for i in range(6)) / 6.0 for t in range(3)]
    motor_abs_all = [(s[2] - 35.0) / 10.0 if s[2] is not None else 0.0 for s in slots]
    c1_pwr = prog_wrs[c1_idx] if c1_idx is not None else mean_prog_wr

    out = []
    for i, (slot, ctx) in enumerate(zip(slots, contexts)):
        _, course, motor, exh, hull = slot[:5]
        racer, venue, seasonal, local, entry, home, grade, wind, wave = ctx[:9]
        windows, wr, ability = racer
        has_exh = has_exh_race and exh is not None

        p_wr = prog_wrs[i]
        p_2r_raw = slot[6] if len(slot) > 6 else None
        p_2r = (p_2r_raw - 35.0) / 15.0 if (p_2r_raw is not None and p_2r_raw > 0) else 0.0
        loc_wr_raw = slot[7] if len(slot) > 7 else None
        loc_2r_raw = slot[8] if len(slot) > 8 else None
        has_loc = loc_wr_raw is not None and loc_wr_raw > 0
        loc_wr = (loc_wr_raw - 5.45) if has_loc else 0.0
        loc_2r = (loc_2r_raw - 35.0) / 15.0 if (has_loc and loc_2r_raw is not None) else 0.0
        ser_score = ser_scores[i]

        rec_w, rec_t2, rec_t3, rec_st, rec_f = recents[i]
        in_idx = by_course.get(course - 1) if course > 1 else None
        out_idx = by_course.get(course + 1) if course < 6 else None
        st_vs_in = (eff_sts[in_idx] - eff_sts[i]) * 10.0 if in_idx is not None else 0.0
        st_vs_out = (eff_sts[i] - eff_sts[out_idx]) * 10.0 if out_idx is not None else 0.0
        atk_feat = (c3_atk + c4_atk) if course == 1 else (c3_atk if course == 3 else (c4_atk if course == 4 else 0.0))

        exh_delta = (exh - min_exh) * 10.0 if has_exh else 0.0
        exh_rank = sum(x < exh for x in valid_exhs) / 5.0 if has_exh else 0.0
        exh_z = (exh - mean_exh) / std_exh if has_exh else 0.0
        exh_in = (exhs[in_idx] - exh) * 10.0 if (has_exh and in_idx is not None and exhs[in_idx] is not None) else 0.0
        exh_out = (exh - exhs[out_idx]) * 10.0 if (has_exh and out_idx is not None and exhs[out_idx] is not None) else 0.0
        is_fastest_exh = 1.0 if (has_exh and exh_delta < 0.01) else 0.0

        max_other_wr = max(prog_wrs[j] for j in range(6) if j != i)
        wr_vs_best_other = p_wr - max_other_wr
        wr_vs_c1 = wr_vs_best_other if course == 1 else (p_wr - c1_pwr)
        max_other_mot = max(motor_abs_all[j] for j in range(6) if j != i)
        mot_vs_best_other = motor_abs_all[i] - max_other_mot

        direct = directs[i]
        boat_rows = []
        for t in range(3):
            prior = PRIOR[course - 1, t]
            base = logit(prior)
            ven_p = shrunk(venue, t, prior, 180)
            seas_p = shrunk(seasonal, t, ven_p, 90)
            rec_t = (rec_w, rec_t2, rec_t3)[t]
            direct_vc = (direct[t + 1] - direct[0] * ven_p) / (direct[0] + 16.0)
            boat_rows.append([
                # [0:26] v3 baseline
                1.0,
                logit(shrunk(windows[0], t, prior, 24)) - base,
                logit(shrunk(windows[1], t, prior, 24)) - base,
                logit(shrunk(windows[2], t, prior, 24)) - base,
                wr - 5.45,
                (ability - 55.0) / 10.0 if ability > 0 else 0.0,
                (0.17 - windows[2][4]) * 10.0,
                logit(ven_p) - base,
                logit(seas_p) - logit(ven_p),
                local[t],
                1.0 if home else 0.0,
                entry,
                1.0 if grade == "SG" else 0.0,
                1.0 if grade == "G1" else 0.0,
                1.0 if grade == "women" else 0.0,
                (wind - 3.0) / 3.0,
                (wave - 2.0) / 3.0,
                motor_abs_all[i],
                (motor - mean_motor) / 10.0 if motor is not None else 0.0,
                1.0 if motor is None else 0.0,
                (hull - 35.0) / 10.0 if hull is not None else 0.0,
                (hull - mean_hull) / 10.0 if hull is not None else 0.0,
                1.0 if hull is None else 0.0,
                exh_delta,
                exh_rank,
                0.0 if has_exh else 1.0,
                # [26:34] Live B-file program features
                p_wr - 5.45,
                p_wr - mean_prog_wr,
                p_2r,
                loc_wr,
                0.0 if has_loc else 1.0,
                loc_2r,
                ser_score,
                ser_score - mean_series,
                # [34:40] Walk-forward recent form + ST + F + direct VC + momentum + maezuke
                rec_t,
                (0.17 - rec_st) * 10.0,
                min(2.0, rec_f),
                direct_vc,
                p_wr - wr,
                tacticals[i][4] - 0.05,
                # [40:50] Opponent / neighbor / tactical interactions
                wr - mean_fan_wr,
                (abilities[i] - mean_ability) / 10.0,
                (mean_st - eff_sts[i]) * 10.0,
                st_vs_in,
                st_vs_out,
                c1_nige,
                c2_wall,
                atk_feat,
                outer_maezuke,
                c_logits[i][t] - mean_c_logits[t],
                # [50:53] Richer exhibition features
                exh_z,
                exh_in,
                exh_out,
                # [53:58] Race dominance / seed-race structure
                wr_vs_best_other,
                wr_vs_c1,
                field_std_wr,
                is_fastest_exh,
                mot_vs_best_other,
            ])
        out.append(boat_rows)
    return out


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
        # Exponentially decayed walk-forward form per racer:
        # [last_ord, n_eff, w_res, t2_res, t3_res, st_n, st_sum, f_eff]
        self.recent = {}

    def weather_values(self, jcd):
        count, wind, wave = self.weather.get(jcd, (0, 0, 0))
        return (round(wind / count, 3), round(wave / count, 3)) if count else (3, 2)

    def weather_proxy(self, jcd):
        _, count, wind, wave = self.weather_latest.get(jcd, (None, 0, 0, 0))
        return (round(wind / count, 3), round(wave / count, 3)) if count else (3, 2)

    def recent_stats(self, reg, day_ord):
        rec = self.recent.get(reg)
        if not rec:
            return list(DEFAULT_RECENT)
        dt = max(0, day_ord - rec[0])
        d_form = 0.5 ** (dt / 45.0)
        d_f = 0.5 ** (dt / 60.0)
        n_eff = rec[1] * d_form
        denom = n_eff + 18.0
        st_n = rec[5] * d_form
        st_sum = rec[6] * d_form
        avg_st = (st_sum + 6.0 * 0.17) / (st_n + 6.0)
        return [
            round(float((rec[2] * d_form) / denom), 5),
            round(float((rec[3] * d_form) / denom), 5),
            round(float((rec[4] * d_form) / denom), 5),
            round(float(avg_st), 4),
            round(float(rec[7] * d_f), 4),
        ]

    def tactical(self, reg):
        m = self.methods[reg]
        n1, esc1 = m[0][0], m[0][1]
        n2, nig2 = m[1][0], m[1][1]
        n3, a3 = m[2][0], m[2][1] + m[2][2]
        n4, a4 = m[3][0], m[3][1] + m[3][2]
        entries = [self.entry.get((reg, frame), ZERO) for frame in (4, 5, 6)]
        n_out = sum(r[0] for r in entries)
        fwd = sum(r[3] for r in entries)
        return [
            round((esc1 + 12.0 * 0.55) / (n1 + 12.0), 4),
            round((nig2 + 12.0 * 0.54) / (n2 + 12.0), 4),
            round((a3 + 12.0 * 0.11) / (n3 + 12.0), 4),
            round((a4 + 12.0 * 0.10) / (n4 + 12.0), 4),
            round((fwd + 12.0 * 0.05) / (n_out + 12.0), 4),
        ]

    def context(self, fan, day, jcd, r, grade, course, frame):
        racer, branch, _, _ = fan.racer(r, course, day.isoformat())
        n, changed, _, _ = self.entry.get((r, frame), ZERO)
        local = self.local.get((r, jcd), (0,) * 8)
        residual = [round(k / (local[0] + 32), 5) for k in local[5:]]
        wind, wave = self.weather_proxy(jcd)
        return (
            racer,
            list(self.venue.get((jcd, course), ZERO)),
            list(self.season.get((jcd, season(day), course), ZERO)),
            residual,
            round(changed / (n + 24), 4),
            branch == BRANCHES[int(jcd) - 1],
            grade,
            wind,
            wave,
            self.recent_stats(r, day.toordinal()),
            self.tactical(r),
            list(self.direct.get((r, jcd, course), ZERO)),
        )

    def add(self, fan, day, jcd, result):
        boats = [b for b in result["boats"] if b[3] is not None]
        winners = [b for b in boats if b[2] == 1]
        if len(winners) != 1:
            return
        winner = winners[0]
        method = result.get("method")
        day_ord = day.toordinal()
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
        iso = day.isoformat()
        for frame, reg, pos, course, _, st in boats:
            outcomes = [int(isinstance(pos, int) and pos <= k) for k in (1, 2, 3)]
            record = [1, *outcomes]
            for item in (self.venue[jcd, course], self.season[jcd, season(day), course],
                         self.direct[reg, jcd, course]):
                for i, value in enumerate(record):
                    item[i] += value
            local = self.local[reg, jcd]
            racer = fan.racer(reg, course, iso)[0][0][2]
            exp_probs = [shrunk(racer, i, PRIOR[course - 1, i], 24) for i in range(3)]
            for i, value in enumerate(record):
                local[i] += value
            local[4] += st if st is not None and 0 <= st <= 1 else 0
            for i, value in enumerate(outcomes):
                local[5 + i] += value - exp_probs[i]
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

            # Update exponentially decayed recent form, ST and F count
            rec = self.recent.get(reg)
            if rec is None:
                rec = [day_ord, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
                self.recent[reg] = rec
            dt = max(0, day_ord - rec[0])
            d_form = 0.5 ** (dt / 45.0)
            d_f = 0.5 ** (dt / 60.0)
            rec[0] = day_ord
            rec[1] = rec[1] * d_form + 1.0
            rec[2] = rec[2] * d_form + (outcomes[0] - exp_probs[0])
            rec[3] = rec[3] * d_form + (outcomes[1] - exp_probs[1])
            rec[4] = rec[4] * d_form + (outcomes[2] - exp_probs[2])
            if st is not None and 0 <= st <= 1:
                rec[5] = rec[5] * d_form + 1.0
                rec[6] = rec[6] * d_form + st
            else:
                rec[5] *= d_form
                rec[6] *= d_form
            is_f = 1.0 if isinstance(pos, str) and pos.startswith("F") else 0.0
            rec[7] = rec[7] * d_f + is_f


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
            slots = [
                [r[0], r[0], r[5], finish[r[1]][4], r[7], r[9], r[10], r[11], r[12], r[8]]
                for r in entries
            ]
            # Same-race K course, ST, weather, payout and finish are never predictors.
            # K exhibition times are observations made before the start.
            # Include partial manual exhibition inputs in training using a
            # deterministic mask independent of performance and finish order.
            if iso < base_end and len(features) % 8 == 0:
                count = 2 + (len(features) // 8) % 4
                start = (len(features) // 32) % 6
                slots = [slot if (i - start) % 6 < count else [*slot[:3], None, *slot[4:]] for i, slot in enumerate(slots)]
            contexts = [history.context(fan, day, jcd, r[1], grade, r[0], r[0]) for r in entries]
            features.append(np.asarray(race_features(slots, contexts, use_exhibition=True), dtype=np.float32))
            labels.append([finish[r[1]][2] if isinstance(finish[r[1]][2], int) else 7 for r in entries])
            dates.append(iso)
            if iso >= cutoff and jcd not in examples and len(examples) < 4:
                examples[jcd] = (slots, contexts)
        # Frozen holdout state. Even earlier holdout labels cannot change a test feature.
        if iso < cutoff:
            for jcd, result in results:
                history.add(fan, day, jcd, result)
    return np.asarray(features, dtype=np.float32), np.asarray(labels), np.array(dates), counters, examples


def fit(x, y, course, target, l2=0.0007):
    offset = logit(PRIOR[course, target])
    regularization = np.full(x.shape[1], l2)
    regularization[0] *= .05

    def objective(weights):
        z = x @ weights + offset
        loss = np.mean(np.logaddexp(0, z) - y * z)
        gradient = (x.T @ (expit(z) - y)) / len(y)
        return loss + np.dot(regularization, weights ** 2) / 2, gradient + regularization * weights

    result = minimize(objective, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B",
                      options={"maxiter": 180, "ftol": 1e-10})
    if not result.success:
        raise RuntimeError(result.message)
    return result.x.round(7)


def fit_conditional_logit_win(x_win, place, l2=0.0008):
    """Joint 6-boat Softmax Conditional Logit directly optimizing race winner cross-entropy."""
    n, _, f_dim = x_win.shape
    winner = np.argmin(place, axis=1)
    prior_off = np.log(PRIOR[:, 0])
    rows = np.arange(n)
    reg = np.full((6, f_dim), l2)
    reg[:, 0] *= 0.02

    def objective(w_flat):
        w = w_flat.reshape(6, f_dim)
        logits = np.einsum("rcf,cf->rc", x_win, w) + prior_off
        lse = logsumexp(logits, axis=1)
        loss = np.mean(lse - logits[rows, winner]) + 0.5 * np.sum(reg * w * w)
        probs = np.exp(logits - lse[:, None])
        probs[rows, winner] -= 1.0
        grad = np.einsum("rc,rcf->cf", probs, x_win) / n + reg * w
        return loss, grad.ravel()

    result = minimize(objective, np.zeros(6 * f_dim), jac=True, method="L-BFGS-B",
                      options={"maxiter": 250, "ftol": 1e-11})
    if not result.success:
        raise RuntimeError(result.message)
    return result.x.reshape(6, f_dim).round(7)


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
    if model.get("version", 3) < 4:
        predictions = []
        for mode, key in (("pre", "pre_race_weights"), ("live", "live_weights")):
            logits = np.array([predict_scores(model[key], slots, contexts, mode)])
            heads = model["rank_heads"][mode]
            predictions.append(rank.distribution(logits, normalize(expit(logits[:, :, 0])), heads))
        return ((1 - fraction) * predictions[0] + fraction * predictions[1])[0]

    courses = np.array([[s[1] - 1 for s in slots]], dtype=np.int64)
    predictions = []
    for mode, w_key, ww_key, t_key, c_key in (
        ("pre", "pre_race_weights", "pre_win_weights", "pre_win_temp", "pre_cols"),
        ("live", "live_weights", "live_win_weights", "live_win_temp", "live_cols"),
    ):
        feats = race_features(slots, contexts, use_exhibition=(mode == "live"))
        cols = model[c_key]
        w_bin = model[w_key]
        w_win = model[ww_key]
        temp = model[t_key]
        scores = np.empty((1, 6, 3), dtype=np.float64)
        win_logits = np.empty((1, 6), dtype=np.float64)
        for i, slot in enumerate(slots):
            c = slot[1] - 1
            for t in range(3):
                fvec = feats[i][t]
                scores[0, i, t] = logit(PRIOR[c, t]) + sum(coef * fvec[col] for coef, col in zip(w_bin[c][t], cols))
            fwin = feats[i][0]
            win_logits[0, i] = temp * (math.log(PRIOR[c, 0]) + sum(coef * fwin[col] for coef, col in zip(w_win[c], cols)))
        win = softmax(win_logits, axis=1)
        predictions.append(rank.distribution_v4(scores, win_logits, win, model["rank_heads"][mode], courses=courses))
    return ((1.0 - fraction) * predictions[0] + fraction * predictions[1])[0]


def metrics(prob, places, target):
    p = np.clip(prob.ravel(), 1e-8, 1 - 1e-8)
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
        "log_loss": -np.mean(y * np.log(p) + (~y) * np.log1p(-p)), "brier": np.mean((p - y) ** 2),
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
    prior_logits = np.vectorize(logit)(PRIOR)
    prior_log_win = np.log(PRIOR[:, 0])

    report = {}
    # Historical ablation ladder on the same frozen 60-day test
    for label, width in ABLATION_MODELS:
        coef = np.array([
            [fit(np.ascontiguousarray(train_x[:, c, t, :width], dtype=float), train_y[:, c] <= t + 1, c, t)
             for t in range(3)]
            for c in range(6)
        ])
        p = expit(np.einsum("rctf,ctf->rct", test_x[..., :width], coef) + prior_logits)
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}
    for label, removed in (("motor_absolute_only", 18), ("motor_relative_only", 17)):
        columns = [i for i in range(20) if i != removed]
        coef = np.array([[fit(np.ascontiguousarray(train_x[:, c, t, columns], dtype=float),
                              train_y[:, c] <= t + 1, c, t) for t in range(3)] for c in range(6)])
        p = expit(np.einsum("rctf,ctf->rct", test_x[..., columns], coef) + prior_logits)
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}

    # v4 deployed pre-race (51f) and live (58f) models: binary per-course + joint softmax conditional logit
    head_rows = (dates >= base_end) & (dates < validation)
    check_rows = (dates >= validation) & (dates < cutoff)
    cal = dates[head_rows] >= calibration
    bin_weights = {}
    win_weights = {}
    win_temps = {}

    for mode, cols in (("pre", PRE_COLS), ("live", LIVE_COLS)):
        w_bin = np.array([
            [fit(np.ascontiguousarray(train_x[:, c, t, cols], dtype=float), train_y[:, c] <= t + 1, c, t, l2=0.0007)
             for t in range(3)]
            for c in range(6)
        ])
        w_win = fit_conditional_logit_win(
            np.ascontiguousarray(train_x[:, :, 0, cols], dtype=float), train_y, l2=0.0008
        )
        # Calibrate win temperature on calibration slice only
        x_cal = np.ascontiguousarray(x[head_rows][cal][:, :, 0, cols], dtype=float)
        z_cal = np.einsum("rcf,cf->rc", x_cal, w_win) + prior_log_win
        y_cal = np.argmin(place[head_rows][cal], axis=1)
        rows_cal = np.arange(len(y_cal))
        temp = minimize_scalar(
            lambda t: np.mean(logsumexp(t * z_cal, axis=1) - t * z_cal[rows_cal, y_cal]),
            bounds=(0.5, 1.5), method="bounded"
        ).x
        bin_weights[mode] = w_bin.tolist()
        win_weights[mode] = w_win.tolist()
        win_temps[mode] = round(float(temp), 8)

    model = {
        "version": 4,
        "as_of": last,
        "features": FEATURES,
        "pre_cols": PRE_COLS,
        "live_cols": LIVE_COLS,
        "prior": PRIOR.tolist(),
        "pre_race_weights": bin_weights["pre"],
        "live_weights": bin_weights["live"],
        "pre_win_weights": win_weights["pre"],
        "live_win_weights": win_weights["live"],
        "pre_win_temp": win_temps["pre"],
        "live_win_temp": win_temps["live"],
        "rank_heads": {},
    }

    selection = {}
    assessments = {}
    candidates = {}
    for mode, cols, w_key, ww_key, t_key in (
        ("pre", PRE_COLS, "pre_race_weights", "pre_win_weights", "pre_win_temp"),
        ("live", LIVE_COLS, "live_weights", "live_win_weights", "live_win_temp"),
    ):
        w_bin = np.asarray(model[w_key], dtype=np.float64)
        w_win = np.asarray(model[ww_key], dtype=np.float64)
        temp = model[t_key]

        def scores(rows):
            xr = np.ascontiguousarray(x[rows][..., cols], dtype=np.float64)
            z = np.einsum("rctf,ctf->rct", xr, w_bin) + prior_logits
            wl = temp * (np.einsum("rcf,cf->rc", xr[:, :, 0, :], w_win) + prior_log_win)
            return z, wl, softmax(wl, axis=1)

        z, wl, win = scores(head_rows)
        head_y = place[head_rows]
        power = rank.power_heads_v4(win[cal], head_y[cal])
        direct = rank.fit_heads_v4(z, wl, win, head_y, cal)
        direct = rank.calibrate_concentration_v4(z[cal], wl[cal], win[cal], head_y[cal], direct)
        candidates[mode] = {"power": power, "direct": direct}
        results = {}
        validity = {}
        for phase, rows in (("validation", check_rows), ("test", test_mask)):
            z, wl, win = scores(rows)
            outcome = place[rows]
            loss = {}
            stages = {}
            for name, heads in candidates[mode].items():
                tickets = rank.distribution_v4(z, wl, win, heads)
                stats, loss[name] = rank.rank_scores(tickets, outcome)
                stats["marginal"] = {t: metrics(probs, outcome, i) for i, (t, probs) in
                                     enumerate(zip(TARGETS, rank.marginal(tickets).transpose(2, 0, 1)))}
                stages[name] = stats
            standard = [[1.] + [0.] * 21, [1.] + [0.] * 27]
            stages["original_harville"], _ = rank.rank_scores(rank.distribution_v4(z, wl, win, standard), outcome)
            interval = rank.loss_interval(loss["direct"] - loss["power"], dates[rows])
            stages["direct_minus_power_ci95"] = interval
            d = stages["direct"]
            p_stage = stages["power"]
            if phase == "validation":
                validity = {
                    "loss_difference_ci95": interval,
                    "top15_gap": round(d["top15_mass"] - d["top15_hit"], 6),
                    "marginal_ece_change": {
                        t: round(d["marginal"][t]["ece"] - p_stage["marginal"][t]["ece"], 6)
                        for t in ("top2", "top3")
                    },
                    "marginal_ece": {t: d["marginal"][t]["ece"] for t in ("top2", "top3")},
                }
            results[phase] = stages
        selection[mode] = validity
        assessments[mode] = results

    # Select on the earlier 60 days only. The final 60 days never choose a model.
    approved = all(
        s["loss_difference_ci95"][1] < 0
        and abs(s["top15_gap"]) <= .02
        and max(s["marginal_ece_change"].values()) <= .005
        and max(s["marginal_ece"].values()) <= .015
        for s in selection.values()
    )
    active = "direct" if approved else "power"
    model["rank_method"] = active
    model["rank_heads"] = {mode: by_name[active] for mode, by_name in candidates.items()}

    test_tickets = {}
    for mode, cols, w_key, ww_key, t_key in (
        ("pre", PRE_COLS, "pre_race_weights", "pre_win_weights", "pre_win_temp"),
        ("live", LIVE_COLS, "live_weights", "live_win_weights", "live_win_temp"),
    ):
        xr = np.ascontiguousarray(test_x[..., cols], dtype=np.float64)
        z = np.einsum("rctf,ctf->rct", xr, np.asarray(model[w_key], dtype=np.float64)) + prior_logits
        wl = model[t_key] * (np.einsum("rcf,cf->rc", xr[:, :, 0, :], np.asarray(model[ww_key], dtype=np.float64)) + prior_log_win)
        test_tickets[mode] = rank.distribution_v4(z, wl, softmax(wl, axis=1), model["rank_heads"][mode])

    fraction = live_fraction((test_x[:, :, 0, EXH_MISSING_IDX] == 0).sum(axis=1))[:, None]
    mixed = (1 - fraction) * test_tickets["pre"] + fraction * test_tickets["live"]
    policies = {}
    for label, tickets in (("equipment", test_tickets["pre"]), ("exhibition", mixed)):
        policies[label], _ = rank.rank_scores(tickets, test_y)
        marginals = rank.marginal(tickets)
        report[label] = {t: metrics(marginals[:, :, i], test_y, i) for i, t in enumerate(TARGETS)}

    evaluation = {
        "model_version": 4,
        "history": [first, last],
        "test": [cutoff, last],
        "train_races": int(train_mask.sum()),
        "test_races": int(test_mask.sum()),
        "exclusions": dict(counts),
        "models": report,
        "ranking": {
            "active": active,
            "head_start": base_end,
            "calibration_start": calibration,
            "validation_start": validation,
            "selection": selection,
            "comparison": assessments,
            "deployed": policies,
        },
    }
    return model, evaluation, parity_fixtures(model, examples.values())


def parity_fixtures(model, examples):
    v4 = model.get("version", 3) >= 4
    fixtures = []
    for index, (slots, contexts) in enumerate(examples):
        slots = [list(s) for s in slots]
        if index == 0:
            slots[0][2] = slots[1][4] = None
        if index == 1:
            slots[0][1], slots[1][1] = slots[1][1], slots[0][1]
        if index == 2:
            slots[0][2] = 0
        if index == 3 and v4:
            # Verify missing live program fields (manual / preset fallback)
            for s in slots:
                if len(s) >= 10:
                    s[5] = s[6] = s[7] = s[8] = None
                    s[9] = ""
        for count in range(7):
            inputs = [list(s) for s in slots]
            for i, s in enumerate(inputs):
                s[3] = (s[3] or 6.8) if i < count else None
            p = race_prediction(model, inputs, contexts)
            fixtures.append({
                "slots": inputs,
                "contexts": contexts,
                "probabilities": rank.marginal(p[None])[0].tolist(),
                "tickets": p.tolist(),
            })
    return fixtures


def verification_examples(version=4):
    # Deliberately keep the home flag and the historical entry rate distinct.
    # Use realistic feature values and both tagged and empty equipment/program fields.
    if version < 4:
        slots = [[i, i, 28 + i, 6.64 + .03 * i, 33 + i] for i in range(1, 7)]
        contexts = [
            (([[20 + i, 3, 8, 11, .15 + i / 100]] * 3, 4.8 + i / 5, 51 + i),
             [400, 90, 147, 160], [100, 17, 40, 57], [.02, -.06, .04],
             i / 100, i % 2 == 0, "general", 2.5, 1.5)
            for i in range(1, 7)
        ]
        return [([list(slot) for slot in slots], contexts) for _ in range(3)]

    series_samples = ["1 1211", "2 3241", "3 4523", "4 13F2", "5 564", "6 65"]
    slots = [
        [i, i, 28.0 + i, 6.64 + .03 * i, 33.0 + i,
         6.9 - 0.35 * i, 52.0 - 4.5 * i, (6.5 - 0.3 * i) if i % 2 else 0.0,
         (48.0 - 4.0 * i) if i % 2 else 0.0, series_samples[i - 1]]
        for i in range(1, 7)
    ]
    contexts = [
        (([[20 + i, 3, 8, 11, .15 + i / 100]] * 3, 4.8 + i / 5, 51 + i),
         [400, 90, 147, 160], [100, 17, 40, 57], [.02, -.06, .04],
         i / 100, i % 2 == 0, "general", 2.5, 1.5,
         [0.03 - 0.01 * i, 0.02 - 0.008 * i, 0.01 - 0.005 * i, 0.145 + 0.006 * i, 0.35 if i == 4 else 0.0],
         [0.62 - 0.02 * i, 0.56 - 0.01 * i, 0.14 - 0.01 * i, 0.12 - 0.005 * i, 0.03 + 0.03 * (i >= 5)],
         [12 + i, 4 if i == 1 else 1, 7 if i <= 2 else 3, 9 if i <= 3 else 5])
        for i in range(1, 7)
    ]
    return [([list(slot) for slot in slots], contexts) for _ in range(4)]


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
        write_json(args.work / "parity.json", parity_fixtures(model, verification_examples(model.get("version", 3))))
        return
    db = connect(args.db)
    model, report, fixtures = train(db, FanHistory(db))
    for name, value in (("model_params", model), ("model_eval", report), ("parity", fixtures)):
        write_json(args.work / f"{name}.json", value)


if __name__ == "__main__":
    main()

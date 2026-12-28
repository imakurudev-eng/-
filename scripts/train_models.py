"""BOATRATE v6: Walk-forward 108-feature CondLogit + Depth-4 Residual Softmax GBDT hybrid, v5 6x6 Suji rank head, and Champion/Challenger auto-promotion."""
import argparse
import gc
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

from fetch_results_and_programs import connect, jst_deadline_utc
from race_snapshots import job_summary, observations, observed_before
import rank_model as rank
import ratings_state as ratings

TARGETS = ("win", "top2", "top3")
SEASONS = ("winter", "spring", "summer", "autumn")
BRANCHES = ["群馬", "埼玉", "東京", "東京", "東京", "静岡", "愛知", "愛知", "三重", "福井", "滋賀",
            "大阪", "兵庫", "徳島", "香川", "岡山", "広島", "山口", "山口", "福岡", "福岡", "福岡", "佐賀", "長崎"]
PRIOR = np.array([[.55, .73, .83], [.14, .38, .57], [.12, .33, .54],
                  [.10, .28, .47], [.065, .19, .36], [.025, .09, .23]])
CLASS_MAP = {"A1": 1.0, "A2": 0.33, "B1": -0.33, "B2": -1.0}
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
    # [58:73] v5 Extended Program features (Pre & Live: F/L, avg ST, 3-ren rates, weight, age, class)
    "flying_count", "c1_has_f", "inside_has_f", "late_count",
    "prog_avg_st", "prog_avg_st_rel",
    "nat_top3", "nat_top3_rel", "loc_top3",
    "motor_top3", "motor_top3_rel", "boat_top3",
    "weight_rel", "age_centered", "is_high_class",
    # [73:93] v5 Live Beforeinfo features (Live only, strictly pre-race!)
    "pv_course_changed", "pv_moved_in", "pv_c1_moved_out", "pv_any_moved_in",
    "pv_st", "pv_st_f", "pv_st_rel", "pv_st_vs_in", "pv_st_vs_out",
    "pv_tilt", "pv_tilt_high", "pv_tilt_rel", "pv_weight_adj",
    "pv_has_prop", "pv_n_parts",
    "pv_wind_speed", "pv_wave_height", "pv_headwind", "pv_tailwind", "pv_water_temp",
    # [93:102] v6 Pre & Live non-stale context (racer class, tide level/slope, night/morning, rno, grade)
    "class_ord", "class_rel", "class_vs_c1",
    "tide_level", "tide_slope", "is_night", "is_morn", "rno_norm", "grade_p",
    # [102:108] v6 Live-only exhibition-course aligned slit/exh/F & wind-course interactions
    "pv_exh_vs_pvin", "pv_exh_vs_pvout", "pv_in_has_f", "pv_slit_edge", "pv_hw_x_dash", "pv_ws_x_c1",
]
# Only these 9 of 108 features depend on target t in (win, top2, top3); the other 99 are identical across targets.
TARGET_VARYING_COLS = (1, 2, 3, 7, 8, 9, 34, 37, 49)
TARGET_VARYING_POS = {col: idx for idx, col in enumerate(TARGET_VARYING_COLS)}
EXH_COLS = {23, 24, 25, 50, 51, 52, 56}
PV_COLS = set(range(73, 93)) | set(range(102, 108))
PRE_COLS = [i for i in range(len(FEATURES)) if i not in (EXH_COLS | PV_COLS)]
LIVE_COLS = list(range(len(FEATURES)))
EXH_MISSING_IDX = 25
ABLATION_MODELS = (("baseline", 1), ("racer_venue_course", 17), ("motor", 20))
SERIES_PTS = {"1": 10.0, "2": 8.0, "3": 6.0, "4": 4.0, "5": 2.0, "6": 1.0}
HIGH_CLASS_KEYWORDS = ("優勝", "準優", "ドリーム", "選抜", "特選", "特別")
ZERO = (0, 0, 0, 0)
EMPTY = ([0, 0, 0, 0, 0.17],) * 3
DEFAULT_RECENT = [0.0, 0.0, 0.0, 0.17, 0.0]
DEFAULT_TACTICAL = [0.55, 0.54, 0.11, 0.10, 0.05]
DEFAULT_RACE_META = [0, None, None, None, None, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]


def _mask_to_rows(mask):
    """Convert a contiguous boolean mask into a zero-copy slice when possible."""
    if isinstance(mask, slice):
        return mask
    idx = np.flatnonzero(mask)
    if len(idx) == 0:
        return slice(0, 0)
    lo, hi = int(idx[0]), int(idx[-1]) + 1
    if hi - lo == len(idx):
        return slice(lo, hi)
    return mask


class CompactFeatureTensor:
    """Memory-compact representation of (N, 6, 3, F) float32 features without duplicating shared columns."""

    def __init__(self, x0, x_t):
        self.x0 = x0  # (N, 6, F) float32 for target=0
        self.x_t = x_t  # (N, 6, 2, len(TARGET_VARYING_COLS)) float64 for targets 1, 2

    def __len__(self):
        return len(self.x0)

    def slice_rows(self, rows):
        rows = _mask_to_rows(rows)
        return CompactFeatureTensor(self.x0[rows], self.x_t[rows])

    def _norm_cols(self, cols):
        if isinstance(cols, slice):
            return list(range(*cols.indices(self.x0.shape[2])))
        return list(cols)

    def course_target_cols(self, course, target, cols, dtype=np.float64):
        col_list = self._norm_cols(cols)
        out = np.ascontiguousarray(self.x0[:, course, :][:, col_list], dtype=dtype)
        if target > 0:
            t_idx = target - 1
            for out_pos, col in enumerate(col_list):
                tv_pos = TARGET_VARYING_POS.get(col)
                if tv_pos is not None:
                    out[:, out_pos] = self.x_t[:, course, t_idx, tv_pos]
        return out

    def win_cols(self, cols, dtype=np.float64):
        col_list = self._norm_cols(cols)
        return np.ascontiguousarray(self.x0[:, :, :][:, :, col_list], dtype=dtype)

    def chunk_3t(self, start, stop, cols, dtype=np.float64):
        col_list = self._norm_cols(cols)
        base = self.x0[start:stop, :, :][:, :, col_list]
        out = np.empty((stop - start, 6, 3, len(col_list)), dtype=dtype)
        out[:, :, 0, :] = base
        out[:, :, 1, :] = base
        out[:, :, 2, :] = base
        for out_pos, col in enumerate(col_list):
            tv_pos = TARGET_VARYING_POS.get(col)
            if tv_pos is not None:
                out[:, :, 1, out_pos] = self.x_t[start:stop, :, 0, tv_pos]
                out[:, :, 2, out_pos] = self.x_t[start:stop, :, 1, tv_pos]
        return out

    def exh_present_count(self):
        return (self.x0[:, :, EXH_MISSING_IDX] == 0).sum(axis=1)



def effective_live_courses(slots):
    """Return 0-indexed live courses: manual override if any slot[1]!=slot[0], else valid exhibition pv[0]."""
    if any(s[1] != s[0] for s in slots):
        return [s[1] - 1 for s in slots]
    pvs = [s[11] if (len(s) > 11 and s[11] is not None) else None for s in slots]
    if any(p is not None and p[0] in (1, 2, 3, 4, 5, 6) for p in pvs):
        pv_c = [
            p[0] - 1 if (p is not None and p[0] in (1, 2, 3, 4, 5, 6)) else (slots[i][1] - 1)
            for i, p in enumerate(pvs)
        ]
        if len(set(pv_c)) == 6:
            return pv_c
    return [s[1] - 1 for s in slots]


def season(day):
    return SEASONS[(day.month % 12) // 3]


def meet_grade(title, genders, grade_number=None):
    if grade_number == 1:
        return "SG"
    if grade_number in (2, 6):
        return "G1"
    if re.search(r"\bSG\b|グランプリ|ボートレースダービー|全日本選手権|オーシャンカップ|ボートレースメモリアル|ボートレースクラシック|グランドチャンピオン|チャレンジカップ|ボートレースオールスター", title or "", re.I):
        return "SG"
    if re.search(r"G[ⅠI1]|開設.{0,5}周年記念|地区選手権|ヤングダービー|名人戦|マスターズチャンピオン", title or "", re.I):
        return "G1"
    if re.search(r"女子|レディース|オールレディース|ヴィーナス|クイーンズ", title or "") or genders == ["F"] * 6:
        return "women"
    return "general"


def resolve_grade_p(grade_number, grade="general"):
    if grade_number in (1, 2, 6):
        return 1.0
    if grade_number in (3, 4):
        return 0.5
    if grade_number is None:
        return 1.0 if grade in ("SG", "G1") else 0.0
    return 0.0


def resolve_ext_weight_age(model_version, has_openapi, openapi_weight, openapi_age, b_weight, b_age, fan_age):
    if model_version >= 7 and (b_weight is not None or b_age is not None):
        return b_weight, (b_age if b_age is not None else fan_age)
    if has_openapi:
        return openapi_weight, (openapi_age if openapi_age is not None else fan_age)
    return None, fan_age


def is_high_class_subtitle(sub):
    return 1 if (sub and any(k in sub for k in HIGH_CLASS_KEYWORDS)) else 0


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


def vector(slot, race_context, model_context, target, use_exhibition=True, *, priors=PRIOR):
    """Legacy v3 26-feature per-boat vector (retained for backwards-safe model verification)."""
    frame, course, motor, exhibition, hull = slot[:5]
    racer, venue, seasonal, local, history, home, grade, wind, wave = model_context[:9]
    prior = priors[course - 1, target]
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


def race_features(slots, contexts, use_exhibition=True, *, priors=PRIOR):
    """Build v5 93-feature tensor of shape (6, 3, 93). Indices 0..57 remain identical to v4.

    Slot schema (len 5, 10, or 12):
      [0..4]:  frame, course, motor, exh, hull
      [5..9]:  progNatWr, progNat2r, progLocWr, progLoc2r, series
      [10]:    ext = [flying, late, avgSt, natTop3, locTop3, motorTop3, boatTop3, weight, age] or None
      [11]:    pv  = [pvCourse, pvSt, tilt, weightAdj, hasProp, nParts] or None
    Context schema (len 9, 12, or 13):
      [0..11]: exact v4 context
      [12]:    raceMeta = [isHighClass, pvWind, pvWindDir, pvWave, pvWaterTemp]
    """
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

    recents = [c[9] if len(c) > 9 and c[9] is not None else DEFAULT_RECENT for c in contexts]
    tacticals = [c[10] if len(c) > 10 and c[10] is not None else DEFAULT_TACTICAL for c in contexts]
    directs = [c[11] if len(c) > 11 and c[11] is not None else ZERO for c in contexts]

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
            logit(shrunk(contexts[i][0][0][1], t, priors[slots[i][1] - 1, t], 24)) - logit(priors[slots[i][1] - 1, t])
            for t in range(3)
        ]
        for i in range(6)
    ]
    mean_c_logits = [sum(c_logits[i][t] for i in range(6)) / 6.0 for t in range(3)]
    motor_abs_all = [(s[2] - 35.0) / 10.0 if s[2] is not None else 0.0 for s in slots]
    c1_pwr = prog_wrs[c1_idx] if c1_idx is not None else mean_prog_wr

    # v5 Extended Program aggregates [58:73]
    exts = [s[10] if (len(s) > 10 and s[10] is not None) else None for s in slots]
    flyings = [min(2.0, float(e[0])) if (e and e[0] is not None) else 0.0 for e in exts]
    lates = [min(2.0, float(e[1])) if (e and e[1] is not None) else 0.0 for e in exts]
    avg_sts = [float(e[2]) if (e and e[2] is not None and 0.05 <= e[2] <= 0.40) else None for e in exts]
    valid_ast = [v for v in avg_sts if v is not None]
    mean_ast = sum(valid_ast) / len(valid_ast) if valid_ast else 0.17

    nat3s = [float(e[3]) if (e and e[3] is not None and e[3] > 0) else None for e in exts]
    valid_n3 = [v for v in nat3s if v is not None]
    mean_n3 = sum(valid_n3) / len(valid_n3) if valid_n3 else 50.0

    mot3s = [float(e[5]) if (e and e[5] is not None and e[5] > 0) else None for e in exts]
    valid_m3 = [v for v in mot3s if v is not None]
    mean_m3 = sum(valid_m3) / len(valid_m3) if valid_m3 else 50.0

    weights = [float(e[7]) if (e and e[7] is not None and 40.0 <= e[7] <= 70.0) else None for e in exts]
    valid_wt = [v for v in weights if v is not None]
    mean_wt = sum(valid_wt) / len(valid_wt) if valid_wt else 52.0

    race_meta = contexts[0][12] if (len(contexts[0]) > 12 and contexts[0][12] is not None) else DEFAULT_RACE_META
    is_high_class = 1.0 if race_meta[0] else 0.0
    c1_has_f = 1.0 if (c1_idx is not None and flyings[c1_idx] > 0) else 0.0

    # v6 Racer Class & Non-Stale Race Context [93:102]
    clss = [float(e[9]) if (e and len(e) > 9 and e[9] is not None) else -0.33 for e in exts]
    mean_cls = sum(clss) / 6.0
    c1_cls = clss[c1_idx] if c1_idx is not None else mean_cls
    tide_lv = float(race_meta[5]) if (len(race_meta) > 5 and race_meta[5] is not None) else 0.0
    tide_slope = float(race_meta[6]) if (len(race_meta) > 6 and race_meta[6] is not None) else 0.0
    is_night = float(race_meta[7]) if (len(race_meta) > 7 and race_meta[7] is not None) else 0.0
    is_morn = float(race_meta[8]) if (len(race_meta) > 8 and race_meta[8] is not None) else 0.0
    rno_norm = float(race_meta[9]) if (len(race_meta) > 9 and race_meta[9] is not None) else 0.0
    grade_p = float(race_meta[10]) if (len(race_meta) > 10 and race_meta[10] is not None) else 0.0

    # v5 Live Beforeinfo aggregates [73:93] (strictly zero when use_exhibition=False!)
    pvs = [s[11] if (use_exhibition and len(s) > 11 and s[11] is not None) else None for s in slots]
    has_pv = any(p is not None and (p[0] is not None or p[1] is not None or p[2] is not None) for p in pvs)
    pv_courses = [
        p[0] if (has_pv and p and p[0] in (1, 2, 3, 4, 5, 6)) else slots[i][0]
        for i, p in enumerate(pvs)
    ]
    pv_c1_moved_out = 1.0 if (has_pv and pv_courses[0] != 1) else 0.0
    pv_any_moved_in = 1.0 if (has_pv and any(pv_courses[k] < slots[k][0] for k in range(6))) else 0.0
    pv_by_course = {pv_courses[k]: k for k in range(6)}

    # v6 Permutation-safe pre-race courses for [102:108]
    pv_c_perm = pv_courses if len(set(pv_courses)) == 6 else [slots[k][0] for k in range(6)]
    pv_perm_by_c = {pv_c_perm[k]: k for k in range(6)}

    pv_sts_raw = [
        max(-0.10, min(0.40, float(p[1]))) if (has_pv and p and p[1] is not None) else None
        for p in pvs
    ]
    valid_pst = [v for v in pv_sts_raw if v is not None]
    mean_pst = sum(valid_pst) / len(valid_pst) if valid_pst else 0.10

    pv_tilts = [float(p[2]) if (has_pv and p and p[2] is not None) else 0.0 for p in pvs]
    mean_tilt = sum(pv_tilts) / 6.0 if has_pv else 0.0

    pv_ws = 0.0
    pv_wv = 0.0
    pv_hw = 0.0
    pv_tw = 0.0
    pv_wat = 0.0
    if use_exhibition:
        ws, wd, wv, wat = race_meta[1], race_meta[2], race_meta[3], race_meta[4]
        if ws is not None:
            pv_ws = (ws - 3.0) / 3.0
            if wd is not None and wd != 17:
                if 11 <= wd <= 15:
                    pv_hw = ws / 5.0
                elif 3 <= wd <= 7:
                    pv_tw = ws / 5.0
        if wv is not None:
            pv_wv = (wv - 2.0) / 3.0
        if wat is not None and 0.0 <= wat <= 40.0:
            pv_wat = (wat - 18.0) / 10.0

    out = []
    for i, (slot, ctx) in enumerate(zip(slots, contexts)):
        frame, course, motor, exh, hull = slot[:5]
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

        # Extended program per-boat [58:73]
        e = exts[i]
        inside_has_f = 1.0 if (in_idx is not None and flyings[in_idx] > 0) else 0.0
        ast = avg_sts[i]
        n3 = nat3s[i]
        l3 = float(e[4]) if (e and e[4] is not None and e[4] > 0) else None
        m3 = mot3s[i]
        b3 = float(e[6]) if (e and e[6] is not None and e[6] > 0) else None
        wt = weights[i]
        age = float(e[8]) if (e and e[8] is not None and 15 <= e[8] <= 80) else None

        ext_tail = [
            flyings[i],
            c1_has_f,
            inside_has_f,
            lates[i],
            (0.17 - ast) * 10.0 if ast is not None else 0.0,
            (mean_ast - ast) * 10.0 if ast is not None else 0.0,
            (n3 - 50.0) / 20.0 if n3 is not None else 0.0,
            (n3 - mean_n3) / 20.0 if n3 is not None else 0.0,
            (l3 - 50.0) / 20.0 if l3 is not None else 0.0,
            (m3 - 50.0) / 20.0 if m3 is not None else 0.0,
            (m3 - mean_m3) / 20.0 if m3 is not None else 0.0,
            (b3 - 50.0) / 20.0 if b3 is not None else 0.0,
            (mean_wt - wt) / 3.0 if wt is not None else 0.0,
            (age - 38.0) / 10.0 if age is not None else 0.0,
            is_high_class,
        ]

        # Live beforeinfo per-boat [73:93]
        p = pvs[i]
        if has_pv and p is not None:
            pc = pv_courses[i]
            pst = pv_sts_raw[i]
            pv_in = pv_by_course.get(pc - 1) if pc > 1 else None
            pv_out = pv_by_course.get(pc + 1) if pc < 6 else None
            pst_in = (pv_sts_raw[pv_in] - pst) * 10.0 if (pst is not None and pv_in is not None and pv_sts_raw[pv_in] is not None) else 0.0
            pst_out = (pst - pv_sts_raw[pv_out]) * 10.0 if (pst is not None and pv_out is not None and pv_sts_raw[pv_out] is not None) else 0.0
            pv_tail = [
                1.0 if pc != frame else 0.0,
                float(frame - pc),
                pv_c1_moved_out,
                pv_any_moved_in,
                (0.10 - pst) * 10.0 if pst is not None else 0.0,
                1.0 if (pst is not None and pst < 0.0) else 0.0,
                (mean_pst - pst) * 10.0 if pst is not None else 0.0,
                pst_in,
                pst_out,
                pv_tilts[i],
                1.0 if pv_tilts[i] >= 0.5 else 0.0,
                pv_tilts[i] - mean_tilt,
                float(p[3]) if p[3] is not None else 0.0,
                1.0 if p[4] else 0.0,
                min(3.0, float(p[5])) if p[5] is not None else 0.0,
                pv_ws,
                pv_wv,
                pv_hw,
                pv_tw,
                pv_wat,
            ]
        else:
            pv_tail = [0.0] * 15 + [pv_ws, pv_wv, pv_hw, pv_tw, pv_wat]

        # v6 [93:102] Pre+Live context + [102:108] Live-only pv-course interactions
        v6_pre_tail = [
            clss[i],
            clss[i] - mean_cls,
            clss[i] - c1_cls,
            tide_lv,
            tide_slope,
            is_night,
            is_morn,
            rno_norm,
            grade_p,
        ]
        if use_exhibition:
            pc_p = pv_c_perm[i]
            pvin_i = pv_perm_by_c.get(pc_p - 1) if pc_p > 1 else None
            pvout_i = pv_perm_by_c.get(pc_p + 1) if pc_p < 6 else None
            pv_exh_in = (exhs[pvin_i] - exh) * 10.0 if (has_exh and pvin_i is not None and exhs[pvin_i] is not None) else 0.0
            pv_exh_out = (exh - exhs[pvout_i]) * 10.0 if (has_exh and pvout_i is not None and exhs[pvout_i] is not None) else 0.0
            pv_in_f = 1.0 if (pvin_i is not None and flyings[pvin_i] > 0) else 0.0
            pv_st_in_p = (
                (pv_sts_raw[pvin_i] - pv_sts_raw[i]) * 10.0
                if (has_pv and pv_sts_raw[i] is not None and pvin_i is not None and pv_sts_raw[pvin_i] is not None)
                else 0.0
            )
            pv_slit = 0.5 * pv_exh_in + 0.5 * pv_st_in_p
            v6_pv_tail = [
                pv_exh_in,
                pv_exh_out,
                pv_in_f,
                pv_slit,
                pv_hw if pc_p >= 4 else 0.0,
                pv_ws if pc_p == 1 else 0.0,
            ]
        else:
            v6_pv_tail = [0.0] * 6

        direct = directs[i]
        boat_rows = []
        for t in range(3):
            prior = priors[course - 1, t]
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
                # [58:73] Extended program + [73:93] Live beforeinfo + [93:108] v6 features
                *ext_tail,
                *pv_tail,
                *v6_pre_tail,
                *v6_pv_tail,
                *(slots[i][12] if len(slots[i]) > 12 else ()),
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

    def age_at(self, reg, day):
        return next((row[6] for row in reversed(self.racers.get(reg, ())) if row[11] <= day), None)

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

    def context(self, fan, day, jcd, r, grade, course, frame, race_meta=None):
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
            list(race_meta) if race_meta is not None else list(DEFAULT_RACE_META),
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


REFUND_FINISH_PREFIXES = ("F", "L", "K")


def joined_race(program, result, counters):
    if not program:
        counters["without_program"] += 1
        return None
    b = {r[1]: r for r in program["boats"]}
    k = {r[1]: r for r in result["boats"]}
    if b.keys() != k.keys() or len(b) != 6:
        counters["not_exact_join"] += 1
        return None
    if any(isinstance(r[2], str) and r[2].startswith(REFUND_FINISH_PREFIXES) for r in k.values()):
        counters["refund_race"] += 1
        return None
    places = Counter(r[2] for r in k.values())
    if any(places[rank] != 1 for rank in (1, 2, 3)):
        counters["without_clear_finish"] += 1
        return None
    return sorted(b.values()), k


def load_tides(db):
    return {
        (iso, jcd): json.loads(raw)
        for iso, jcd, raw in db.execute("SELECT race_date, jcd, payload FROM archive WHERE kind='T'")
    }


def unpack_enrichment(entries, p_rec, rno=6, t_arr=None, *, grade="general", model_version=6, age_lookup=None):
    """Align strictly pre-race kind='P' enrichment + kind='T' tide + B-file class to sorted entries."""
    cl_str = p_rec.get("cl") if p_rec else None
    cl_hr = int(cl_str[:2]) if (cl_str and len(cl_str) >= 2 and cl_str[:2].isdigit()) else 14
    is_night = 1.0 if cl_hr >= 18 else 0.0
    is_morn = 1.0 if cl_hr <= 11 else 0.0
    rno_norm = (rno - 6.5) / 5.5
    gp_raw = p_rec.get("g") if p_rec else None
    grade_p = resolve_grade_p(gp_raw, grade)
    if t_arr and 0 <= cl_hr < 24 and t_arr[cl_hr] is not None:
        tlv = round(float(t_arr[cl_hr]), 4)
        h_prev = max(0, cl_hr - 1)
        h_next = min(23, cl_hr + 1)
        tslp = round(float(t_arr[h_next] - t_arr[h_prev]), 4) if (t_arr[h_prev] is not None and t_arr[h_next] is not None) else 0.0
    else:
        tlv, tslp = 0.0, 0.0

    p_by_reg = {row[1]: row for row in (p_rec.get("b") or []) if len(row) >= 18} if p_rec else {}
    exts, pvs = [], []
    for r in entries:
        cls_ord = CLASS_MAP.get(r[3], -0.33)
        pb = p_by_reg.get(r[1])
        b_age = r[13] if len(r) >= 15 else None
        b_weight = r[14] if len(r) >= 15 else None
        fan_age = age_lookup(r[1]) if age_lookup is not None else None
        ext_w, ext_a = resolve_ext_weight_age(
            model_version,
            pb is not None,
            pb[3] if pb else None,
            pb[2] if pb else None,
            b_weight,
            b_age,
            fan_age,
        )
        if pb:
            exts.append([pb[4], pb[5], pb[6], pb[7], pb[8], pb[9], pb[10], ext_w, ext_a, cls_ord])
            pvs.append([pb[11], pb[12], pb[14], pb[15], pb[16], pb[17]])
        else:
            exts.append([None, None, None, None, None, None, None, ext_w, ext_a, cls_ord])
            pvs.append(None)
    pv_env = (p_rec.get("pv") if p_rec else None) or [None] * 6
    race_meta = [
        is_high_class_subtitle(p_rec.get("sub")) if (p_rec and p_by_reg) else 0,
        pv_env[0], pv_env[1], pv_env[2], pv_env[5],
        tlv, tslp, is_night, is_morn, rno_norm, grade_p,
    ]
    return exts, pvs, race_meta


def dataset(db, fan, cutoff, base_end, promotion_start=None, *, version=6):
    tides = load_tides(db)
    verified = []
    pre_alternatives = {}
    snapshots = {source: observations(db, f"boat_{source}", promotion_start, "9999-12-31")
                 for source in ("B", "P", "T")} if promotion_start else {}
    max_races = int(db.execute("SELECT COUNT(*) FROM archive WHERE kind='K'").fetchone()[0])
    n_feat = len(FEATURES) + (len(ratings.FEATURES) if version == 7 else 0)
    n_tv = len(TARGET_VARYING_COLS)
    x0 = np.empty((max_races, 6, n_feat), dtype=np.float64)
    x_t = np.empty((max_races, 6, 2, n_tv), dtype=np.float64)
    labels = np.empty((max_races, 6), dtype=np.int64)
    pv_courses = np.empty((max_races, 6), dtype=np.int64)
    n_valid = 0
    venue_ids, course1 = [], []
    query = """SELECT k.race_date,k.jcd,k.rno,k.payload,b.payload,p.payload FROM archive k
               LEFT JOIN archive b ON b.kind='B' AND (b.race_date,b.jcd,b.rno)=(k.race_date,k.jcd,k.rno)
               LEFT JOIN archive p ON p.kind='P' AND (p.race_date,p.jcd,p.rno)=(k.race_date,k.jcd,k.rno)
               WHERE k.kind='K' ORDER BY k.race_date,k.jcd,k.rno"""
    history = History()
    tracker = ratings.DisentangledRatingTracker() if version == 7 else None
    dates = []
    examples = {}
    counters = defaultdict(int)
    for iso, group in groupby(db.execute(query), lambda r: r[0]):
        day = date.fromisoformat(iso)
        results = []
        rating_updates = []
        if tracker:
            for venue, entries_for_day in ratings.venue_programs(db, iso).items():
                tracker.begin_venue_day(venue, day, entries_for_day)
        for _, jcd, rno, raw, b, p_raw in group:
            result = json.loads(raw)
            results.append((jcd, result))
            program = json.loads(b) if b else None
            join = joined_race(program, result, counters)
            if not join:
                continue
            entries, finish = join
            if tracker:
                rating_updates.append((jcd, entries, finish))
            if sum(f[4] is not None for f in finish.values()) < 2:
                counters["without_exhibition"] += 1
            p_rec = json.loads(p_raw) if p_raw else None
            if p_rec:
                counters["with_enrichment"] += 1
            grade = meet_grade(program["title"], [fan.racer(r[1], r[0], iso)[2] for r in entries],
                               grade_number=p_rec.get("g") if p_rec else None)
            t_arr = tides.get((iso, jcd))
            if t_arr:
                counters["with_tide"] += 1
            age_fn = lambda reg, _iso=iso: fan.age_at(reg, _iso)
            exts, pvs, race_meta = unpack_enrichment(
                entries, p_rec, rno=rno, t_arr=t_arr,
                grade=grade, model_version=version, age_lookup=age_fn,
            )
            slots = [
                [r[0], r[0], r[5], finish[r[1]][4], r[7], r[9], r[10], r[11], r[12], r[8], exts[i], pvs[i]]
                for i, r in enumerate(entries)
            ]
            # Same-race K course, ST, weather, payout and finish are never predictors.
            # K exhibition times and P beforeinfo are observations made before the start.
            # Deterministically mask partial exhibition / beforeinfo / ext-program in training
            # so manual browser inputs stay accurately calibrated.
            if tracker:
                live_header = program.get("header") or (p_rec.get("sub") if p_rec else "") or ""
                supplemental = ratings.race_features(entries, live_header,
                    lambda reg: fan.racer(reg, 1, iso)[2], tracker.racer, lambda no: tracker.motor(jcd, no, day),
                    mask_motor=iso < base_end and n_valid % 10 == 0)
                for i, slot in enumerate(slots):
                    slot.append(supplemental[i])
                if iso < base_end and n_valid % 2 == 0:
                    # Train on the same B-only context available before any preview publication.
                    b_grade = meet_grade(program["title"], [fan.racer(r[1], r[0], iso)[2] for r in entries])
                    ext_b, _, meta_b = unpack_enrichment(
                        entries, {"cl": program.get("deadline")}, rno,
                        grade=b_grade, model_version=version, age_lookup=age_fn,
                    )
                    b_sup = ratings.race_features(entries, program.get("header", ""),
                        lambda reg: fan.racer(reg, 1, iso)[2], tracker.racer, lambda no: tracker.motor(jcd, no, day),
                        mask_motor=iso < base_end and n_valid % 10 == 0)
                    only_b = [[*slot[:3], None, *slot[4:10], ext_b[i], None, b_sup[i]]
                              for i, slot in enumerate(slots)]
                    context_b = [history.context(fan, day, jcd, r[1], b_grade, r[0], r[0], meta_b) for r in entries]
                    alternate = np.asarray(race_features(only_b, context_b, use_exhibition=False), dtype=np.float64)
                    pre_alternatives[n_valid] = (alternate[:, 0, :], alternate[:, 1:, TARGET_VARYING_COLS])
            if iso < base_end:
                idx = n_valid
                if idx % 8 == 0:
                    count = 2 + (idx // 8) % 4
                    start = (idx // 32) % 6
                    slots = [s if (i - start) % 6 < count else [*s[:3], None, *s[4:]] for i, s in enumerate(slots)]
                elif idx % 8 == 4:
                    # Simulate manual exhibition-only input (beforeinfo unavailable; keep pre-race tide/time/rno)
                    slots = [[*s[:11], None, *s[12:]] for s in slots]
                    race_meta = [race_meta[0], None, None, None, None, *race_meta[5:]]
                elif idx % 12 == 6:
                    # Simulate manual lineup without extended program stats
                    slots = [[*s[:10], None, *s[11:]] for s in slots]
            contexts = [history.context(fan, day, jcd, r[1], grade, r[0], r[0], race_meta) for r in entries]
            if n_valid >= len(x0):
                new_cap = max(len(x0) + 1024, int(len(x0) * 1.2))
                x0 = np.resize(x0, (new_cap, 6, n_feat))
                x_t = np.resize(x_t, (new_cap, 6, 2, n_tv))
                labels = np.resize(labels, (new_cap, 6))
                pv_courses = np.resize(pv_courses, (new_cap, 6))
            rf = race_features(slots, contexts, use_exhibition=True)
            for bi in range(6):
                row0, row1, row2 = rf[bi]
                x0[n_valid, bi] = row0
                for ti, col in enumerate(TARGET_VARYING_COLS):
                    x_t[n_valid, bi, 0, ti] = row1[col]
                    x_t[n_valid, bi, 1, ti] = row2[col]
            if snapshots and promotion_start <= iso:
                race_key = (iso, jcd, rno)
                deadline = jst_deadline_utc(iso, program.get("deadline"))
                b_rows = snapshots["B"].get(race_key, ())
                before = observed_before(b_rows, deadline)
                if before and [(b[0], b[1]) for b in before["boats"]] == [(r[0], r[1]) for r in entries]:
                    preview = observed_before(snapshots["P"].get(race_key, ()), deadline)
                    if preview and [(b[0], b[1]) for b in preview["b"]] != [(r[0], r[1]) for r in entries]:
                        preview = None
                    tide = observed_before(snapshots["T"].get((iso, jcd, 0), ()), deadline, require_deadline=False)
                    # No same-race result fields enter this replay, including K exhibition times.
                    card = before["boats"]
                    pre_info = {**(preview or {}), "cl": before["deadline"]}
                    live_grade = meet_grade(
                        before["title"], [fan.racer(r[1], r[0], iso)[2] for r in card],
                        grade_number=preview.get("g") if preview else None,
                    )
                    ext, pv, meta = unpack_enrichment(
                        card, pre_info, rno=rno, t_arr=tide,
                        grade=live_grade, model_version=version, age_lookup=age_fn,
                    )
                    exhibit = {b[1]: b[13] for b in preview["b"]} if preview else {}
                    captured = [[r[0], r[0], r[5], exhibit.get(r[1]), r[7], r[9], r[10], r[11], r[12], r[8], ext[i], pv[i]]
                                for i, r in enumerate(card)]
                    state = [history.context(fan, day, jcd, r[1], live_grade, r[0], r[0], meta) for r in card]
                    pre_grade = meet_grade(before["title"], [fan.racer(r[1], r[0], iso)[2] for r in card])
                    pre_ext, _, pre_meta = unpack_enrichment(
                        card, {"cl": before["deadline"]}, rno=rno,
                        grade=pre_grade, model_version=version, age_lookup=age_fn,
                    )
                    pre_slots = [[*slot[:3], None, *slot[4:10], pre_ext[i], None] for i, slot in enumerate(captured)]
                    pre_state = [history.context(fan, day, jcd, r[1], pre_grade, r[0], r[0], pre_meta) for r in card]
                    if tracker:
                        pre_sup = ratings.race_features(card, before.get("header", ""),
                            lambda reg: fan.racer(reg, 1, iso)[2], tracker.racer, lambda no: tracker.motor(jcd, no, day))
                        live_sup = ratings.race_features(card, before.get("header") or (preview.get("sub") if preview else "") or "",
                            lambda reg: fan.racer(reg, 1, iso)[2], tracker.racer, lambda no: tracker.motor(jcd, no, day))
                        for i, (pre_slot, live_slot) in enumerate(zip(pre_slots, captured)):
                            pre_slot.append(pre_sup[i])
                            live_slot.append(live_sup[i])
                    pre_rows = np.asarray(race_features(pre_slots, pre_state, use_exhibition=False), dtype=np.float64)
                    live_rows = (np.asarray(race_features(captured, state, use_exhibition=True), dtype=np.float64)
                                 if sum(slot[3] is not None for slot in captured) >= 3 else None)
                    verified.append((n_valid, pre_rows, effective_live_courses(captured), live_rows))
            labels[n_valid] = [finish[r[1]][2] if isinstance(finish[r[1]][2], int) else 7 for r in entries]
            dates.append(iso)
            venue_ids.append(jcd)
            inside = [i for i, entry in enumerate(entries) if finish[entry[1]][3] == 1]
            course1.append(inside[0] if len(inside) == 1 else -1)
            pv_courses[n_valid] = effective_live_courses(slots)
            n_valid += 1
            if iso >= cutoff and jcd not in examples and len(examples) < 5:
                examples[jcd] = (slots, contexts)
        # Evaluation reproduces production: freeze within the race day and roll only afterward.
        for jcd, result in results:
            history.add(fan, day, jcd, result)
        if tracker:
            for jcd, entries, finish in rating_updates:
                tracker.update(jcd, day, entries, finish)
    x_compact = CompactFeatureTensor(x0[:n_valid], x_t[:n_valid])
    x_compact.pre_alternatives = pre_alternatives
    x_compact.venues = np.asarray(venue_ids, dtype=int)
    x_compact.actual_course1 = np.asarray(course1, dtype=int)
    labels_out = labels[:n_valid]
    pv_out = pv_courses[:n_valid]
    dates_out = np.array(dates)
    return (
        x_compact,
        labels_out,
        dates_out,
        pv_out,
        counters,
        examples,
        verified,
    ) if promotion_start else (
        x_compact, labels_out, dates_out,
        pv_out, counters, examples,
    )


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


def export_trees(booster, scale_leaves=1.0):
    """Serialize LightGBM trees into compact exact-threshold arrays [feat, thresh, left, right, vals]."""
    dump = booster.dump_model(num_iteration=booster.best_iteration)
    trees = []
    for info in dump["tree_info"]:
        feat, thresh, left, right, vals = [], [], [], [], []

        def walk(node):
            if "leaf_value" in node:
                idx = len(vals)
                vals.append(round(float(node["leaf_value"]) * scale_leaves, 7))
                return -(idx + 1)
            idx = len(feat)
            feat.append(int(node["split_feature"]))
            thresh.append(float(node["threshold"]))
            left.append(0)
            right.append(0)
            left[idx] = walk(node["left_child"])
            right[idx] = walk(node["right_child"])
            return idx

        walk(info["tree_structure"])
        trees.append([feat, thresh, left, right, vals])
    return trees


def eval_trees_batch(trees, x_mat):
    """Vectorized float64 evaluation of exported trees (identical semantics to JS evalTrees)."""
    n = len(x_mat)
    if not trees:
        return np.zeros(n, dtype=np.float64)
    out = np.zeros(n, dtype=np.float64)
    for feat, thresh, left, right, vals in trees:
        nodes = np.zeros(n, dtype=np.int32)
        f_arr = np.asarray(feat, dtype=np.int32)
        t_arr = np.asarray(thresh, dtype=np.float64)
        l_arr = np.asarray(left, dtype=np.int32)
        r_arr = np.asarray(right, dtype=np.int32)
        v_arr = np.asarray(vals, dtype=np.float64)
        active = np.arange(n)
        while len(active):
            cur = nodes[active]
            go_left = x_mat[active, f_arr[cur]] <= t_arr[cur]
            nxt = np.where(go_left, l_arr[cur], r_arr[cur])
            done = nxt < 0
            if np.any(done):
                out[active[done]] += v_arr[-nxt[done] - 1]
            active = active[~done]
            nodes[active] = nxt[~done]
    return out


def eval_trees_row(trees, row):
    """Single-boat float64 tree evaluation (bit-for-bit mirror of JS evalTrees)."""
    if not trees:
        return 0.0
    total = 0.0
    for feat, thresh, left, right, vals in trees:
        node = 0
        while node >= 0:
            node = left[node] if row[feat[node]] <= thresh[node] else right[node]
        total += vals[-node - 1]
    return total


# Use a shared binary grid for new trees so small Python/JS floating-point
# differences do not destabilize splits near zero. Match the float32 training
# tensor as well, making tree evaluation use the same representation.
# Serialize the scale on each tree payload; older models keep raw inputs.
GBDT_FEATURE_SCALE = 1 << 20


def quantize_tree_features(values, scale):
    snapped = np.floor(np.asarray(values, dtype=np.float64) * scale + 0.5) / scale
    return snapped.astype(np.float32).astype(np.float64)


def build_gbdt_matrix(x_slice, cols, feature_scale=None, out_dtype=np.float64):
    """Flatten (N, 6, F) with leading course index [0..5] into (N*6, 1+len(cols))."""
    n = len(x_slice)
    n_cols = len(cols)
    out = np.empty((n * 6, 1 + n_cols), dtype=out_dtype)
    if n == 0:
        return out
    out[:, 0] = np.tile(np.arange(6, dtype=out_dtype), n)
    src = x_slice.x0 if isinstance(x_slice, CompactFeatureTensor) else x_slice[:, :, 0, :]
    chunk_size = 4096
    for start in range(0, n, chunk_size):
        stop = min(n, start + chunk_size)
        chunk = np.asarray(src[start:stop, :, :][:, :, cols], dtype=np.float64)
        if feature_scale is not None:
            chunk = quantize_tree_features(chunk, feature_scale)
        out[start * 6:stop * 6, 1:] = chunk.reshape((stop - start) * 6, n_cols)
    return out


def scale_trees(trees, factor):
    if factor == 1.0:
        return trees
    return [[f, t, l, r, [round(v * factor, 7) for v in vals]] for f, t, l, r, vals in trees]


def fit_residual_gbdt_softmax(x_tr, y_tr, init_tr, x_es, y_es, init_es, cols,
                              n_trees=100, max_depth=3, num_leaves=7, lr=0.05, l2=15.0,
                              min_child=200, seed=42, scale_leaves=1.0, datasets=None):
    """Fit a compact Residual LightGBM optimizing exact 6-boat softmax cross-entropy on top of CondLogit."""
    import lightgbm as lgb

    def softmax_obj(preds, ds):
        y = ds.get_label().reshape(-1, 6)
        p = softmax(preds.reshape(-1, 6), axis=1)
        grad = (p - y).ravel()
        hess = np.maximum(1e-4, (p * (1.0 - p))).ravel()
        return grad, hess

    def softmax_eval(preds, ds):
        y = ds.get_label().reshape(-1, 6)
        z = preds.reshape(-1, 6)
        lse = logsumexp(z, axis=1)
        return "race_ce", float(np.mean(lse - (z * y).sum(axis=1))), False

    if datasets is not None:
        dtrain, dval = datasets
    else:
        f_tr = build_gbdt_matrix(x_tr, cols, GBDT_FEATURE_SCALE, out_dtype=np.float32)
        f_es = build_gbdt_matrix(x_es, cols, GBDT_FEATURE_SCALE, out_dtype=np.float32)
        y_tr_bin = (y_tr == 1).astype(np.float64).ravel()
        y_es_bin = (y_es == 1).astype(np.float64).ravel()
        dtrain = lgb.Dataset(f_tr, label=y_tr_bin, init_score=init_tr.astype(np.float64).ravel(), free_raw_data=False)
        dval = lgb.Dataset(f_es, label=y_es_bin, init_score=init_es.astype(np.float64).ravel(), reference=dtrain, free_raw_data=False)
    params = {
        "boosting_type": "gbdt",
        "objective": softmax_obj,
        "max_depth": max_depth,
        "num_leaves": num_leaves,
        "learning_rate": lr,
        "min_child_samples": min_child,
        "reg_lambda": l2,
        "reg_alpha": 1.0,
        "subsample": 0.8,
        "subsample_freq": 1,
        "colsample_bytree": 0.7,
        "verbose": -1,
        "n_jobs": 4,
        "seed": seed,
    }
    booster = lgb.train(
        params, dtrain, num_boost_round=n_trees, valid_sets=[dval],
        feval=softmax_eval, callbacks=[lgb.early_stopping(20, verbose=False)],
    )
    return export_trees(booster, scale_leaves=scale_leaves)


def predict_scores(weights, slots, contexts, mode, priors):
    fixed = context(slots)
    predictions = []
    for slot, ctx in zip(slots, contexts):
        course = slot[1] - 1
        scores = []
        for target, coef in enumerate(weights[course]):
            features = vector(slot, fixed, ctx, target, mode == "live", priors=priors)
            p = logit(priors[course, target]) + np.dot(coef, features[:len(coef)])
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
    version = model.get("version", 3)
    prior = np.asarray(model["prior"], dtype=np.float64)
    if version < 4:
        predictions = []
        for mode, key in (("pre", "pre_race_weights"), ("live", "live_weights")):
            logits = np.array([predict_scores(model[key], slots, contexts, mode, prior)])
            heads = model["rank_heads"][mode]
            predictions.append(rank.distribution(logits, normalize(expit(logits[:, :, 0])), heads))
        return ((1 - fraction) * predictions[0] + fraction * predictions[1])[0]

    pre_courses = np.array([[s[1] - 1 for s in slots]], dtype=np.int64)
    live_courses = np.array([effective_live_courses(slots)], dtype=np.int64)
    predictions = []
    for mode, w_key, ww_key, t_key, c_key, gb_key in (
        ("pre", "pre_race_weights", "pre_win_weights", "pre_win_temp", "pre_cols", "pre_gbdt"),
        ("live", "live_weights", "live_win_weights", "live_win_temp", "live_cols", "live_gbdt"),
    ):
        feature_slots = slots if version >= 7 else [s[:12] for s in slots]
        if version >= 7 and any(len(s) < 13 for s in feature_slots):
            neutral = [*ratings.EMPTY_RACER, *ratings.EMPTY_MOTOR, 0., 0, 0, 0, 0, 0, -.33, 0, 0., 0.]
            feature_slots = [s if len(s) >= 13 else [*s, *([None] * (12 - len(s))), neutral] for s in slots]
        feats = race_features(feature_slots, contexts, use_exhibition=(mode == "live"), priors=prior)
        cols = model[c_key]
        w_bin = model[w_key]
        w_win = model[ww_key]
        temp = model[t_key]
        gbdt = model.get(gb_key) if version >= 5 else None
        alpha = gbdt["alpha"] if (gbdt and gbdt.get("trees")) else 0.0
        trees = gbdt["trees"] if (gbdt and alpha > 0.0) else None
        scores = np.empty((1, 6, 3), dtype=np.float64)
        win_logits = np.empty((1, 6), dtype=np.float64)
        for i, slot in enumerate(slots):
            c = slot[1] - 1
            for t in range(3):
                fvec = feats[i][t]
                scores[0, i, t] = logit(prior[c, t]) + sum(coef * fvec[col] for coef, col in zip(w_bin[c][t], cols))
            fwin = feats[i][0]
            lin = math.log(prior[c, 0]) + sum(coef * fwin[col] for coef, col in zip(w_win[c], cols))
            if trees:
                gb_row = [float(c)] + [fwin[col] for col in cols]
                scale = gbdt.get("feature_scale")
                if scale is not None:
                    gb_row = quantize_tree_features(gb_row, scale)
                lin += alpha * eval_trees_row(trees, gb_row)
            win_logits[0, i] = temp * lin
        win = softmax(win_logits, axis=1)
        if version >= 6:
            crs = live_courses if mode == "live" else pre_courses
            predictions.append(rank.distribution_v5(scores, win_logits, win, model["rank_heads"][mode], courses=crs))
        else:
            predictions.append(rank.distribution_v4(scores, win_logits, win, model["rank_heads"][mode], courses=pre_courses))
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


def daily_breakdown(dates, pre_tickets, live_tickets, places):
    """Per-day compact test accuracy breakdown for eval_history.json seeding."""
    rows = []
    pre_m = rank.marginal(pre_tickets)[:, :, 0]
    live_m = rank.marginal(live_tickets)[:, :, 0]
    for iso in sorted(set(dates.tolist())):
        idx = dates == iso
        y = places[idx]
        n = int(idx.sum())
        if n == 0:
            continue
        p_pre, p_live = pre_m[idx], live_m[idx]
        t_pre, t_live = pre_tickets[idx], live_tickets[idx]
        r_pre, _ = rank.rank_scores(t_pre, y)
        r_live, _ = rank.rank_scores(t_live, y)
        m_pre = metrics(p_pre, y, 0)
        m_live = metrics(p_live, y, 0)
        rows.append({
            "date": iso,
            "races": n,
            "pre_top1": round(m_pre["top1_hit"], 5),
            "live_top1": round(m_live["top1_hit"], 5),
            "pre_t15": round(r_pre["top15_hit"], 5),
            "live_t15": round(r_live["top15_hit"], 5),
            "pre_win_ll": round(m_pre["log_loss"], 5),
            "live_win_ll": round(m_live["log_loss"], 5),
            "pre_3t_ll": round(r_pre["log_loss"], 5),
            "live_3t_ll": round(r_live["log_loss"], 5),
            "pre_auc": round(m_pre["auc"], 5),
            "live_auc": round(m_live["auc"], 5),
        })
    return rows



def venue_drift(dates, venues, tickets, places, actual_course1, predicted_course1, reference=None):
    """Venue diagnostics over the last 30 calendar days of the held-out window."""
    if not len(dates):
        return {}
    last = str(max(dates))
    first = (date.fromisoformat(last) - timedelta(days=29)).isoformat()
    marginal = rank.marginal(tickets)[:, :, 0]
    _, losses = rank.rank_scores(tickets, places, include_bins=False)
    rows = {}
    for venue in range(1, 25):
        key = f"{venue:02d}"
        selected = (venues == venue) & (dates >= first)
        matched = selected & (actual_course1 >= 0) & (actual_course1 == predicted_course1)
        count, matched_count = int(selected.sum()), int(matched.sum())
        row = {"n": count, "n_c1": matched_count, "c1_actual": None, "c1_predicted": None,
               "c1_z": None, "trifecta_ll": None, "reference_ll": None, "alert": False}
        if count:
            row["trifecta_ll"] = round(float(losses[selected].mean()), 5)
        if matched_count:
            inside = actual_course1[matched]
            p = marginal[matched, inside]
            y = places[matched, inside] == 1
            standard_error = float(np.sqrt((p * (1 - p)).sum()))
            row["c1_actual"] = round(float(y.mean()), 5)
            row["c1_predicted"] = round(float(p.mean()), 5)
            if standard_error:
                row["c1_z"] = round(float((y - p).sum() / standard_error), 3)
        previous = (reference or {}).get("venues", {}).get(key, {})
        if count >= 60 and previous.get("n", 0) >= 60:
            row["reference_ll"] = previous.get("trifecta_ll")
        row["alert"] = (row["c1_z"] is not None and abs(row["c1_z"]) >= 2.5) or (
            row["reference_ll"] is not None and row["trifecta_ll"] >= row["reference_ll"] + .10)
        rows[key] = row
    return {"start": first, "end": last, "mode": "exhibition_mixed", "venues": rows}

def db_asset_counts(db):
    counts = dict(db.execute("SELECT kind, COUNT(*) FROM archive GROUP BY kind").fetchall())
    days_by_kind = dict(db.execute("SELECT kind, COUNT(*) FROM ingested GROUP BY kind").fetchall())
    return {
        "k_races": int(counts.get("K", 0)),
        "p_races": int(counts.get("P", 0)),
        "t_venue_days": int(counts.get("T", 0)),
        "o_races": int(counts.get("O", 0)),
        "o_days": int(days_by_kind.get("O", 0)),
    }


def _exh_present_count(x_sub):
    if isinstance(x_sub, CompactFeatureTensor):
        return x_sub.exh_present_count()
    return (x_sub[:, :, 0, EXH_MISSING_IDX] == 0).sum(axis=1)


def _score_bin(x_sub, cols, w_bin, prior_logits, chunk_size=4096):
    n = len(x_sub)
    z = np.empty((n, 6, 3), dtype=np.float64)
    is_compact = isinstance(x_sub, CompactFeatureTensor)
    for start in range(0, n, chunk_size):
        stop = min(n, start + chunk_size)
        if is_compact:
            xr = x_sub.chunk_3t(start, stop, cols, dtype=np.float64)
        else:
            xr = np.ascontiguousarray(x_sub[start:stop][..., cols], dtype=np.float64)
        z[start:stop] = np.einsum("rctf,ctf->rct", xr, w_bin) + prior_logits
    return z


def _score_linear(x_sub, cols, w_bin, w_win, prior_logits, prior_log_win, need_z=True, chunk_size=4096):
    n = len(x_sub)
    z = np.empty((n, 6, 3), dtype=np.float64) if need_z else None
    wl = np.empty((n, 6), dtype=np.float64)
    is_compact = isinstance(x_sub, CompactFeatureTensor)
    for start in range(0, n, chunk_size):
        stop = min(n, start + chunk_size)
        if is_compact:
            if need_z:
                xr = x_sub.chunk_3t(start, stop, cols, dtype=np.float64)
                z[start:stop] = np.einsum("rctf,ctf->rct", xr, w_bin) + prior_logits
                wl[start:stop] = np.einsum("rcf,cf->rc", xr[:, :, 0, :], w_win) + prior_log_win
            else:
                xw = np.ascontiguousarray(x_sub.x0[start:stop, :, :][:, :, cols], dtype=np.float64)
                wl[start:stop] = np.einsum("rcf,cf->rc", xw, w_win) + prior_log_win
        else:
            if need_z:
                xr = np.ascontiguousarray(x_sub[start:stop][..., cols], dtype=np.float64)
                z[start:stop] = np.einsum("rctf,ctf->rct", xr, w_bin) + prior_logits
                wl[start:stop] = np.einsum("rcf,cf->rc", xr[:, :, 0, :], w_win) + prior_log_win
            else:
                xw = np.ascontiguousarray(x_sub[start:stop, :, 0, :][:, :, cols], dtype=np.float64)
                wl[start:stop] = np.einsum("rcf,cf->rc", xw, w_win) + prior_log_win
    return z, wl


def boat_scores(model, x_sub, mode):
    """Raw target scores and winner logits of one component."""
    is_live = mode == "live"
    cols = model["live_cols"] if is_live else model["pre_cols"]
    w_key = "live_weights" if is_live else "pre_race_weights"
    ww_key = "live_win_weights" if is_live else "pre_win_weights"
    t_key = "live_win_temp" if is_live else "pre_win_temp"
    gb_key = "live_gbdt" if is_live else "pre_gbdt"
    prior = np.asarray(model["prior"], dtype=np.float64)
    z, wl = _score_linear(
        x_sub,
        cols,
        np.asarray(model[w_key], dtype=np.float64),
        np.asarray(model[ww_key], dtype=np.float64),
        np.vectorize(logit)(prior),
        np.log(prior[:, 0]),
    )
    gb = model[gb_key]
    if gb.get("trees") and gb.get("alpha", 0.0) > 0.0:
        wl = wl + gb["alpha"] * eval_trees_batch(gb["trees"], build_gbdt_matrix(x_sub, cols, gb.get("feature_scale"))).reshape(-1, 6)
    return z, model[t_key] * wl


def boat_tickets(model, x_sub, pv_courses_sub, mode):
    """Compute one of the two components used by the deployed policy."""
    z, wl = boat_scores(model, x_sub, mode)
    crs = pv_courses_sub if mode == "live" else None
    return rank.distribution_v5(z, wl, softmax(wl, axis=1), model["rank_heads"][mode], courses=crs)


def score_boat_model(model, x_sub, place_sub, pv_courses_sub, mode):
    tickets = boat_tickets(model, x_sub, pv_courses_sub, "pre")
    if mode == "live":
        fraction = live_fraction(_exh_present_count(x_sub))[:, None]
        live = boat_tickets(model, x_sub, pv_courses_sub, "live")
        tickets = (1 - fraction) * tickets + fraction * live
    rstats, tri_loss = rank.rank_scores(tickets, place_sub, include_bins=False)
    marginals = rank.marginal(tickets)
    marg = {t: metrics(marginals[:, :, i], place_sub, i) for i, t in enumerate(TARGETS)}
    y_win = (place_sub == 1).astype(np.float64)
    p_win = np.clip(marginals[:, :, 0], 1e-8, 1.0 - 1e-8)
    win_loss_per_race = -np.mean(y_win * np.log(p_win) + (1.0 - y_win) * np.log(1.0 - p_win), axis=1)
    return {
        "tickets": tickets,
        "rank": rstats,
        "marginal": marg,
        "win_loss": win_loss_per_race,
        "tri_loss": tri_loss,
    }


def evaluate_boat_promotion(
    champion_model,
    candidate_model,
    x,
    place,
    dates,
    pv_courses,
    cutoff,
    *,
    min_races=1500,
    live_rows=None,
    min_live=500,
    all_dates=None,
):
    """Compare incumbent Champion vs Challenger on strictly mutually-untouched same-race window."""
    if champion_model["as_of"] > candidate_model["as_of"]:
        return False, "hold_history_older_than_champion", None
    if champion_model.get("features") != candidate_model.get("features"):
        raise ValueError("Champion feature schema differs from candidate")

    champ_used = champion_model.get("data_used_until")
    if not champ_used:
        # Legacy v6 champions selected architectures on [as_of-119d .. as_of-60d]
        champ_used = (date.fromisoformat(champion_model["as_of"]) - timedelta(days=60)).isoformat()
    cand_used = candidate_model["data_used_until"]
    barrier = max(champ_used, cand_used, champion_model.get("promotion_used_until") or champ_used)

    promo_mask = (dates > barrier) & (dates < cutoff)
    n_promo = int(promo_mask.sum())
    details = {
        "champion_used_until": champ_used,
        "candidate_used_until": cand_used,
        "barrier": barrier,
        "cutoff": cutoff,
        "n_races": n_promo,
        "min_races": min_races,
        "input_source": "observed_before_deadline",
        "modes": {},
    }
    if all_dates is not None:
        independent = int(((all_dates > barrier) & (all_dates < cutoff)).sum())
        days = (date.fromisoformat(cutoff) - date.fromisoformat(barrier)).days - 1
        details["independent_total"], details["independent_days"] = independent, days
        if independent < 3500 or days < 30:
            return False, f"hold_insufficient_independent_total ({independent}R, {days}d)", details
    if n_promo < min_races:
        return (
            False,
            f"hold_insufficient_independent_window ({n_promo}R < {min_races}R; barrier={barrier})",
            details,
        )

    promo_rows = np.flatnonzero(promo_mask)
    x_p = x.slice_rows(promo_rows) if isinstance(x, CompactFeatureTensor) else x[promo_rows]
    kept_live = [i for i in promo_rows if live_rows is not None and live_rows[i] is not None]
    live_count = len(kept_live)
    details["n_live"] = live_count
    details["live_status"] = "strict" if live_count >= min_live else "monitoring"
    details["window"] = [str(dates[promo_rows[0]]), str(dates[promo_rows[-1]])]

    failures = []
    for mode in ("pre", "live"):
        if mode == "pre":
            x_mode, active = x_p, promo_rows
        elif kept_live:
            x_mode, active = np.asarray([live_rows[i] for i in kept_live]), kept_live
        else:
            continue
        y_p, d_p, c_p = place[active], dates[active], pv_courses[active]
        ch = score_boat_model(champion_model, x_mode, y_p, c_p, mode)
        ca = score_boat_model(candidate_model, x_mode, y_p, c_p, mode)
        win_ci = rank.loss_interval(ca["win_loss"] - ch["win_loss"], d_p)
        tri_ci = rank.loss_interval(ca["tri_loss"] - ch["tri_loss"], d_p)

        ch_w, ca_w = ch["marginal"]["win"], ca["marginal"]["win"]
        ch_t2, ca_t2 = ch["marginal"]["top2"], ca["marginal"]["top2"]
        ch_t3, ca_t3 = ch["marginal"]["top3"], ca["marginal"]["top3"]
        ch_3t, ca_3t = ch["rank"], ca["rank"]
        ca_t15_gap = abs(ca_3t["top15_mass"] - ca_3t["top15_hit"])

        details["modes"][mode] = {
            "champ_win_ll": ch_w["log_loss"], "cand_win_ll": ca_w["log_loss"], "win_diff_ci95": win_ci,
            "champ_win_ece": ch_w["ece"], "cand_win_ece": ca_w["ece"],
            "champ_top2_ece": ch_t2["ece"], "cand_top2_ece": ca_t2["ece"],
            "champ_top3_ece": ch_t3["ece"], "cand_top3_ece": ca_t3["ece"],
            "champ_3t_ll": ch_3t["log_loss"], "cand_3t_ll": ca_3t["log_loss"], "tri_diff_ci95": tri_ci,
            "cand_top15_gap": round(ca_t15_gap, 6),
        }

        if mode == "live" and live_count < min_live:
            continue
        win_delta = float((ca["win_loss"] - ch["win_loss"]).mean())
        tri_delta = float((ca["tri_loss"] - ch["tri_loss"]).mean())
        if win_delta > 0.0005 or win_ci[0] > 0:
            failures.append(f"{mode}.win_ll({ca_w['log_loss']:.5f}>{ch_w['log_loss']:.5f},ci={win_ci})")
        if ca_w["ece"] > 0.012 or ca_w["ece"] - ch_w["ece"] > 0.004:
            failures.append(f"{mode}.win_ece({ca_w['ece']:.4f} vs {ch_w['ece']:.4f})")
        if ca_t2["ece"] > 0.015 or ca_t2["ece"] - ch_t2["ece"] > 0.003:
            failures.append(f"{mode}.top2_ece({ca_t2['ece']:.4f} vs {ch_t2['ece']:.4f})")
        if ca_t3["ece"] > 0.018 or ca_t3["ece"] - ch_t3["ece"] > 0.003:
            failures.append(f"{mode}.top3_ece({ca_t3['ece']:.4f} vs {ch_t3['ece']:.4f})")
        if tri_delta > 0 or tri_ci[0] > 0 or ca_t15_gap > 0.020:
            failures.append(f"{mode}.3t_ll({ca_3t['log_loss']:.5f} vs {ch_3t['log_loss']:.5f},ci={tri_ci},gap={ca_t15_gap:.4f})")

    if failures:
        return False, "regression_guard: " + "; ".join(failures), details
    pre = details["modes"]["pre"]
    return True, (f"promoted_independent ({n_promo}R pre_3t={pre['cand_3t_ll']:.5f} "
                  f"vs {pre['champ_3t_ll']:.5f}; live={details['live_status']}:{live_count})"), details


def train(db, fan, champion_eval=None, champion_model=None, *, version=6):
    features = [*FEATURES, *ratings.FEATURES] if version == 7 else FEATURES
    extra_cols = list(range(len(FEATURES), len(features)))
    pre_cols = PRE_COLS + extra_cols
    live_cols = LIVE_COLS + extra_cols
    first, last = db.execute("SELECT MIN(race_date),MAX(race_date) FROM ingested WHERE kind='K'").fetchone()
    if first is None:
        raise RuntimeError("History is empty")
    start = date.fromisoformat(last) + timedelta(days=1)
    cutoff = (start - timedelta(days=30)).isoformat()
    promo_start = cutoff
    validation = (start - timedelta(days=45)).isoformat()
    calibration = (start - timedelta(days=75)).isoformat()
    base_end = (start - timedelta(days=90)).isoformat()
    x, place, dates, pv_courses, counts, examples, verified = dataset(db, fan, cutoff, base_end, promo_start, version=version)
    # Release FanHistory lookup caches now that feature extraction is complete.
    fan.term_totals.cache_clear()
    fan.racer.cache_clear()
    gc.collect()
    train_mask, test_mask = dates < base_end, dates >= cutoff
    if train_mask.sum() < 1000 or test_mask.sum() < 1000:
        raise RuntimeError("Insufficient paired races for the 30-day evaluation")
    print(f"BOATRATE v{version} ({len(features)} features): {len(dates):,} races ({first}..{last}) | "
          f"train={train_mask.sum():,} test={test_mask.sum():,} | tide={counts['with_tide']:,}", flush=True)
    train_rows, test_rows = _mask_to_rows(train_mask), _mask_to_rows(test_mask)
    train_x, test_x = x.slice_rows(train_rows), x.slice_rows(test_rows)
    train_y, test_y = place[train_rows], place[test_rows]
    prior_logits = np.vectorize(logit)(PRIOR)
    prior_log_win = np.log(PRIOR[:, 0])

    report = {}
    # Report historical ablations on the same 30-day replay.
    for label, width in ABLATION_MODELS:
        cols_w = list(range(width))
        coef = np.array([
            [fit(train_x.course_target_cols(c, t, cols_w), train_y[:, c] <= t + 1, c, t)
             for t in range(3)]
            for c in range(6)
        ])
        p = expit(_score_bin(test_x, cols_w, coef, prior_logits))
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}
    for label, removed in (("motor_absolute_only", 18), ("motor_relative_only", 17)):
        columns = [i for i in range(20) if i != removed]
        coef = np.array([[fit(train_x.course_target_cols(c, t, columns),
                              train_y[:, c] <= t + 1, c, t) for t in range(3)] for c in range(6)])
        p = expit(_score_bin(test_x, columns, coef, prior_logits))
        scored = displayed(p)
        report[label] = {name: metrics(scored[:, :, i], test_y, i) for i, name in enumerate(TARGETS)}

    head_rows = _mask_to_rows((dates >= base_end) & (dates < validation))
    check_rows = _mask_to_rows((dates >= validation) & (dates < promo_start))
    cal = dates[head_rows] >= calibration
    cal_rows = _mask_to_rows(cal)
    es_rows = _mask_to_rows((dates >= base_end) & (dates < calibration))
    head_x = x.slice_rows(head_rows)
    cal_x = head_x.slice_rows(cal_rows)
    check_x = x.slice_rows(check_rows)
    es_x = x.slice_rows(es_rows)
    head_y = place[head_rows]
    check_y = place[check_rows]
    es_y = place[es_rows]

    bin_weights = {}
    win_weights = {}
    win_temps = {}
    gbdt_payloads = {}
    challenger_report = {}
    selection = {}
    assessments = {}
    candidates_rank = {}

    challenger_specs = (
        ("linear", None),
        ("hybrid_d3", dict(n_trees=100, max_depth=3, num_leaves=7, lr=0.05, l2=15.0, min_child=200, seed=42)),
        ("hybrid_d4", dict(n_trees=180, max_depth=4, num_leaves=15, lr=0.04, l2=25.0, min_child=250, seed=42)),
        ("hybrid_d4_ens2", dict(n_trees=180, max_depth=4, num_leaves=15, lr=0.04, l2=30.0, min_child=300, seed=101)),
    )

    import lightgbm as lgb

    regular_train_x = train_x
    for mode, cols in (("pre", pre_cols), ("live", live_cols)):
        train_x = regular_train_x
        if version == 7 and mode == "pre":
            train_x = CompactFeatureTensor(regular_train_x.x0.copy(), regular_train_x.x_t.copy())
            for index, (base, varying) in x.pre_alternatives.items():
                train_x.x0[index] = base
                train_x.x_t[index] = varying
            x.pre_alternatives.clear()
        w_bin = np.array([
            [fit(train_x.course_target_cols(c, t, cols), train_y[:, c] <= t + 1, c, t, l2=0.0007)
             for t in range(3)]
            for c in range(6)
        ])
        w_win = fit_conditional_logit_win(train_x.win_cols(cols), train_y, l2=0.0008)

        _, wl_tr = _score_linear(train_x, cols, w_bin, w_win, prior_logits, prior_log_win, need_z=False)
        _, wl_es = _score_linear(es_x, cols, w_bin, w_win, prior_logits, prior_log_win, need_z=False)
        z_hd, wl_hd_lin = _score_linear(head_x, cols, w_bin, w_win, prior_logits, prior_log_win, need_z=True)
        z_va, wl_va_lin = _score_linear(check_x, cols, w_bin, w_win, prior_logits, prior_log_win, need_z=True)
        y_cal = np.argmin(head_y[cal_rows], axis=1)
        rows_cal = np.arange(len(y_cal))
        gb_mat_cal = build_gbdt_matrix(cal_x, cols, GBDT_FEATURE_SCALE)
        gb_mat_va = build_gbdt_matrix(check_x, cols, GBDT_FEATURE_SCALE)

        # Build LightGBM datasets once per mode in float32 (quantized features are float32-exact)
        dtrain_lgb = lgb.Dataset(
            build_gbdt_matrix(train_x, cols, GBDT_FEATURE_SCALE, out_dtype=np.float32),
            label=(train_y == 1).astype(np.float64).ravel(),
            init_score=wl_tr.astype(np.float64).ravel(),
            free_raw_data=False,
        )
        dval_lgb = lgb.Dataset(
            build_gbdt_matrix(es_x, cols, GBDT_FEATURE_SCALE, out_dtype=np.float32),
            label=(es_y == 1).astype(np.float64).ravel(),
            init_score=wl_es.astype(np.float64).ravel(),
            reference=dtrain_lgb,
            free_raw_data=False,
        )
        shared_ds = (dtrain_lgb, dval_lgb)

        # Champion/Challenger comparison on validation slice ONLY (zero test leakage!)
        cand_evals = {}
        fitted_cands = {}
        d4_seed1_trees = None
        for cname, cfg in challenger_specs:
            if cfg is None:
                trees = []
                alpha = 0.0
                z_cal = wl_hd_lin[cal_rows]
                temp = float(minimize_scalar(
                    lambda t: np.mean(logsumexp(t * z_cal, axis=1) - t * z_cal[rows_cal, y_cal]),
                    bounds=(0.5, 1.5), method="bounded"
                ).x)
                wl_va = round(temp, 8) * wl_va_lin
            else:
                if cname == "hybrid_d4_ens2" and d4_seed1_trees is not None:
                    trees_s2 = fit_residual_gbdt_softmax(
                        train_x, train_y, wl_tr, es_x, es_y, wl_es, cols,
                        scale_leaves=0.5, datasets=shared_ds, **cfg
                    )
                    trees = scale_trees(d4_seed1_trees, 0.5) + trees_s2
                else:
                    trees = fit_residual_gbdt_softmax(
                        train_x, train_y, wl_tr, es_x, es_y, wl_es, cols,
                        datasets=shared_ds, **cfg
                    )
                    if cname == "hybrid_d4":
                        d4_seed1_trees = trees
                gb_cal = eval_trees_batch(trees, gb_mat_cal).reshape(-1, 6)
                best = None
                for a in np.linspace(0.0, 2.2, 23):
                    zc = wl_hd_lin[cal_rows] + a * gb_cal
                    res = minimize_scalar(
                        lambda t: np.mean(logsumexp(t * zc, axis=1) - t * zc[rows_cal, y_cal]),
                        bounds=(0.5, 1.5), method="bounded"
                    )
                    if best is None or res.fun < best[0]:
                        best = (float(res.fun), float(res.x), float(a))
                _, temp, alpha = best
                alpha = round(alpha, 4)
                gb_va = eval_trees_batch(trees, gb_mat_va).reshape(-1, 6)
                wl_va = round(temp, 8) * (wl_va_lin + alpha * gb_va)

            temp = round(temp, 8)
            win_va = softmax(wl_va, axis=1)
            m_va = metrics(win_va, check_y, 0)
            y_va_w = np.argmin(check_y, axis=1)
            ce_va = logsumexp(wl_va, axis=1) - wl_va[np.arange(len(y_va_w)), y_va_w]
            cand_evals[cname] = {
                "val_win_ll": m_va["log_loss"],
                "val_auc": m_va["auc"],
                "val_ece": m_va["ece"],
                "val_race_ce": round(float(ce_va.mean()), 6),
                "trees": len(trees),
                "alpha": alpha,
                "temp": temp,
            }
            fitted_cands[cname] = (trees, alpha, temp, ce_va)
            print(f"  challenger [{mode:4s}/{cname:14s}]: val_CE={ce_va.mean():.5f} val_LL={m_va['log_loss']:.5f} "
                  f"AUC={m_va['auc']:.5f} ECE={m_va['ece']*100:.2f}% trees={len(trees)} a={alpha:.2f} t={temp:.3f}", flush=True)

        # Pick best candidate on validation: hybrid wins only if strictly better race CE + ECE <= 1.0%
        lin_ce = fitted_cands["linear"][3]
        chosen_name = "linear"
        chosen_score = cand_evals["linear"]["val_race_ce"]
        for cname in ("hybrid_d3", "hybrid_d4", "hybrid_d4_ens2"):
            c_info = cand_evals[cname]
            ci = rank.loss_interval(fitted_cands[cname][3] - lin_ce, dates[check_rows])
            c_info["minus_linear_ci95"] = ci
            if (c_info["trees"] > 0 and c_info["alpha"] > 0
                    and c_info["val_race_ce"] < chosen_score
                    and ci[1] < 0.002  # improved on validation without noisy regression
                    and c_info["val_win_ll"] < cand_evals["linear"]["val_win_ll"]
                    and c_info["val_ece"] <= 0.010):
                chosen_name = cname
                chosen_score = c_info["val_race_ce"]

        trees, alpha, temp, _ = fitted_cands[chosen_name]
        print(f"  -> selected [{mode}]: {chosen_name} (trees={len(trees)}, a={alpha}, t={temp})", flush=True)
        challenger_report[mode] = {"selected": chosen_name, "candidates": cand_evals}
        bin_weights[mode] = w_bin.tolist()
        win_weights[mode] = w_win.tolist()
        win_temps[mode] = temp
        gbdt_payloads[mode] = {
            "engine": chosen_name, "alpha": alpha, "trees": trees, "feature_scale": GBDT_FEATURE_SCALE,
        }

        # Release LightGBM training datasets immediately before rank fitting & next mode
        del dtrain_lgb, dval_lgb, shared_ds, gb_mat_cal, gb_mat_va, fitted_cands, d4_seed1_trees, wl_tr, wl_es
        gc.collect()

        # Fit v5 Full 6x6 Suji + Winner-Dominance sequential rank heads (with pv_courses on LIVE!)
        def full_scores(x_sub, z_lin=None, wl_lin=None):
            if z_lin is None or wl_lin is None:
                z_lin, wl_lin = _score_linear(x_sub, cols, w_bin, w_win, prior_logits, prior_log_win)
            wl_cur = wl_lin
            if trees and alpha > 0.0:
                gb = eval_trees_batch(trees, build_gbdt_matrix(x_sub, cols, GBDT_FEATURE_SCALE)).reshape(-1, 6)
                wl_cur = wl_cur + alpha * gb
            wl_cur = temp * wl_cur
            return z_lin, wl_cur, softmax(wl_cur, axis=1)

        def mode_courses(rows):
            return pv_courses[rows] if mode == "live" else None

        z, wl, win = full_scores(head_x, z_hd, wl_hd_lin)
        hd_crs = mode_courses(head_rows)
        cal_crs = hd_crs[cal_rows] if hd_crs is not None else None
        power = rank.power_heads_v5(win[cal_rows], head_y[cal_rows])
        direct = rank.fit_heads_v5(z, wl, win, head_y, cal, courses=hd_crs)
        direct = rank.calibrate_concentration_v5(z[cal_rows], wl[cal_rows], win[cal_rows], head_y[cal_rows], direct, courses=cal_crs)
        candidates_rank[mode] = {"power": power, "direct": direct}
        if mode == "live":
            candidates_rank[mode]["direct_softened"] = [(np.asarray(h) * .97).tolist() for h in direct]

        results = {}
        validity = {}
        for phase, rows, x_sub, pre_z, pre_wl in (
            ("validation", check_rows, check_x, z_va, wl_va_lin),
            ("test", test_rows, test_x, None, None),
        ):
            z, wl, win = full_scores(x_sub, pre_z, pre_wl)
            outcome = place[rows]
            ph_crs = mode_courses(rows)
            loss = {}
            stages = {}
            for name, heads in candidates_rank[mode].items():
                tickets = rank.distribution_v5(z, wl, win, heads, courses=ph_crs)
                stats, loss[name] = rank.rank_scores(tickets, outcome)
                stats["marginal"] = {t: metrics(probs, outcome, i) for i, (t, probs) in
                                     enumerate(zip(TARGETS, rank.marginal(tickets).transpose(2, 0, 1)))}
                stages[name] = stats
            standard = [[1.] + [0.] * 33, [1.] + [0.] * 39]
            stages["original_harville"], _ = rank.rank_scores(
                rank.distribution_v5(z, wl, win, standard, courses=ph_crs), outcome
            )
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
                if mode == "live":
                    softer = stages["direct_softened"]
                    ci = rank.loss_interval(loss["direct_softened"] - loss["direct"], dates[rows])
                    validity["softening_ci95"] = ci
                    validity["soften"] = (ci[1] < 0 and
                        abs(softer["top15_mass"] - softer["top15_hit"]) < abs(validity["top15_gap"]) and
                        all(softer["marginal"][t]["ece"] <= d["marginal"][t]["ece"] for t in ("top2", "top3")))
            results[phase] = stages
        selection[mode] = validity
        assessments[mode] = results
        te_d = results["test"]["direct"]
        print(f"  rank_v5 [{mode}] TEST: 3T_LL={te_d['log_loss']:.5f} TOP15={te_d['top15_hit']*100:.2f}% | "
              f"W_LL={te_d['marginal']['win']['log_loss']:.5f} W_AUC={te_d['marginal']['win']['auc']:.5f} "
              f"T2_AUC={te_d['marginal']['top2']['auc']:.5f} T3_AUC={te_d['marginal']['top3']['auc']:.5f}", flush=True)
        del z_hd, wl_hd_lin, z_va, wl_va_lin, z, wl, win
        gc.collect()

    # Select the rank head using the validation slice.
    approved = all(
        s["loss_difference_ci95"][1] < 0
        and abs(s["top15_gap"]) <= .02
        and max(s["marginal_ece_change"].values()) <= .005
        and max(s["marginal_ece"].values()) <= .015
        for s in selection.values()
    )
    active = "direct" if approved else "power"

    live_head = "direct_softened" if active == "direct" and selection["live"].get("soften") else active
    data_used_until = (date.fromisoformat(promo_start) - timedelta(days=1)).isoformat()
    model = {
        "version": version,
        "as_of": last,
        "data_used_until": data_used_until,
        "features": features,
        "pre_cols": pre_cols,
        "live_cols": live_cols,
        "prior": PRIOR.tolist(),
        "pre_race_weights": bin_weights["pre"],
        "live_weights": bin_weights["live"],
        "pre_win_weights": win_weights["pre"],
        "live_win_weights": win_weights["live"],
        "pre_win_temp": win_temps["pre"],
        "live_win_temp": win_temps["live"],
        "pre_gbdt": gbdt_payloads["pre"],
        "live_gbdt": gbdt_payloads["live"],
        "rank_method": active,
        "rank_heads": {"pre": candidates_rank["pre"][active], "live": candidates_rank["live"][live_head]},
    }

    test_tickets = {}
    for mode, cols, w_key, ww_key, t_key, gb_key in (
        ("pre", pre_cols, "pre_race_weights", "pre_win_weights", "pre_win_temp", "pre_gbdt"),
        ("live", live_cols, "live_weights", "live_win_weights", "live_win_temp", "live_gbdt"),
    ):
        z, wl = _score_linear(
            test_x,
            cols,
            np.asarray(model[w_key], dtype=np.float64),
            np.asarray(model[ww_key], dtype=np.float64),
            prior_logits,
            prior_log_win,
        )
        gb = model[gb_key]
        if gb["trees"] and gb["alpha"] > 0.0:
            wl = wl + gb["alpha"] * eval_trees_batch(gb["trees"], build_gbdt_matrix(test_x, cols, gb.get("feature_scale"))).reshape(-1, 6)
        wl = model[t_key] * wl
        te_crs = pv_courses[test_rows] if mode == "live" else None
        test_tickets[mode] = rank.distribution_v5(z, wl, softmax(wl, axis=1), model["rank_heads"][mode], courses=te_crs)

    fraction = live_fraction(_exh_present_count(test_x))[:, None]
    mixed = (1 - fraction) * test_tickets["pre"] + fraction * test_tickets["live"]
    policies = {}
    for label, tickets in (("equipment", test_tickets["pre"]), ("exhibition", mixed)):
        policies[label], _ = rank.rank_scores(tickets, test_y)
        marginals = rank.marginal(tickets)
        report[label] = {t: metrics(marginals[:, :, i], test_y, i) for i, t in enumerate(TARGETS)}

    projected_inside = np.where(fraction.ravel() > 0, (pv_courses[test_rows] == 0).argmax(axis=1), 0)
    drift = venue_drift(dates[test_rows], x.venues[test_rows], mixed, test_y,
                        x.actual_course1[test_rows], projected_inside, (champion_eval or {}).get("venue_drift"))
    if drift:
        rows = ["| 場 | R | 1C一致R | 1C実測 | 1C予測 | z | 3T LL | 警戒 |",
                "|---|--:|--:|--:|--:|--:|--:|---|"]
        for venue, row in drift["venues"].items():
            values = [row[k] if row[k] is not None else "—"
                      for k in ("n", "n_c1", "c1_actual", "c1_predicted", "c1_z", "trifecta_ll")]
            rows.append("| " + " | ".join(map(str, [venue, *values, "ドリフト警戒" if row["alert"] else ""])) + " |")
        job_summary("BOATRATE 開催場別ドリフト診断", "\n".join(rows))

    # Independent Champion/Challenger multi-metric promotion gate (mutually untouched window)
    promoted = True
    guard_reason = "promoted"
    promo_details = None
    if version == 7:
        promoted, guard_reason = False, "hold_v7_pending_prospective_validation"
    elif champion_eval is not None:
        if champion_eval.get("model_version") != 6 or champion_model.get("version") != 6 or (
            champion_model.get("features") != model["features"] or champion_model.get("prior") != model["prior"]
        ):
            promoted, guard_reason = False, "hold_incompatible_champion"
        elif test_mask.sum() < 3500:
            promoted, guard_reason = False, f"hold_insufficient_independent_total ({test_mask.sum()}R < 3500R)"
        else:
            indices = np.array([row[0] for row in verified], dtype=np.intp)
            eligible_x = np.asarray([row[1] for row in verified], dtype=np.float64)
            eligible_courses = np.asarray([row[2] for row in verified], dtype=np.int64)
            promoted, guard_reason, promo_details = evaluate_boat_promotion(
                champion_model, model, eligible_x, place[indices], dates[indices],
                eligible_courses, start.isoformat(), live_rows=[row[3] for row in verified], all_dates=dates
            )
            if promoted:
                model["promotion_used_until"] = promo_details["window"][1]
    job_summary("BOATRATE promotion", guard_reason)

    evaluation = {
        "model_version": version,
        "history": [first, last],
        "test": [cutoff, last],
        "train_races": int(train_mask.sum()),
        "test_races": int(test_mask.sum()),
        "exclusions": dict(counts),
        "assets": db_asset_counts(db),
        "models": report,
        "challenger": challenger_report,
        "promotion": {
            "promoted": promoted,
            "reason": guard_reason,
            "pre_engine": gbdt_payloads["pre"]["engine"],
            "live_engine": gbdt_payloads["live"]["engine"],
            "independent": promo_details,
        },
        "ranking": {
            "active": active,
            "head_start": base_end,
            "calibration_start": calibration,
            "validation_start": validation,
            "promotion_start": promo_start,
            "live_head": live_head,
            "selection": selection,
            "comparison": assessments,
            "deployed": policies,
        },
        "venue_drift": drift,
        "daily_test": daily_breakdown(dates[test_rows], test_tickets["pre"], mixed, test_y),
    }
    return model, evaluation, parity_fixtures(model, examples.values())


def parity_fixtures(model, examples):
    version = model.get("version", 3)
    fixtures = []
    for index, (slots, contexts) in enumerate(examples):
        slots = [list(s) for s in slots]
        ctxs = [list(c) for c in contexts]
        if index == 0:
            slots[0][2] = slots[1][4] = None
        if index == 1:
            slots[0][1], slots[1][1] = slots[1][1], slots[0][1]
        if index == 2:
            slots[0][2] = 0
        if index == 3 and version >= 4:
            for s in slots:
                if len(s) >= 10:
                    s[5] = s[6] = s[7] = s[8] = None
                    s[9] = ""
                if len(s) >= 12:
                    s[10] = None
                    s[11] = None
            if version >= 5:
                for c in ctxs:
                    if len(c) >= 13:
                        c[12] = list(DEFAULT_RACE_META) if version >= 6 else [0, None, None, None, None]
        if index == 4 and version >= 5:
            # Manual exhibition-only race (ext present, beforeinfo absent)
            for s in slots:
                if len(s) >= 12:
                    s[11] = None
            for c in ctxs:
                if len(c) >= 13:
                    c[12] = [c[12][0], None, None, None, None, *c[12][5:]]
        for count in range(7):
            inputs = [list(s) for s in slots]
            for i, s in enumerate(inputs):
                s[3] = (s[3] or 6.8) if i < count else None
            p = race_prediction(model, inputs, ctxs)
            fixtures.append({
                "slots": inputs,
                "contexts": ctxs,
                "probabilities": rank.marginal(p[None])[0].tolist(),
                "tickets": p.tolist(),
            })
    return fixtures


def verification_examples(version=6):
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
    if version == 4:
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

    if version == 5:
        race_meta = [1, 4.0, 13, 3.0, 16.5]
        slots = [
            [i, i, 28.0 + i, 6.64 + .03 * i, 33.0 + i,
             6.9 - 0.35 * i, 52.0 - 4.5 * i, (6.5 - 0.3 * i) if i % 2 else 0.0,
             (48.0 - 4.0 * i) if i % 2 else 0.0, series_samples[i - 1],
             [1 if i == 2 else 0, 0, 0.13 + 0.01 * i, 68.0 - 5.0 * i, (62.0 - 4.0 * i) if i % 2 else 0.0,
              56.0 - 3.0 * i, 52.0 - 2.0 * i, 51.5 + 0.8 * i, 28 + 3 * i],
             [i, -0.02 if i == 4 else 0.06 + 0.02 * i, 0.5 if i == 4 else -0.5 + 0.5 * (i % 2),
              1.0 if i == 5 else 0.0, 1 if i == 3 else 0, 2 if i == 4 else 0]]
            for i in range(1, 7)
        ]
        contexts = [
            (([[20 + i, 3, 8, 11, .15 + i / 100]] * 3, 4.8 + i / 5, 51 + i),
             [400, 90, 147, 160], [100, 17, 40, 57], [.02, -.06, .04],
             i / 100, i % 2 == 0, "general", 2.5, 1.5,
             [0.03 - 0.01 * i, 0.02 - 0.008 * i, 0.01 - 0.005 * i, 0.145 + 0.006 * i, 0.35 if i == 4 else 0.0],
             [0.62 - 0.02 * i, 0.56 - 0.01 * i, 0.14 - 0.01 * i, 0.12 - 0.005 * i, 0.03 + 0.03 * (i >= 5)],
             [12 + i, 4 if i == 1 else 1, 7 if i <= 2 else 3, 9 if i <= 3 else 5],
             list(race_meta))
            for i in range(1, 7)
        ]
        return [([list(slot) for slot in slots], [list(c) for c in contexts]) for _ in range(5)]

    # v6 verification fixtures (all 108 features: ext[9]=class_ord, tide, nighter, rno, grade, pvCourse maezuke!)
    cls_ords = [1.0, 1.0, 0.33, 0.33, -0.33, -1.0]
    race_meta = [1, 4.0, 13, 3.0, 16.5, 0.42, -0.18, 1.0, 0.0, 0.818182, 1.0]
    pv_crs_maezuke = [1, 2, 4, 5, 6, 3]  # 6th frame front-entry to course 3!
    out_examples = []
    for ex_i in range(6):
        slots = [
            [i, i, 28.0 + i, 6.64 + .03 * i, 33.0 + i,
             6.9 - 0.35 * i, 52.0 - 4.5 * i, (6.5 - 0.3 * i) if i % 2 else 0.0,
             (48.0 - 4.0 * i) if i % 2 else 0.0, series_samples[i - 1],
             [1 if i == 2 else 0, 0, 0.13 + 0.01 * i, 68.0 - 5.0 * i, (62.0 - 4.0 * i) if i % 2 else 0.0,
              56.0 - 3.0 * i, 52.0 - 2.0 * i, 51.5 + 0.8 * i, 28 + 3 * i, cls_ords[i - 1]],
             [pv_crs_maezuke[i - 1] if ex_i == 5 else i,
              -0.02 if i == 4 else 0.06 + 0.02 * i,
              0.5 if i == 4 else -0.5 + 0.5 * (i % 2),
              1.0 if i == 5 else 0.0, 1 if i == 3 else 0, 2 if i == 4 else 0]]
            for i in range(1, 7)
        ]
        contexts = [
            (([[20 + i, 3, 8, 11, .15 + i / 100]] * 3, 4.8 + i / 5, 51 + i),
             [400, 90, 147, 160], [100, 17, 40, 57], [.02, -.06, .04],
             i / 100, i % 2 == 0, "general", 2.5, 1.5,
             [0.03 - 0.01 * i, 0.02 - 0.008 * i, 0.01 - 0.005 * i, 0.145 + 0.006 * i, 0.35 if i == 4 else 0.0],
             [0.62 - 0.02 * i, 0.56 - 0.01 * i, 0.14 - 0.01 * i, 0.12 - 0.005 * i, 0.03 + 0.03 * (i >= 5)],
             [12 + i, 4 if i == 1 else 1, 7 if i <= 2 else 3, 9 if i <= 3 else 5],
             list(race_meta))
            for i in range(1, 7)
        ]
        out_examples.append((slots, contexts))
    return out_examples


def main():
    from pathlib import Path

    from official import write_json

    cli = argparse.ArgumentParser()
    cli.add_argument("--db", default=".work/boatrace_history.sqlite")
    cli.add_argument("--work", default=".work", type=Path)
    cli.add_argument("--verify-model", type=Path)
    cli.add_argument("--champion-eval", type=Path)
    cli.add_argument("--v7", action="store_true", help="Train an unpublished prospective candidate")
    args = cli.parse_args()
    if args.verify_model:
        model = json.loads(args.verify_model.read_text())
        write_json(args.work / "parity.json", parity_fixtures(model, verification_examples(model.get("version", 3))))
        return
    champ_eval = None
    champion_model = None
    if args.champion_eval:
        champ_eval = json.loads(args.champion_eval.read_text())
        champion_model = json.loads(args.champion_eval.with_name("model_params.json").read_text())
    db = connect(args.db)
    model, report, fixtures = train(db, FanHistory(db), champion_eval=champ_eval, champion_model=champion_model, version=7 if args.v7 else 6)
    for name, value in (("model_params", model), ("model_eval", report), ("parity", fixtures)):
        write_json(args.work / f"{name}.json", value)


if __name__ == "__main__":
    main()

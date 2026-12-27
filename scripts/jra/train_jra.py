#!/usr/bin/env python3
"""Zero-leakage walk-forward JRA ML pipeline (TURFRATE v2):
92-feature Variable-field-size (N=5..18) Plackett-Luce Top-3 CondLogit
+ Compact Pure-JS Plackett-Luce Residual Softmax LightGBM
+ Champion/Challenger Auto-Promotion Gate + Sequential Pace-Correlated Rank Model.

Zero current-race market odds are ever used as ML inputs.
"""
from __future__ import annotations

import argparse
import gc
import gzip
import hashlib
import json
import math
import sqlite3
import sys
from collections import defaultdict, deque
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from race_snapshots import job_summary, observations, observed_before
from rank_jra import evaluate_rank_heads, fit_rank_heads, race_rank_distribution

MODEL_VERSION = 3
N_FEATURES = 100

SURF_MAP = {"芝": 0, "ダート": 1, "障害": 2}
COND_MAP = {"良": 0, "稍重": 1, "重": 2, "不良": 3}
COND_HEAVY = (0.0, 0.35, 0.70, 1.0)
GRADE_MAP = {
    "新馬": 0, "未勝利": 1, "一般": 2, "1勝": 2, "2勝": 3,
    "3勝": 4, "OP": 5, "L": 5, "G3": 6, "G2": 7, "G1": 8,
}
GRADE_DEFAULT_PRIZE = {0: 720.0, 1: 550.0, 2: 800.0, 3: 1140.0, 4: 1840.0, 5: 2400.0, 6: 4300.0, 7: 6700.0, 8: 15000.0}
SEX_MAP = {"牡": 0, "牝": 1, "セ": 2}
JRA_VENUE_TO_JYO = {
    "札幌": "01", "函館": "02", "福島": "03", "新潟": "04", "東京": "05",
    "中山": "06", "中京": "07", "京都": "08", "阪神": "09", "小倉": "10",
}
JYO_DEFAULT_DIR = {
    "01": 1, "02": 1, "03": 1, "04": 0, "05": 0,
    "06": 1, "07": 0, "08": 1, "09": 1, "10": 1,
}

FEATURE_NAMES = [
    # [0..8] Gate, Field, Track & Course Bias
    "gate_pct", "gate_pct_sq", "is_inner", "is_outer", "gate_x_dirt", "gate_x_turf_short",
    "course_gate_bias", "log_inv_n", "track_heavy",
    # [9..24] Horse Core Form, Margin, Last 3F, Speed & Affinities
    "h_starts_log", "h_is_debut", "h_eb_win", "h_eb_top3", "h_rec_fin", "h_last_fin",
    "h_last2_fin", "h_form_trend", "h_last_margin", "h_rec_margin", "h_last3f_rel",
    "h_speed_idx", "h_surf_top3", "h_dist_top3", "h_jyo_top3", "h_heavy_x_cond",
    # [25..33] Rotation, Class & Condition Transitions
    "days_log", "is_rento", "is_layoff", "is_fresh", "class_diff", "prev_grade_lvl",
    "dist_diff", "surf_switch", "same_jockey",
    # [34..43] Jockey, Trainer & Combo
    "j_eb_win", "j_eb_top3", "j_rec90_win", "j_jyo_win", "j_surf_win", "jockey_upgrade",
    "t_eb_win", "t_eb_top3", "t_rec90_win", "jt_combo_top3",
    # [44..50] Pedigree (Sire & Damsire)
    "s_surf_win", "s_surf_top3", "s_dist_top3", "s_jyo_top3", "s_heavy_x_cond",
    "s_debut_x_debut", "ds_surf_top3",
    # [51..62] Profile, Weight Carried, Equipment & Live Horse Weight
    "is_female", "is_gelding", "age_z", "age_sq", "wt_rel", "allowance", "blinker", "is_ritto",
    "hw_z", "hw_dirt", "hwd_val", "hwd_abs",
    # [63..72] Within-Race Relative Strength & Pace Pressure
    "rel_h_top3", "gap_best_h_top3", "rel_speed", "gap_best_speed", "rel_last_margin",
    "rel_last3f", "rel_j_win", "pace_pressure", "course_style_match", "last_is_win",
    # [73..77] v2 Group A: Causal Multiplayer Horse Elo & Competition Quality
    "h_elo", "rel_elo", "gap_best_elo", "opp_elo_avg", "elo_delta",
    # [78..82] v2 Group B: Grade+DayVariant Adjusted Speed, Peak & Mid-Race Speed
    "h_cspeed_idx", "rel_cspeed", "h_peak_speed", "cspeed_trend", "h_mid_speed",
    # [83..86] v2 Group C: Stretch Kick, Makuri, Pace Suitability & Jockey Position Bias
    "h_stretch_gain", "h_makuri_gain", "pace_suit", "j_pos_bias",
    # [87..91] v2 Group E: Prior-Race Standing & Unlucky Bounce-Back (ZERO current odds!)
    "prev_pop_sc", "last_pop_sc", "bounce_gap", "rel_prev_pop", "gap_best_pop",
    # [92..99] v3 Proven Domain Features: Continuous Prize Class, Direction, HJ/TS/JD Synergy, Handicap & Burden Ratio
    "log_prize_diff", "max_prize_gap", "h_dir_top3", "hj_pair_top3",
    "t_surf_win", "j_dist_win", "hcap_x_elo", "burden_ratio",
]
assert len(FEATURE_NAMES) == N_FEATURES


def dist_band(dist: int) -> int:
    if dist <= 1400:
        return 0  # Sprint
    if dist <= 1800:
        return 1  # Mile
    if dist <= 2200:
        return 2  # Mid
    return 3      # Long


def direction_code(dir_str: str | None, jyo: str = "") -> int:
    s = dir_str or ""
    if "左" in s:
        return 0
    if "右" in s:
        return 1
    if "直" in s:
        return 2
    return JYO_DEFAULT_DIR.get(jyo, 1)


def log_prize_val(prize1: int | float | None, grade_ord: int) -> float:
    p = float(prize1) if (prize1 is not None and float(prize1) > 0) else GRADE_DEFAULT_PRIZE.get(grade_ord, 550.0)
    return math.log1p(max(100.0, p))


def grade_tier(gord: int) -> int:
    if gord <= 1:
        return 0  # 新馬/未勝利
    if gord <= 3:
        return 1  # 1-2勝
    return 2      # 3勝/OP/重賞


def _clamp_p(p: float) -> float:
    return max(0.001, min(0.999, p))


def _logit(p: float) -> float:
    p = _clamp_p(p)
    return math.log(p / (1.0 - p))


def _eb_logit(wins: float, expected: float, n: float, prior_n: float, base_p: float) -> float:
    """Empirical Bayes log-odds relative to expected field-size rate."""
    if n <= 0:
        return 0.0
    exp_rate = max(0.01, min(0.90, expected / n)) if expected > 0 else base_p
    p_hat = (wins + prior_n * exp_rate) / (n + prior_n)
    return _logit(p_hat) - _logit(exp_rate)


def _rec_rate_logit(dq: deque, cur_day: int, window_days: int, prior_n: float, base_p: float) -> float:
    """Recent window EB log-odds from deque of (day_ord, win, exp_p)."""
    while dq and (cur_day - dq[0][0]) > window_days:
        dq.popleft()
    n = len(dq)
    if n == 0:
        return 0.0
    w = sum(x[1] for x in dq)
    e = sum(x[2] for x in dq)
    return _eb_logit(w, e, n, prior_n, base_p)


def _parse_career_str(career_str: str) -> tuple[int, int, int, int] | None:
    if not career_str:
        return None
    parts = [p.strip() for p in career_str.replace("-", ".").split(".") if p.strip()]
    if len(parts) == 4 and all(p.isdigit() for p in parts):
        return int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
    return None


class WalkForwardState:
    """Strict causal walk-forward accumulator updated ONLY AFTER a race completes."""

    def __init__(self):
        self.horse: dict[str, dict] = {}
        self.h_elo: dict[str, float] = {}  # default 1500.0

        # Jockey stats
        self.j_all = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.j_rec90: dict[str, deque] = defaultdict(deque)
        self.j_jyo = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.j_surf = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.j_dist = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.j_pos = defaultdict(lambda: [0.0, 0.0])  # [sum(c4_pct - prior_style), n]
        self.j_name_to_id: dict[str, str] = {}

        # Trainer & Pair stats
        self.t_all = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.t_rec90: dict[str, deque] = defaultdict(deque)
        self.t_surf = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.jt = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.hj_pair = defaultdict(lambda: [0.0, 0.0, 0.0])

        # Sire & Damsire stats + causal pedigree-known baselines (eliminates partial-coverage survivorship bias!)
        self.s_surf = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        self.s_dist = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_jyo = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_heavy = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.s_debut = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.ds_surf = defaultdict(lambda: [0.0, 0.0, 0.0])
        self.sire_base_surf = defaultdict(lambda: [0.0, 0.0, 0.0])  # surf -> [n, w, t3]
        self.sire_base_heavy = [0.0, 0.0, 0.0]
        self.sire_base_debut = [0.0, 0.0, 0.0]
        self.ds_base_surf = defaultdict(lambda: [0.0, 0.0, 0.0])

        # Course × Surface × DistBand gate-tertile & running-style bias
        self.course_gate = defaultdict(lambda: [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])
        self.course_style = defaultdict(lambda: [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0]])

        # Causal par times (grade-tier + static + surf_dist + mid-race) & same-day track speed variant
        self.par_tier = defaultdict(lambda: [0.0, 0.0])
        self.par_time = defaultdict(lambda: [0.0, 0.0])
        self.par_surf_dist = defaultdict(lambda: [0.0, 0.0])
        self.par_mid = defaultdict(lambda: [0.0, 0.0])
        self.day_speed = defaultdict(lambda: [0.0, 0.0])  # (race_date, jyo, surf) -> [sum_delta_km, n]

    def get_course_biases(self, jyo: str, surf: int, dband: int) -> tuple[list[float], list[float]]:
        key = (jyo, surf, dband)
        cg = self.course_gate.get(key)
        if cg:
            gb = [round(_eb_logit(g[1], g[2], g[0], 80.0, 0.075), 5) for g in cg]
        else:
            gb = [0.0, 0.0, 0.0]
        cs = self.course_style.get(key)
        if cs:
            sb = [round(_eb_logit(s[1], s[2], s[0], 100.0, 0.075), 5) for s in cs]
        else:
            sb = [0.0, 0.0]
        return gb, sb

    def get_par(self, jyo: str, surf: int, dist: int, is_heavy: bool, gtier: int) -> float | None:
        hbin = 1 if is_heavy else 0
        p = self.par_tier.get((jyo, surf, dist, hbin, gtier))
        if p and p[1] >= 4:
            return p[0] / p[1]
        p = self.par_time.get((jyo, surf, dist, hbin))
        if p and p[1] >= 4:
            return p[0] / p[1]
        p = self.par_surf_dist.get((surf, dist))
        return (p[0] / p[1]) if (p and p[1] >= 4) else None

    def get_day_speed_variant(self, rdate: str, jyo: str, surf: int) -> float:
        ds = self.day_speed.get((rdate, jyo, surf))
        return (ds[0] / (ds[1] + 2.0)) if ds else 0.0

    def _hydrate_horse_view(
        self,
        hs_orig: dict | None,
        elo_orig: float | None,
        race_day: int,
        grade_ord: int,
        past_runs: list[dict] | None,
        career_str: str,
        cur_jockey_name: str = "",
        cur_jockey_id: str = "",
    ) -> tuple[dict | None, float]:
        """Strictly causal live-racecard hydration using JRA official td.past (NAR/overseas/pre-window) + career.

        NEVER mutates self.horse / self.h_elo and NEVER reads current-race odds!
        Keeps hydrated start counts aligned with the rolling walk-forward window distribution.
        """
        car = _parse_career_str(career_str)
        valid_past = []
        if past_runs:
            for pr in past_runs:
                if not pr.get("d") or pr.get("f") is None:
                    continue
                try:
                    pday = date.fromisoformat(pr["d"]).toordinal()
                except Exception:
                    continue
                if pday < race_day:
                    valid_past.append((pday, pr))
            valid_past.sort(key=lambda x: x[0])

        if not valid_past and not car:
            return hs_orig, (elo_orig if elo_orig is not None else 1500.0)

        if hs_orig is not None:
            hs = {
                "n": hs_orig["n"], "w": hs_orig["w"], "t3": hs_orig["t3"],
                "exp_w": hs_orig["exp_w"], "exp_t3": hs_orig["exp_t3"],
                "surf": {k: v.copy() for k, v in hs_orig["surf"].items()},
                "dist": {k: v.copy() for k, v in hs_orig["dist"].items()},
                "jyo": {k: v.copy() for k, v in hs_orig["jyo"].items()},
                "dir": {k: v.copy() for k, v in hs_orig.get("dir", {}).items()},
                "heavy": hs_orig["heavy"].copy(),
                "max_prize_t3": hs_orig.get("max_prize_t3"),
                "runs": [r.copy() for r in hs_orig["runs"]],
            }
        else:
            hs = {
                "n": 0.0, "w": 0.0, "t3": 0.0, "exp_w": 0.0, "exp_t3": 0.0,
                "surf": {}, "dist": {}, "jyo": {}, "dir": {}, "heavy": [0.0, 0.0, 0.0],
                "max_prize_t3": None,
                "runs": [],
            }

        existing_days = {r["day"] for r in hs["runs"]}
        missing_runs = [(pday, pr) for pday, pr in valid_past if pday not in existing_days]

        # Compute career win/top3 rates for gentle prior ONLY when SQLite starts < 4 (avoid OOD lifetime start counts!)
        car_w_rate = car_t3_rate = None
        if car:
            car_w, car_2, car_3, car_out = car
            car_n = car_w + car_2 + car_3 + car_out
            if car_n > 0:
                car_w_rate = car_w / car_n
                car_t3_rate = (car_w + car_2 + car_3) / car_n

        # Seed Elo if absent from SQLite
        if elo_orig is not None:
            cur_elo = elo_orig
        else:
            top_p_gord = max((GRADE_MAP.get(pr.get("gr", ""), 2) for _, pr in valid_past), default=grade_ord)
            t3_boost = ((car_t3_rate - 0.25) * 70.0) if car_t3_rate is not None else 0.0
            cur_elo = 1500.0 + (top_p_gord - 2) * 18.0 + max(-25.0, min(45.0, t3_boost))

        # Replay ONLY missing official past runs (up to 4 runs from td.past!) in chronological order
        if missing_runs:
            for pday, pr in missing_runs:
                fin = int(pr["f"])
                n_st = max(5, int(pr.get("n") or 14))
                won = 1.0 if fin == 1 else 0.0
                t3 = 1.0 if fin <= 3 else 0.0
                exp_w = 1.0 / n_st
                exp_t3 = min(1.0, 3.0 / n_st)
                fin_pct = 0.5 - (fin - 1.0) / max(1.0, n_st - 1.0)
                mg_raw = pr.get("mg")
                margin = -min(float(mg_raw), 4.0) / 2.0 if mg_raw is not None else None
                p_surf = SURF_MAP.get(pr.get("sf", "芝"), 0)
                p_dist = int(pr.get("dist") or 1600)
                p_db = dist_band(p_dist)
                p_gord = GRADE_MAP.get(pr.get("gr", ""), 2)
                p_gtier = grade_tier(p_gord)
                p_cond = COND_MAP.get(pr.get("cd", "良"), 0)
                p_heavy = p_cond >= 2
                p_jyo = JRA_VENUE_TO_JYO.get(pr.get("v", ""), "")
                p_dir = JYO_DEFAULT_DIR.get(p_jyo) if p_jyo else None
                p_lprize = log_prize_val(None, p_gord)

                hs["n"] += 1.0; hs["w"] += won; hs["t3"] += t3
                hs["exp_w"] += exp_w; hs["exp_t3"] += exp_t3
                if t3 > 0 and (hs["max_prize_t3"] is None or p_lprize > hs["max_prize_t3"]):
                    hs["max_prize_t3"] = p_lprize

                # Speed / cspeed: exact JRA par time for JRA venues; for NAR/overseas use official JRA rating (rt)
                speed = cspeed = mspeed = None
                if p_jyo and pr.get("t") is not None and p_surf != 2 and p_dist > 0:
                    par_t = self.get_par(p_jyo, p_surf, p_dist, p_heavy, p_gtier)
                    if par_t is not None:
                        val_sp = max(-4.0, min(4.0, (par_t - float(pr["t"])) / max(1.0, p_dist / 1000.0)))
                        speed = val_sp
                        cspeed = val_sp
                    pm = self.par_mid.get((p_surf, p_dist))
                    if pm and pm[1] >= 5 and pr.get("l3") and float(pr["t"]) > float(pr["l3"]) + 10.0:
                        mid_t = float(pr["t"]) - float(pr["l3"])
                        mspeed = max(-4.0, min(4.0, (pm[0] / pm[1] - mid_t) / max(0.5, (p_dist - 600) / 1000.0)))
                elif pr.get("rt") is not None:
                    # JRA official performance rating (e.g. 95=OP par, 115-119=elite G1 -> +2.0..+2.4)
                    val_rt = max(-2.0, min(3.0, (float(pr["rt"]) - 95.0) / 10.0))
                    speed = val_rt * 0.75
                    cspeed = val_rt

                c1_pct = (float(pr["c1"]) - 1.0) / max(1.0, n_st - 1.0) if pr.get("c1") is not None else None
                c4_pct = (float(pr["c4"]) - 1.0) / max(1.0, n_st - 1.0) if pr.get("c4") is not None else None

                pop = pr.get("pop")
                if pop is not None and int(pop) >= 1:
                    pop_sc = math.log(n_st / float(pop)) - 1.0
                    pop_exp_pct = 0.5 - (min(int(pop), n_st) - 1.0) / max(1.0, n_st - 1.0)
                else:
                    # NAR/overseas run where JRA omits pop: estimate prior standing from official rating / finish / career
                    rt_term = ((float(pr["rt"]) - 102.0) / 14.0) if pr.get("rt") is not None else 0.0
                    car_term = ((car_t3_rate - 0.30) * 1.1) if car_t3_rate is not None else 0.0
                    pop_sc = max(-0.45, min(1.35, 0.45 * fin_pct + 0.50 * rt_term + 0.45 * car_term + 0.06 * (p_gord - 3)))
                    pop_exp_pct = None

                opp_elo = 1500.0 + (p_gord - 2) * 18.0
                elo_before_norm = (cur_elo - 1500.0) / 100.0
                exp_s = 1.0 / (1.0 + 10.0 ** ((opp_elo - cur_elo) / 400.0))
                act_s = (n_st - fin) / max(1.0, n_st - 1.0)
                cur_elo = cur_elo + 24.0 * (act_s - exp_s)

                for bmap, bkey in ((hs["surf"], p_surf), (hs["dist"], p_db)):
                    row = bmap.get(bkey)
                    if row is None:
                        row = [0.0, 0.0, 0.0]
                        bmap[bkey] = row
                    row[0] += 1.0; row[1] += t3; row[2] += exp_t3
                if p_jyo:
                    row = hs["jyo"].get(p_jyo)
                    if row is None:
                        row = [0.0, 0.0, 0.0]
                        hs["jyo"][p_jyo] = row
                    row[0] += 1.0; row[1] += t3; row[2] += exp_t3
                if p_dir is not None:
                    row = hs["dir"].get(p_dir)
                    if row is None:
                        row = [0.0, 0.0, 0.0]
                        hs["dir"][p_dir] = row
                    row[0] += 1.0; row[1] += t3; row[2] += exp_t3
                if p_heavy:
                    hs["heavy"][0] += 1.0; hs["heavy"][1] += t3; hs["heavy"][2] += exp_t3

                pj_norm = (pr.get("j") or "").replace(" ", "").replace("　", "")
                cj_norm = (cur_jockey_name or "").replace(" ", "").replace("　", "")
                p_jid = self.j_name_to_id.get(pj_norm, "")
                if not p_jid and pj_norm and cj_norm and pj_norm == cj_norm:
                    p_jid = cur_jockey_id or "__SAME__"
                p_ja = self.j_all.get(p_jid) if p_jid else None
                p_jwin = _eb_logit(p_ja[1], p_ja[3], p_ja[0], 50.0, 0.075) if (p_ja and p_ja[0] > 0) else 0.0

                hs["runs"].append({
                    "day": pday, "fin_pct": fin_pct, "margin": margin, "l3_rel": None,
                    "speed": speed, "cspeed": cspeed, "mspeed": mspeed,
                    "c1_pct": c1_pct, "c4_pct": c4_pct, "grade_ord": p_gord,
                    "dist": p_dist, "surf": p_surf, "jid": p_jid, "j_win": p_jwin,
                    "won": bool(won), "opp_elo": (opp_elo - 1500.0) / 100.0,
                    "elo_before": elo_before_norm, "pop_sc": pop_sc,
                    "pop_exp_pct": pop_exp_pct, "pace_diff": None, "log_prize": p_lprize,
                })

            hs["runs"].sort(key=lambda r: r["day"])
            if len(hs["runs"]) > 8:
                hs["runs"] = hs["runs"][-8:]

        # If horse had career starts > 0 but zero runs parsed at all, blend max 2 pseudo-starts from career
        if hs["n"] == 0 and car and (car[0] + car[1] + car[2] + car[3]) > 0:
            cap_n = min(3.0, float(car[0] + car[1] + car[2] + car[3]))
            hs["n"] = cap_n
            hs["w"] = cap_n * (car_w_rate or 0.0)
            hs["t3"] = cap_n * (car_t3_rate or 0.0)
            hs["exp_w"] = cap_n / 13.5
            hs["exp_t3"] = cap_n * 3.0 / 13.5

        return (hs if hs["n"] > 0 else None), cur_elo

    def snapshot_horse(
        self,
        e: dict,
        race_day: int,
        jyo: str,
        surf: int,
        dist: int,
        grade_ord: int,
        past_runs: list[dict] | None = None,
        career_str: str = "",
        direction: str = "",
    ) -> dict:
        db = dist_band(dist)
        dcode = direction_code(direction, jyo)
        hid = e.get("horse_id") or ""
        jid = e.get("jockey_id") or ""
        tid = e.get("trainer_id") or ""
        sire = e.get("sire_name") or ""
        dsire = e.get("damsire_name") or ""

        hs_raw = self.horse.get(hid)
        elo_raw = self.h_elo.get(hid)
        if past_runs or career_str:
            hs, elo_val = self._hydrate_horse_view(
                hs_raw, elo_raw, race_day, grade_ord, past_runs, career_str,
                cur_jockey_name=e.get("jockey_name") or "",
                cur_jockey_id=jid,
            )
        else:
            hs = hs_raw
            elo_val = elo_raw if elo_raw is not None else 1500.0

        elo_norm = (elo_val - 1500.0) / 100.0

        if hs and hs["n"] > 0:
            starts = hs["n"]
            eb_w = _eb_logit(hs["w"], hs["exp_w"], starts, 8.0, 0.075)
            eb_t3 = _eb_logit(hs["t3"], hs["exp_t3"], starts, 6.0, 0.22)

            hist_runs = hs["runs"]
            w_sum = fin_acc = m_sum = m_acc = l3_sum = l3_acc = 0.0
            sp_sum = sp_acc = csp_sum = csp_acc = msp_sum = msp_acc = 0.0
            st_sum = st_acc = fr_cnt = fr_n = 0.0
            sg_sum = sg_acc = mk_sum = mk_acc = 0.0
            opp_sum = opp_acc = pop_sum = pop_acc = 0.0
            fast_f = fast_n = slow_f = slow_n = 0.0
            peak_csp = -9.0
            wt = 1.0

            for run in reversed(hist_runs):
                fin_acc += wt * run["fin_pct"]
                w_sum += wt
                if run["margin"] is not None:
                    m_acc += wt * run["margin"]; m_sum += wt
                if run["l3_rel"] is not None:
                    l3_acc += wt * run["l3_rel"]; l3_sum += wt
                if run["speed"] is not None:
                    sp_acc += wt * run["speed"]; sp_sum += wt
                if run["cspeed"] is not None:
                    csp_acc += wt * run["cspeed"]; csp_sum += wt
                    if run["cspeed"] > peak_csp:
                        peak_csp = run["cspeed"]
                if run["mspeed"] is not None:
                    msp_acc += wt * run["mspeed"]; msp_sum += wt
                if run["c4_pct"] is not None:
                    st_acc += wt * run["c4_pct"]; st_sum += wt
                    fin_pos_pct = 0.5 - run["fin_pct"]
                    sg_acc += wt * (run["c4_pct"] - fin_pos_pct); sg_sum += wt
                if run["c1_pct"] is not None:
                    fr_n += wt
                    if run["c1_pct"] <= 0.28:
                        fr_cnt += wt
                    if run["c4_pct"] is not None:
                        mk_acc += wt * (run["c1_pct"] - run["c4_pct"]); mk_sum += wt
                if run["opp_elo"] is not None:
                    opp_acc += wt * run["opp_elo"]; opp_sum += wt
                if run["pop_sc"] is not None:
                    pop_acc += wt * run["pop_sc"]; pop_sum += wt
                if run["pace_diff"] is not None:
                    if run["pace_diff"] > 0.4:
                        fast_f += wt * run["fin_pct"]; fast_n += wt
                    elif run["pace_diff"] < -0.4:
                        slow_f += wt * run["fin_pct"]; slow_n += wt
                wt *= 0.65

            rec_fin = (fin_acc / (w_sum + 1.2)) if w_sum > 0 else 0.0
            if hist_runs:
                last_r = hist_runs[-1]
                last_fin = last_r["fin_pct"]
                last2_fin = hist_runs[-2]["fin_pct"] if len(hist_runs) >= 2 else rec_fin
                last_margin = last_r["margin"] if last_r["margin"] is not None else -0.55
                last_cspeed = last_r["cspeed"] if last_r["cspeed"] is not None else (csp_acc / (csp_sum + 1.2) if csp_sum > 0 else 0.0)
                elo_delta = elo_norm - last_r["elo_before"]
                last_pop_sc = last_r["pop_sc"] if last_r["pop_sc"] is not None else (pop_acc / (pop_sum + 0.8) if pop_sum > 0 else 0.0)
                bounce_gap = (last_r["pop_exp_pct"] - last_fin) if last_r["pop_exp_pct"] is not None else 0.0
                days_since = max(1, race_day - last_r["day"])
                prev_grade = last_r["grade_ord"]
                prev_dist = last_r["dist"]
                surf_switch = 1 if last_r["surf"] != surf else 0
                same_jockey = 1 if (last_r["jid"] == "__SAME__" or (jid and last_r["jid"] == jid)) else 0
                prev_j_win = last_r["j_win"]
                last_is_win = 1 if last_r["won"] else 0
                last_log_prize = round(float(last_r["log_prize"]), 5) if last_r.get("log_prize") is not None else None
            else:
                last_fin = last2_fin = rec_fin
                last_margin = -0.55
                last_cspeed = 0.0
                elo_delta = 0.0
                last_pop_sc = bounce_gap = 0.0
                days_since = None
                prev_grade = grade_ord
                prev_dist = dist
                surf_switch = same_jockey = last_is_win = 0
                prev_j_win = 0.0
                last_log_prize = None

            rec_margin = ((m_acc - 0.55) / (m_sum + 1.0)) if m_sum > 0 else -0.55
            last3f_rel = (l3_acc / (l3_sum + 1.2)) if l3_sum > 0 else 0.0
            speed_idx = (sp_acc / (sp_sum + 1.2)) if sp_sum > 0 else 0.0
            cspeed_idx = (csp_acc / (csp_sum + 1.2)) if csp_sum > 0 else 0.0
            peak_speed = peak_csp if peak_csp > -8.0 else 0.0
            mid_speed = (msp_acc / (msp_sum + 1.2)) if msp_sum > 0 else 0.0
            run_style = ((st_acc + 0.75) / (st_sum + 1.5)) if st_sum > 0 else 0.5
            front_rate = ((fr_cnt + 0.33) / (fr_n + 1.5)) if fr_n > 0 else 0.22
            stretch_gain = (sg_acc / (sg_sum + 1.5)) if sg_sum > 0 else 0.0
            makuri_gain = (mk_acc / (mk_sum + 1.5)) if mk_sum > 0 else 0.0
            opp_elo_avg = (opp_acc / (opp_sum + 1.0)) if opp_sum > 0 else 0.0
            prev_pop_sc = (pop_acc / (pop_sum + 0.8)) if pop_sum > 0 else 0.0
            pace_pref = (fast_f / (fast_n + 1.5)) - (slow_f / (slow_n + 1.5))

            sf = hs["surf"].get(surf, [0.0, 0.0, 0.0])
            df = hs["dist"].get(db, [0.0, 0.0, 0.0])
            jf = hs["jyo"].get(jyo, [0.0, 0.0, 0.0])
            drf = hs.get("dir", {}).get(dcode, [0.0, 0.0, 0.0])
            hf = hs["heavy"]
            surf_t3 = _eb_logit(sf[1], sf[2], sf[0], 5.0, 0.22)
            dist_t3 = _eb_logit(df[1], df[2], df[0], 5.0, 0.22)
            jyo_t3 = _eb_logit(jf[1], jf[2], jf[0], 5.0, 0.22)
            dir_t3 = _eb_logit(drf[1], drf[2], drf[0], 4.0, 0.22)
            heavy_t3 = _eb_logit(hf[1], hf[2], hf[0], 4.0, 0.22)
            max_prize_t3 = round(float(hs["max_prize_t3"]), 5) if hs.get("max_prize_t3") is not None else None
        else:
            starts = 0
            eb_w = eb_t3 = rec_fin = last_fin = last2_fin = 0.0
            last_margin = rec_margin = -0.55
            last3f_rel = speed_idx = cspeed_idx = peak_speed = last_cspeed = mid_speed = 0.0
            run_style = 0.5
            front_rate = 0.22
            stretch_gain = makuri_gain = opp_elo_avg = elo_delta = 0.0
            prev_pop_sc = last_pop_sc = bounce_gap = pace_pref = 0.0
            surf_t3 = dist_t3 = jyo_t3 = dir_t3 = heavy_t3 = 0.0
            days_since = None
            prev_grade = grade_ord
            prev_dist = dist
            surf_switch = same_jockey = last_is_win = 0
            prev_j_win = 0.0
            last_log_prize = None
            max_prize_t3 = None

        # Jockey stats
        ja = self.j_all.get(jid)
        if ja and ja[0] > 0:
            j_w = _eb_logit(ja[1], ja[3], ja[0], 50.0, 0.075)
            j_t3 = _eb_logit(ja[2], ja[4], ja[0], 40.0, 0.22)
        else:
            j_w = j_t3 = 0.0
        j_r90 = _rec_rate_logit(self.j_rec90[jid], race_day, 90, 25.0, 0.075) if jid in self.j_rec90 else 0.0
        jj = self.j_jyo.get((jid, jyo))
        j_jyo = _eb_logit(jj[1], jj[2], jj[0], 40.0, 0.075) if jj else 0.0
        js = self.j_surf.get((jid, surf))
        j_surf = _eb_logit(js[1], js[2], js[0], 40.0, 0.075) if js else 0.0
        jd = self.j_dist.get((jid, db))
        j_dist = _eb_logit(jd[1], jd[2], jd[0], 40.0, 0.075) if jd else 0.0
        jp = self.j_pos.get(jid)
        j_pos_b = (jp[0] / (jp[1] + 30.0)) if jp else 0.0

        # Trainer & Horse-Jockey Pair stats
        ta = self.t_all.get(tid)
        if ta and ta[0] > 0:
            t_w = _eb_logit(ta[1], ta[3], ta[0], 50.0, 0.075)
            t_t3 = _eb_logit(ta[2], ta[4], ta[0], 40.0, 0.22)
        else:
            t_w = t_t3 = 0.0
        t_r90 = _rec_rate_logit(self.t_rec90[tid], race_day, 90, 25.0, 0.075) if tid in self.t_rec90 else 0.0
        ts = self.t_surf.get((tid, surf))
        t_surf = _eb_logit(ts[1], ts[2], ts[0], 35.0, 0.075) if ts else 0.0
        jtc = self.jt.get((jid, tid))
        jt_t3 = _eb_logit(jtc[1], jtc[2], jtc[0], 20.0, 0.22) if jtc else 0.0
        hjr = self.hj_pair.get((hid, jid)) if (hid and jid) else None
        hj_t3 = _eb_logit(hjr[1], hjr[2], hjr[0], 4.0, 0.22) if hjr else 0.0

        # Sire & Damsire stats (centered strictly against causal pedigree-known baseline to prevent survivorship bias!)
        sb_sf = self.sire_base_surf.get(surf)
        p_sw_base = (sb_sf[1] / sb_sf[0]) if (sb_sf and sb_sf[0] >= 50) else 0.075
        p_st3_base = (sb_sf[2] / sb_sf[0]) if (sb_sf and sb_sf[0] >= 50) else 0.22
        sb_hv = self.sire_base_heavy
        p_ht3_base = (sb_hv[2] / sb_hv[0]) if sb_hv[0] >= 50 else 0.22
        sb_db = self.sire_base_debut
        p_dbw_base = (sb_db[1] / sb_db[0]) if sb_db[0] >= 50 else 0.075
        dsb = self.ds_base_surf.get(surf)
        p_dst3_base = (dsb[2] / dsb[0]) if (dsb and dsb[0] >= 50) else 0.22

        ss = self.s_surf.get((sire, surf)) if sire else None
        if ss and ss[0] > 0:
            s_sw = _eb_logit(ss[1], ss[0] * p_sw_base, ss[0], 60.0, p_sw_base)
            s_st3 = _eb_logit(ss[2], ss[0] * p_st3_base, ss[0], 50.0, p_st3_base)
        else:
            s_sw = s_st3 = 0.0
        sd = self.s_dist.get((sire, db)) if sire else None
        s_dt3 = _eb_logit(sd[1], sd[0] * p_st3_base, sd[0], 50.0, p_st3_base) if sd else 0.0
        sj = self.s_jyo.get((sire, jyo)) if sire else None
        s_jt3 = _eb_logit(sj[1], sj[0] * p_st3_base, sj[0], 50.0, p_st3_base) if sj else 0.0
        sh = self.s_heavy.get(sire) if sire else None
        s_ht3 = _eb_logit(sh[1], sh[0] * p_ht3_base, sh[0], 35.0, p_ht3_base) if sh else 0.0
        sdb = self.s_debut.get(sire) if sire else None
        s_dbw = _eb_logit(sdb[1], sdb[0] * p_dbw_base, sdb[0], 30.0, p_dbw_base) if sdb else 0.0
        dss = self.ds_surf.get((dsire, surf)) if dsire else None
        ds_st3 = _eb_logit(dss[1], dss[0] * p_dst3_base, dss[0], 60.0, p_dst3_base) if dss else 0.0

        r5 = lambda x: round(float(x), 5)
        return {
            "h": [
                int(starts), r5(eb_w), r5(eb_t3), r5(rec_fin), r5(last_fin), r5(last2_fin),
                r5(last_margin), r5(rec_margin), r5(last3f_rel), r5(speed_idx),
                r5(run_style), r5(front_rate), r5(surf_t3), r5(dist_t3), r5(jyo_t3), r5(heavy_t3),
                r5(elo_norm), r5(opp_elo_avg), r5(elo_delta),
                r5(cspeed_idx), r5(peak_speed), r5(last_cspeed), r5(mid_speed),
                r5(stretch_gain), r5(makuri_gain), r5(pace_pref), r5(dir_t3),
            ],
            "tr": [
                days_since, int(prev_grade), int(prev_dist), int(surf_switch),
                int(same_jockey), r5(prev_j_win), int(last_is_win),
                r5(prev_pop_sc), r5(last_pop_sc), r5(bounce_gap),
                last_log_prize, max_prize_t3, r5(hj_t3),
            ],
            "j": [r5(j_w), r5(j_t3), r5(j_r90), r5(j_jyo), r5(j_surf), r5(j_pos_b), r5(j_dist)],
            "t": [r5(t_w), r5(t_t3), r5(t_r90), r5(jt_t3), r5(t_surf)],
            "s": [r5(s_sw), r5(s_st3), r5(s_dt3), r5(s_jt3), r5(s_ht3), r5(s_dbw), r5(ds_st3)],
        }

    def update_race(self, race: dict, entries: list[dict], race_day: int):
        """Update all walk-forward accumulators AFTER race outcome is observed."""
        starters = [e for e in entries if e["finish"] is not None]
        n = len(starters)
        if n < 3:
            return
        jyo = race["jyo"]
        rdate = race["race_date"]
        surf = SURF_MAP.get(race["surface"], 0)
        dist = race["distance"] or 1600
        db = dist_band(dist)
        dcode = direction_code(race.get("direction"), jyo)
        cond_code = COND_MAP.get(race["track_cond"], 0)
        is_heavy = cond_code >= 2
        grade_ord = GRADE_MAP.get(race["grade"], 2)
        gtier = grade_tier(grade_ord)
        cur_lprize = log_prize_val(race.get("prize1"), grade_ord)
        exp_w = 1.0 / n
        exp_t3 = min(1.0, 3.0 / n)

        # Causal par times & same-day track speed variant BEFORE adding this race
        pk = (jyo, surf, dist, 1 if is_heavy else 0)
        par_t = self.get_par(jyo, surf, dist, is_heavy, gtier)
        pt_basic = self.par_time.get(pk)
        if pt_basic and pt_basic[1] >= 5:
            par_b_val = pt_basic[0] / pt_basic[1]
        else:
            ps = self.par_surf_dist.get((surf, dist))
            par_b_val = (ps[0] / ps[1]) if (ps and ps[1] >= 5) else None
        day_spd_var = self.get_day_speed_variant(rdate, jyo, surf)

        pm = self.par_mid.get((surf, dist))
        par_mid_val = (pm[0] / pm[1]) if (pm and pm[1] >= 5) else None

        l3s = [e["last_3f"] for e in starters if e["last_3f"] is not None and 28.0 <= e["last_3f"] <= 50.0]
        mean_l3 = (sum(l3s) / len(l3s)) if len(l3s) >= 3 else None

        # Pre-update Elos & multiplayer pairwise Elo update
        elos_pre = {}
        for e in starters:
            hid = e.get("horse_id") or ""
            elos_pre[hid] = self.h_elo.get(hid, 1500.0 + (grade_ord - 2) * 18.0)
        mean_race_elo = sum(elos_pre.values()) / n

        new_elos = {}
        for i, ei in enumerate(starters):
            hi = ei.get("horse_id") or ""
            if not hi:
                continue
            ri = elos_pre[hi]
            fi = ei["finish"]
            exp_s = 0.0
            act_s = 0.0
            for j, ej in enumerate(starters):
                if i == j:
                    continue
                rj = elos_pre[ej.get("horse_id") or ""]
                exp_s += 1.0 / (1.0 + 10.0 ** ((rj - ri) / 400.0))
                if fi < ej["finish"]:
                    act_s += 1.0
                elif fi == ej["finish"]:
                    act_s += 0.5
            new_elos[hi] = ri + 24.0 * (act_s - exp_s) / max(1.0, n - 1.0)

        # Pre-update jockey win logits
        j_win_now = {}
        for e in starters:
            jid = e.get("jockey_id") or ""
            if jid not in j_win_now:
                ja = self.j_all.get(jid)
                j_win_now[jid] = _eb_logit(ja[1], ja[3], ja[0], 50.0, 0.075) if (ja and ja[0] > 0) else 0.0

        cg = self.course_gate[(jyo, surf, db)]
        cs = self.course_style[(jyo, surf, db)]
        sorted_by_uma = sorted(starters, key=lambda x: x["umaban"])
        uma_rank = {e["umaban"]: idx for idx, e in enumerate(sorted_by_uma)}

        for e in starters:
            fin = e["finish"]
            won = 1.0 if fin == 1 else 0.0
            t3 = 1.0 if fin <= 3 else 0.0
            fin_pct = 0.5 - (fin - 1.0) / max(1.0, n - 1.0)
            margin = -min(e["margin_sec"], 4.0) / 2.0 if e["margin_sec"] is not None else None
            l3_rel = (
                max(-3.0, min(3.0, mean_l3 - e["last_3f"]))
                if (mean_l3 is not None and e["last_3f"] is not None and 28.0 <= e["last_3f"] <= 50.0)
                else None
            )
            speed = (
                max(-4.0, min(4.0, (par_b_val - e["time_sec"]) / max(1.0, dist / 1000.0)))
                if (par_b_val is not None and e["time_sec"] is not None and surf != 2)
                else None
            )
            cspeed = (
                max(-4.0, min(4.0, (par_t - e["time_sec"]) / max(1.0, dist / 1000.0) - day_spd_var))
                if (par_t is not None and e["time_sec"] is not None and surf != 2)
                else None
            )
            mspeed = None
            if (
                par_mid_val is not None and e["time_sec"] is not None and e["last_3f"] is not None
                and dist >= 1000 and surf != 2 and e["time_sec"] > e["last_3f"] + 10.0
            ):
                mid_t = e["time_sec"] - e["last_3f"]
                mspeed = max(-4.0, min(4.0, (par_mid_val - mid_t) / max(0.5, (dist - 600) / 1000.0)))

            c1_pct = (e["c1_pos"] - 1.0) / max(1.0, n - 1.0) if e["c1_pos"] is not None else None
            c4_pct = (e["c4_pos"] - 1.0) / max(1.0, n - 1.0) if e["c4_pos"] is not None else None

            gp = uma_rank[e["umaban"]] / max(1.0, n - 1.0)
            gt = 0 if gp < 0.34 else (1 if gp < 0.67 else 2)
            cg[gt][0] += 1.0; cg[gt][1] += won; cg[gt][2] += exp_w

            hid = e.get("horse_id") or ""
            prev_hs = self.horse.get(hid)
            prior_style = 0.5
            if prev_hs and prev_hs["runs"]:
                prev_c4s = [r["c4_pct"] for r in prev_hs["runs"][-4:] if r["c4_pct"] is not None]
                if prev_c4s:
                    prior_style = sum(prev_c4s) / len(prev_c4s)
                    sb_idx = 0 if prior_style <= 0.40 else 1
                    cs[sb_idx][0] += 1.0; cs[sb_idx][1] += won; cs[sb_idx][2] += exp_w

            pop_sc = None
            pop_exp_pct = None
            if e["pop"] is not None and e["pop"] >= 1:
                pop_sc = math.log(n / float(e["pop"])) - 1.0
                pop_exp_pct = 0.5 - (min(e["pop"], n) - 1.0) / max(1.0, n - 1.0)

            opp_elo_norm = ((mean_race_elo * n - elos_pre.get(hid, 1500.0)) / max(1, n - 1) - 1500.0) / 100.0

            if hid:
                hs = self.horse.get(hid)
                if hs is None:
                    hs = {
                        "n": 0.0, "w": 0.0, "t3": 0.0, "exp_w": 0.0, "exp_t3": 0.0,
                        "surf": {}, "dist": {}, "jyo": {}, "dir": {}, "heavy": [0.0, 0.0, 0.0],
                        "max_prize_t3": None,
                        "runs": [],
                    }
                    self.horse[hid] = hs
                hs["n"] += 1.0; hs["w"] += won; hs["t3"] += t3
                hs["exp_w"] += exp_w; hs["exp_t3"] += exp_t3
                if t3 > 0 and (hs["max_prize_t3"] is None or cur_lprize > hs["max_prize_t3"]):
                    hs["max_prize_t3"] = cur_lprize
                for bucket_map, bkey in ((hs["surf"], surf), (hs["dist"], db), (hs["jyo"], jyo), (hs["dir"], dcode)):
                    row = bucket_map.get(bkey)
                    if row is None:
                        row = [0.0, 0.0, 0.0]
                        bucket_map[bkey] = row
                    row[0] += 1.0; row[1] += t3; row[2] += exp_t3
                if is_heavy:
                    hs["heavy"][0] += 1.0; hs["heavy"][1] += t3; hs["heavy"][2] += exp_t3
                hs["runs"].append({
                    "day": race_day,
                    "fin_pct": fin_pct,
                    "margin": margin,
                    "l3_rel": l3_rel,
                    "speed": speed,
                    "cspeed": cspeed,
                    "mspeed": mspeed,
                    "c1_pct": c1_pct,
                    "c4_pct": c4_pct,
                    "grade_ord": grade_ord,
                    "dist": dist,
                    "surf": surf,
                    "jid": e.get("jockey_id") or "",
                    "j_win": j_win_now.get(e.get("jockey_id") or "", 0.0),
                    "won": bool(won),
                    "opp_elo": opp_elo_norm,
                    "elo_before": (elos_pre.get(hid, 1500.0) - 1500.0) / 100.0,
                    "pop_sc": pop_sc,
                    "pop_exp_pct": pop_exp_pct,
                    "pace_diff": race.get("pace_diff"),
                    "log_prize": cur_lprize,
                })
                if len(hs["runs"]) > 8:
                    hs["runs"] = hs["runs"][-8:]

            jid = e.get("jockey_id") or ""
            if jid:
                jn = (e.get("jockey_name") or "").replace(" ", "").replace("　", "")
                if jn:
                    self.j_name_to_id[jn] = jid
                ja = self.j_all[jid]
                ja[0] += 1.0; ja[1] += won; ja[2] += t3; ja[3] += exp_w; ja[4] += exp_t3
                self.j_rec90[jid].append((race_day, won, exp_w))
                jj = self.j_jyo[(jid, jyo)]
                jj[0] += 1.0; jj[1] += won; jj[2] += exp_w
                js = self.j_surf[(jid, surf)]
                js[0] += 1.0; js[1] += won; js[2] += exp_w
                jd = self.j_dist[(jid, db)]
                jd[0] += 1.0; jd[1] += won; jd[2] += exp_w
                if c4_pct is not None and prev_hs is not None:
                    self.j_pos[jid][0] += (c4_pct - prior_style)
                    self.j_pos[jid][1] += 1.0
                if hid:
                    hjr = self.hj_pair[(hid, jid)]
                    hjr[0] += 1.0; hjr[1] += t3; hjr[2] += exp_t3

            tid = e.get("trainer_id") or ""
            if tid:
                ta = self.t_all[tid]
                ta[0] += 1.0; ta[1] += won; ta[2] += t3; ta[3] += exp_w; ta[4] += exp_t3
                self.t_rec90[tid].append((race_day, won, exp_w))
                ts = self.t_surf[(tid, surf)]
                ts[0] += 1.0; ts[1] += won; ts[2] += exp_w
                if jid:
                    jtc = self.jt[(jid, tid)]
                    jtc[0] += 1.0; jtc[1] += t3; jtc[2] += exp_t3

            sire = e.get("sire_name") or ""
            if sire:
                sb_sf = self.sire_base_surf[surf]
                sb_sf[0] += 1.0; sb_sf[1] += won; sb_sf[2] += t3
                ss = self.s_surf[(sire, surf)]
                ss[0] += 1.0; ss[1] += won; ss[2] += t3; ss[3] += exp_w; ss[4] += exp_t3
                sd = self.s_dist[(sire, db)]
                sd[0] += 1.0; sd[1] += t3; sd[2] += exp_t3
                sj = self.s_jyo[(sire, jyo)]
                sj[0] += 1.0; sj[1] += t3; sj[2] += exp_t3
                if is_heavy:
                    self.sire_base_heavy[0] += 1.0; self.sire_base_heavy[1] += won; self.sire_base_heavy[2] += t3
                    sh = self.s_heavy[sire]
                    sh[0] += 1.0; sh[1] += t3; sh[2] += exp_t3
                if grade_ord == 0:
                    self.sire_base_debut[0] += 1.0; self.sire_base_debut[1] += won; self.sire_base_debut[2] += t3
                    sdb = self.s_debut[sire]
                    sdb[0] += 1.0; sdb[1] += won; sdb[2] += exp_w
            dsire = e.get("damsire_name") or ""
            if dsire:
                dsb = self.ds_base_surf[surf]
                dsb[0] += 1.0; dsb[1] += won; dsb[2] += t3
                dss = self.ds_surf[(dsire, surf)]
                dss[0] += 1.0; dss[1] += t3; dss[2] += exp_t3

        for hid, val in new_elos.items():
            self.h_elo[hid] = val

        # Update causal par times & same-day track speed variant AFTER computing speeds
        top3_times = [e["time_sec"] for e in starters if e["finish"] <= 3 and e["time_sec"] is not None]
        if top3_times and surf != 2:
            avg_top3 = sum(top3_times) / len(top3_times)
            if par_t is not None:
                delta_km = max(-3.0, min(3.0, (par_t - avg_top3) / max(1.0, dist / 1000.0)))
                ds_row = self.day_speed[(rdate, jyo, surf)]
                ds_row[0] += delta_km; ds_row[1] += 1.0
            for d_map, k_p in (
                (self.par_tier, (jyo, surf, dist, 1 if is_heavy else 0, gtier)),
                (self.par_time, pk),
                (self.par_surf_dist, (surf, dist)),
            ):
                d_map[k_p][0] += avg_top3; d_map[k_p][1] += 1.0

        top3_mid = [
            e["time_sec"] - e["last_3f"]
            for e in starters
            if e["finish"] <= 3 and e["time_sec"] and e["last_3f"] and e["time_sec"] > e["last_3f"] + 10.0 and surf != 2
        ]
        if top3_mid:
            self.par_mid[(surf, dist)][0] += sum(top3_mid) / len(top3_mid)
            self.par_mid[(surf, dist)][1] += 1.0


def _sum_f64(values) -> float:
    """IEEE-754 left-to-right float64 sum matching JavaScript accumulation order (avoids Python 3.12 Neumaier drift)."""
    total = 0.0
    for val in values:
        total += val
    return total


def build_race_features(
    race_ctx: list[float],
    entries: list[list],
    snaps: list[dict],
    live_weight: bool,
) -> np.ndarray:
    """Pure deterministic 100-feature tensor builder — MUST match jra/race-model.mjs bit-for-bit (<1e-9)!

    race_ctx = [surf_code, dist, cond_code, grade_ord, gate_b0, gate_b1, gate_b2, style_b0, style_b1, cur_log_prize, is_handicap]
    entry[i] = [umaban, waku, sex_code, age, wt, alw, blk, is_ritto, hw, hwd]
    snap[i]  = { h[27], tr[13], j[7], t[5], s[7] }
    """
    n = len(entries)
    surf_code = int(race_ctx[0])
    dist = float(race_ctx[1] or 1600)
    cond_code = int(race_ctx[2])
    grade_ord = float(race_ctx[3])
    gb0, gb1, gb2 = float(race_ctx[4]), float(race_ctx[5]), float(race_ctx[6])
    sb0, sb1 = float(race_ctx[7]), float(race_ctx[8])
    cur_log_prize = float(race_ctx[9]) if len(race_ctx) > 9 else log_prize_val(None, int(grade_ord))
    is_hcap = float(race_ctx[10]) if len(race_ctx) > 10 else 0.0

    is_dirt = 1.0 if surf_code == 1 else 0.0
    is_short_turf = 1.0 if (surf_code == 0 and dist <= 1400.0) else 0.0
    track_heavy = COND_HEAVY[cond_code] if 0 <= cond_code <= 3 else 0.0
    log_inv_n = math.log(1.0 / max(1, n))

    wts = [float(e[4]) if e[4] is not None else 56.0 for e in entries]
    mean_wt = _sum_f64(wts) / n

    h_top3s = [float(sn["h"][2]) for sn in snaps]
    h_speeds = [float(sn["h"][9]) for sn in snaps]
    h_margins = [float(sn["h"][6]) for sn in snaps]
    h_l3s = [float(sn["h"][8]) for sn in snaps]
    j_wins = [float(sn["j"][0]) for sn in snaps]
    front_rates = [float(sn["h"][11]) for sn in snaps]
    h_elos = [float(sn["h"][16]) if len(sn["h"]) > 16 else 0.0 for sn in snaps]
    h_cspeeds = [float(sn["h"][19]) if len(sn["h"]) > 19 else 0.0 for sn in snaps]
    h_pops = [float(sn["tr"][7]) if len(sn["tr"]) > 7 else 0.0 for sn in snaps]

    mean_h_t3 = _sum_f64(h_top3s) / n
    mean_sp = _sum_f64(h_speeds) / n
    mean_mg = _sum_f64(h_margins) / n
    mean_l3 = _sum_f64(h_l3s) / n
    mean_jw = _sum_f64(j_wins) / n
    n_front = _sum_f64(front_rates)
    mean_elo = _sum_f64(h_elos) / n
    mean_csp = _sum_f64(h_cspeeds) / n
    mean_pop = _sum_f64(h_pops) / n

    order_idx = sorted(range(n), key=lambda k: entries[k][0])
    gate_rank = [0] * n
    for pos, k in enumerate(order_idx):
        gate_rank[k] = pos

    X = np.zeros((n, N_FEATURES), dtype=np.float64)
    for i in range(n):
        e = entries[i]
        sn = snaps[i]
        h, tr, j, t, s = sn["h"], sn["tr"], sn["j"], sn["t"], sn["s"]

        gp = gate_rank[i] / max(1.0, n - 1.0)
        waku = int(e[1] or 0)
        is_inner = 1.0 if (1 <= waku <= 2) else 0.0
        is_outer = 1.0 if (waku >= 7) else 0.0
        c_gb = gb0 if gp < 0.34 else (gb1 if gp < 0.67 else gb2)

        starts = float(h[0])
        is_debut = 1.0 if starts <= 0.0 else 0.0
        days = tr[0]
        if days is None:
            days_log = 0.0
            is_rento = is_layoff = is_fresh = 0.0
        else:
            d_val = float(days)
            days_log = (math.log1p(min(d_val, 365.0)) - 3.5) / 1.2
            is_rento = 1.0 if d_val <= 10.0 else 0.0
            is_layoff = 1.0 if d_val >= 90.0 else 0.0
            is_fresh = 1.0 if (14.0 <= d_val <= 45.0) else 0.0

        age_val = float(e[3] or 4)
        age_z = (min(age_val, 9.0) - 3.5) / 1.5

        hw = e[8]
        hwd = e[9]
        if live_weight and hw is not None and 340 <= hw <= 640:
            hw_z = (float(hw) - 475.0) / 30.0
            hw_dirt = hw_z * is_dirt
            burden_ratio = ((wts[i] / float(hw)) - 0.116) * 50.0
            if hwd is not None:
                c_hwd = max(-24.0, min(24.0, float(hwd))) / 10.0
                hwd_val = c_hwd
                hwd_abs = abs(c_hwd)
            else:
                hwd_val = 0.0
                hwd_abs = 0.0
        else:
            hw_z = hw_dirt = hwd_val = hwd_abs = burden_ratio = 0.0

        other_t3 = max((h_top3s[k] for k in range(n) if k != i), default=0.0)
        other_sp = max((h_speeds[k] for k in range(n) if k != i), default=0.0)
        other_elo = max((h_elos[k] for k in range(n) if k != i), default=0.0)
        other_pop = max((h_pops[k] for k in range(n) if k != i), default=0.0)

        run_style = float(h[10])
        front_rate = float(h[11])

        elo = h_elos[i]
        opp_elo = float(h[17]) if len(h) > 17 else 0.0
        elo_delta = float(h[18]) if len(h) > 18 else 0.0
        cspeed = h_cspeeds[i]
        peak_sp = float(h[20]) if len(h) > 20 else 0.0
        last_csp = float(h[21]) if len(h) > 21 else 0.0
        mid_sp = float(h[22]) if len(h) > 22 else 0.0
        stretch_g = float(h[23]) if len(h) > 23 else 0.0
        makuri_g = float(h[24]) if len(h) > 24 else 0.0
        pace_pref = float(h[25]) if len(h) > 25 else 0.0
        dir_t3 = float(h[26]) if len(h) > 26 else 0.0
        j_pos_b = float(j[5]) if len(j) > 5 else 0.0
        j_dist_w = float(j[6]) if len(j) > 6 else 0.0
        t_surf_w = float(t[4]) if len(t) > 4 else 0.0
        prev_pop = h_pops[i]
        last_pop = float(tr[8]) if len(tr) > 8 else 0.0
        bounce_g = float(tr[9]) if len(tr) > 9 else 0.0
        last_lprize = tr[10] if len(tr) > 10 else None
        max_p_t3 = tr[11] if len(tr) > 11 else None
        hj_t3 = float(tr[12]) if len(tr) > 12 else 0.0

        log_prize_diff = max(-2.5, min(2.5, cur_log_prize - float(last_lprize))) if last_lprize is not None else 0.0
        if max_p_t3 is not None:
            max_prize_gap = max(-2.5, min(2.5, float(max_p_t3) - cur_log_prize))
        else:
            max_prize_gap = -0.5 if starts > 0.0 else 0.0

        row = X[i]
        row[0] = gp
        row[1] = gp * gp
        row[2] = is_inner
        row[3] = is_outer
        row[4] = gp * is_dirt
        row[5] = gp * is_short_turf
        row[6] = c_gb
        row[7] = log_inv_n
        row[8] = track_heavy

        row[9] = math.log1p(starts) / 3.0
        row[10] = is_debut
        row[11] = float(h[1])
        row[12] = float(h[2])
        row[13] = float(h[3])
        row[14] = float(h[4])
        row[15] = float(h[5])
        row[16] = float(h[4]) - float(h[3])
        row[17] = float(h[6])
        row[18] = float(h[7])
        row[19] = float(h[8])
        row[20] = float(h[9])
        row[21] = float(h[12])
        row[22] = float(h[13])
        row[23] = float(h[14])
        row[24] = float(h[15]) * track_heavy

        row[25] = days_log
        row[26] = is_rento
        row[27] = is_layoff
        row[28] = is_fresh
        row[29] = (grade_ord - float(tr[1])) / 2.0
        row[30] = (float(tr[1]) - 2.0) / 3.0
        row[31] = (dist - float(tr[2])) / 400.0
        row[32] = float(tr[3])
        row[33] = float(tr[4])

        row[34] = float(j[0])
        row[35] = float(j[1])
        row[36] = float(j[2])
        row[37] = float(j[3])
        row[38] = float(j[4])
        row[39] = (float(j[0]) - float(tr[5])) if starts > 0.0 else 0.0
        row[40] = float(t[0])
        row[41] = float(t[1])
        row[42] = float(t[2])
        row[43] = float(t[3])

        row[44] = float(s[0])
        row[45] = float(s[1])
        row[46] = float(s[2])
        row[47] = float(s[3])
        row[48] = float(s[4]) * track_heavy
        row[49] = float(s[5]) * is_debut
        row[50] = float(s[6])

        row[51] = 1.0 if int(e[2]) == 1 else 0.0
        row[52] = 1.0 if int(e[2]) == 2 else 0.0
        row[53] = age_z
        row[54] = age_z * age_z
        row[55] = (wts[i] - mean_wt) / 2.0
        row[56] = float(e[5] or 0) / 3.0
        row[57] = float(e[6] or 0)
        row[58] = float(e[7] or 0)

        row[59] = hw_z
        row[60] = hw_dirt
        row[61] = hwd_val
        row[62] = hwd_abs

        row[63] = h_top3s[i] - mean_h_t3
        row[64] = h_top3s[i] - other_t3
        row[65] = h_speeds[i] - mean_sp
        row[66] = h_speeds[i] - other_sp
        row[67] = h_margins[i] - mean_mg
        row[68] = h_l3s[i] - mean_l3
        row[69] = j_wins[i] - mean_jw
        row[70] = front_rate * (n_front - 2.5)
        row[71] = (1.0 - run_style) * sb0 + run_style * sb1
        row[72] = float(tr[6])

        # v2 [73..91]
        row[73] = elo
        row[74] = elo - mean_elo
        row[75] = elo - other_elo
        row[76] = opp_elo
        row[77] = elo_delta

        row[78] = cspeed
        row[79] = cspeed - mean_csp
        row[80] = peak_sp
        row[81] = last_csp - cspeed
        row[82] = mid_sp

        row[83] = stretch_g
        row[84] = makuri_g
        row[85] = pace_pref * (n_front - 2.5)
        row[86] = j_pos_b

        row[87] = prev_pop
        row[88] = last_pop
        row[89] = bounce_g
        row[90] = prev_pop - mean_pop
        row[91] = prev_pop - other_pop

        # v3 [92..99]
        row[92] = log_prize_diff
        row[93] = max_prize_gap
        row[94] = dir_t3
        row[95] = hj_t3
        row[96] = t_surf_w
        row[97] = j_dist_w
        row[98] = is_hcap * (elo - mean_elo)
        row[99] = burden_ratio

    return X


def causal_races(races, state, freeze_from=None):
    """All fields on a date see the state available before that date."""
    for day, group in groupby(races, key=lambda row: row[0]["race_date"]):
        rows = list(group)
        yield from rows
        if freeze_from is None or day < freeze_from:
            ordinal = date.fromisoformat(day).toordinal()
            for race, entries in rows:
                state.update_race(race, entries, ordinal)


def load_races_from_db(db_path: Path, include_nonfinish=False) -> list[tuple[dict, list[dict]]]:
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    horses_map = {
        r["horse_id"]: (r["sire_name"] or "", r["damsire_name"] or "")
        for r in con.execute("SELECT horse_id, sire_name, damsire_name FROM horses")
    }
    trainers_map = {
        r["trainer_id"]: (r["stable"] or "")
        for r in con.execute("SELECT trainer_id, stable FROM trainers")
    }
    races_rows = [
        dict(r) for r in con.execute("SELECT * FROM races ORDER BY race_date ASC, race_id ASC")
    ]
    ents_by_race: dict[str, list[dict]] = defaultdict(list)
    for r in con.execute("SELECT * FROM entries ORDER BY race_id ASC, umaban ASC"):
        d = dict(r)
        sire, dsire = horses_map.get(d["horse_id"], ("", ""))
        d["sire_name"] = sire
        d["damsire_name"] = dsire
        d["stable"] = trainers_map.get(d["trainer_id"], "")
        ents_by_race[d["race_id"]].append(d)
    con.close()

    out = []
    for race in races_rows:
        ents = [e for e in ents_by_race.get(race["race_id"], []) if e["finish"] is not None or
                (include_nonfinish and e["finish_status"] in ("中止", "失格"))]
        if len(ents) >= 5:
            out.append((race, ents))
    return out


def build_latest_snapshots(db_path: Path, before_date: str | None = None, *, with_course_biases=False):
    """Run causal walk-forward replay strictly before before_date and return snapshot callable."""
    races = load_races_from_db(db_path)
    wf = WalkForwardState()
    for race, ents in races:
        if before_date and race["race_date"] >= before_date:
            continue
        rday = date.fromisoformat(race["race_date"]).toordinal()
        wf.update_race(race, ents, rday)

    def _snap_entry(entry: dict, hdr: dict) -> dict:
        rday = date.fromisoformat(hdr["race_date"]).toordinal()
        surf = SURF_MAP.get(hdr["surface"], 0)
        dist = hdr["distance"] or 1600
        gord = GRADE_MAP.get(hdr["grade"], 2)
        return wf.snapshot_horse(
            entry, rday, hdr["jyo"], surf, dist, gord,
            past_runs=entry.get("past_runs"),
            career_str=entry.get("career") or "",
            direction=hdr.get("direction") or "",
        )

    if with_course_biases:
        def course_biases(hdr):
            surf = SURF_MAP.get(hdr["surface"], 0)
            gate, style = wf.get_course_biases(hdr["jyo"], surf, dist_band(hdr["distance"] or 1600))
            return [*gate, *style]
        return _snap_entry, course_biases
    return _snap_entry


# ---------- Compact Pure-JS Tree Serialization & Evaluation ----------
def _serialize_lgb_trees(booster: lgb.Booster, scale: float = 1.0) -> list[list]:
    best_it = getattr(booster, "best_iteration", 0) or None
    dump = booster.dump_model(num_iteration=best_it)
    trees = []
    for tree_info in dump["tree_info"]:
        root = tree_info["tree_structure"]
        feat, thresh, left, right, vals = [], [], [], [], []

        def walk(node: dict) -> int:
            if "leaf_value" in node:
                idx = len(vals)
                vals.append(round(float(node["leaf_value"]) * scale, 6))
                return -idx - 1
            idx = len(feat)
            feat.append(int(node["split_feature"]))
            thresh.append(round(float(node["threshold"]), 6))
            left.append(0)
            right.append(0)
            l_id = walk(node["left_child"])
            r_id = walk(node["right_child"])
            left[idx] = l_id
            right[idx] = r_id
            return idx

        walk(root)
        trees.append([feat, thresh, left, right, vals])
    return trees


GBDT_FEATURE_SCALE = 1 << 20


def quantize_tree_features(X: np.ndarray, feature_scale: int | None) -> np.ndarray:
    if feature_scale is None:
        return np.asarray(X, dtype=np.float64)
    snapped = np.floor(np.asarray(X, dtype=np.float64) * feature_scale + 0.5) / feature_scale
    return snapped.astype(np.float32).astype(np.float64)


def eval_trees_batch(trees: list[list], X: np.ndarray, feature_scale: int | None = None) -> np.ndarray:
    out = np.zeros(len(X), dtype=np.float64)
    if not trees:
        return out
    Xq = quantize_tree_features(X, feature_scale)
    for feat, thresh, left, right, vals in trees:
        nodes = np.zeros(len(Xq), dtype=np.int64)
        active = np.ones(len(Xq), dtype=bool)
        while active.any():
            idx = np.where(active)[0]
            cur = nodes[idx]
            f_idx = np.array([feat[c] for c in cur])
            th = np.array([thresh[c] for c in cur])
            go_left = Xq[idx, f_idx] <= th
            nxt = np.where(go_left, [left[c] for c in cur], [right[c] for c in cur])
            nodes[idx] = nxt
            done_mask = nxt < 0
            if done_mask.any():
                d_idx = idx[done_mask]
                out[d_idx] += np.array([vals[-int(n) - 1] for n in nxt[done_mask]])
                active[d_idx] = False
    return out


# ---------- Variable-Field-Size Plackett-Luce CondLogit + Residual Softmax GBDT ----------
def _pack_variable_races(race_X_list: list[np.ndarray], winners: list[int]):
    n_r = len(race_X_list)
    max_n = max(len(x) for x in race_X_list)
    n_f = race_X_list[0].shape[1]
    X_pad = np.zeros((n_r, max_n, n_f), dtype=np.float64)
    mask = np.zeros((n_r, max_n), dtype=bool)
    for r, x in enumerate(race_X_list):
        k = len(x)
        X_pad[r, :k] = x
        mask[r, :k] = True
    return X_pad, mask, np.asarray(winners, dtype=np.int64)


def fit_cond_logit(
    tr_X: np.ndarray, tr_mask: np.ndarray, tr_y: np.ndarray,
    cal_X: np.ndarray, cal_mask: np.ndarray, cal_y: np.ndarray,
    feat_idx: list[int] | None = None,
    l2_grid: tuple[float, ...] = (0.002, 0.008, 0.025, 0.08),
    tr_orders: np.ndarray | None = None,
    gamma_grid: tuple[float, ...] = (0.0,),
) -> tuple[np.ndarray, float]:
    """Fit variable-N Softmax / Plackett-Luce Top-3 CondLogit with strict CAL selection & calibration."""
    from scipy.optimize import minimize, minimize_scalar
    from scipy.special import logsumexp

    if feat_idx is not None:
        tr_sub = tr_X[:, :, feat_idx]
        cal_sub = cal_X[:, :, feat_idx]
    else:
        tr_sub, cal_sub = tr_X, cal_X
    n_r, _, n_f = tr_sub.shape
    rows = np.arange(n_r)
    crows = np.arange(len(cal_sub))

    if tr_orders is not None:
        r1 = tr_orders[:, 0]
        r2 = tr_orders[:, 1]
        r3 = tr_orders[:, 2]
        mask2 = tr_mask.copy()
        mask2[rows, r1] = False
        mask3 = mask2.copy()
        mask3[rows, r2] = False
    else:
        r1 = tr_y
        r2 = r3 = mask2 = mask3 = None

    best = None
    for gamma in gamma_grid:
        use_pl = (gamma > 0.0 and tr_orders is not None)
        for reg in l2_grid:
            def obj(w):
                z = tr_sub @ w
                z1 = np.where(tr_mask, z, -np.inf)
                lse1 = logsumexp(z1, axis=1)
                p1 = np.where(tr_mask, np.exp(z1 - lse1[:, None]), 0.0)
                p1[rows, r1] -= 1.0
                loss = float(np.mean(lse1 - z1[rows, r1]))
                g_acc = p1

                if use_pl:
                    z2 = np.where(mask2, z, -np.inf)
                    lse2 = logsumexp(z2, axis=1)
                    p2 = np.where(mask2, np.exp(z2 - lse2[:, None]), 0.0)
                    p2[rows, r2] -= 1.0
                    loss += gamma * float(np.mean(lse2 - z2[rows, r2]))
                    g_acc = g_acc + gamma * p2

                    z3 = np.where(mask3, z, -np.inf)
                    lse3 = logsumexp(z3, axis=1)
                    p3 = np.where(mask3, np.exp(z3 - lse3[:, None]), 0.0)
                    p3[rows, r3] -= 1.0
                    loss += gamma * float(np.mean(lse3 - z3[rows, r3]))
                    g_acc = g_acc + gamma * p3

                loss += reg * float(w @ w)
                grad = np.einsum("rn,rnf->f", g_acc, tr_sub) / n_r + 2.0 * reg * w
                return loss, grad

            fit = minimize(obj, np.zeros(n_f), jac=True, method="L-BFGS-B", options={"ftol": 1e-10, "maxiter": 350})
            cal_logits = np.where(cal_mask, cal_sub @ fit.x, -np.inf)
            actual = cal_logits[crows, cal_y]
            t_opt = minimize_scalar(
                lambda t: float(np.mean(logsumexp(t * cal_logits, axis=1) - t * actual)),
                bounds=(0.4, 2.2),
                method="bounded",
            )
            if best is None or t_opt.fun < best[0]:
                best = (t_opt.fun, fit.x, float(t_opt.x), gamma)

    _, w_best, scale, best_gamma = best
    w_full = np.zeros(tr_X.shape[2], dtype=np.float64)
    if feat_idx is not None:
        w_full[feat_idx] = scale * w_best
    else:
        w_full = scale * w_best
    return np.round(w_full, 8), float(best_gamma)


def fit_binary_logit(
    X_flat: np.ndarray, y_flat: np.ndarray,
    cal_X_flat: np.ndarray, cal_y_flat: np.ndarray,
    l2: float = 0.003,
) -> tuple[float, np.ndarray]:
    """Fit binary logistic head for auxiliary Top-2 / Top-3 scoring."""
    from scipy.optimize import minimize, minimize_scalar
    from scipy.special import expit

    n, f = X_flat.shape

    def obj(params):
        b, w = params[0], params[1:]
        z = b + X_flat @ w
        p = expit(z)
        loss = float(np.mean(np.logaddexp(0.0, z) - y_flat * z)) + l2 * float(w @ w)
        diff = (p - y_flat) / n
        grad = np.empty(f + 1, dtype=np.float64)
        grad[0] = float(np.sum(diff))
        grad[1:] = X_flat.T @ diff + 2.0 * l2 * w
        return loss, grad

    fit = minimize(obj, np.zeros(f + 1), jac=True, method="L-BFGS-B", options={"ftol": 1e-9, "maxiter": 250})
    b, w = fit.x[0], fit.x[1:]
    cz = b + cal_X_flat @ w
    t = minimize_scalar(
        lambda s: float(np.mean(np.logaddexp(0.0, s * cz) - cal_y_flat * (s * cz))),
        bounds=(0.5, 1.5),
        method="bounded",
    ).x
    return round(float(t * b), 8), np.round(t * w, 8)


def fit_residual_softmax_gbdt(
    tr_X_list: list[np.ndarray], tr_orders: list[list[int]], tr_init_list: list[np.ndarray],
    cal_X_list: list[np.ndarray], cal_y: list[int], cal_init_list: list[np.ndarray],
    params: dict,
) -> tuple[list[list], float, float]:
    """Fit compact depth-3 Residual Softmax / Plackett-Luce LightGBM (single or multi-seed ensemble)
    with nested early stopping and joint (alpha, temp) calibration strictly on `cal`.

    Uses the last 18% of train races strictly for early stopping so `cal` stays 100% untouched
    for residual weight `alpha` & temperature `temp` calibration and Challenger selection.
    Also guards against partial-pedigree missingness splits when sire coverage < 85%.
    """
    import lightgbm as lgb
    from scipy.optimize import minimize_scalar

    n_tr = len(tr_X_list)
    es_cut = max(int(n_tr * 0.82), n_tr - max(120, int(n_tr * 0.18)))
    if es_cut >= n_tr - 30:
        es_cut = int(n_tr * 0.80)

    fit_X_list = tr_X_list[:es_cut]
    es_X_list = tr_X_list[es_cut:]
    fit_orders = tr_orders[:es_cut]
    es_y = [o[0] for o in tr_orders[es_cut:]]
    fit_init = np.concatenate(tr_init_list[:es_cut])
    es_init = np.concatenate(tr_init_list[es_cut:])

    fit_sizes = [len(x) for x in fit_X_list]
    es_sizes = [len(x) for x in es_X_list]
    cal_sizes = [len(x) for x in cal_X_list]

    fit_X = quantize_tree_features(np.vstack(fit_X_list), GBDT_FEATURE_SCALE).astype(np.float32)
    es_X = quantize_tree_features(np.vstack(es_X_list), GBDT_FEATURE_SCALE).astype(np.float32)
    cal_X = quantize_tree_features(np.vstack(cal_X_list), GBDT_FEATURE_SCALE)
    cal_init = np.concatenate(cal_init_list)

    # Guard against partial-pedigree survivorship splits in trees when historical pedigree coverage < 85%
    if fit_X.shape[1] >= 51:
        ped_cov = float(np.mean(np.any(fit_X[:, 44:51] != 0.0, axis=1)))
        if ped_cov < 0.85:
            fit_X[:, 44:51] = 0.0
            es_X[:, 44:51] = 0.0

    def _race_softmax_eval(preds, dataset):
        sizes = dataset._race_sizes
        wy_list = dataset._race_winners
        o = 0
        tot = 0.0
        for sz, wy in zip(sizes, wy_list):
            sl = preds[o : o + sz]
            m = np.max(sl)
            lse = m + math.log(float(np.sum(np.exp(sl - m))))
            tot += lse - float(sl[wy])
            o += sz
        return "race_ll", tot / len(sizes), False

    dtr = lgb.Dataset(fit_X, label=np.zeros(len(fit_X)), init_score=fit_init, free_raw_data=False)
    dtr._race_sizes = fit_sizes
    dtr._race_orders = fit_orders
    des = lgb.Dataset(es_X, label=np.zeros(len(es_X)), init_score=es_init, reference=dtr, free_raw_data=False)
    des._race_sizes = es_sizes
    des._race_winners = es_y

    members = params.get("members") or [params]
    boosters = []
    cal_res_sum = np.zeros(len(cal_X), dtype=np.float64)

    for m_idx, m_cfg in enumerate(members):
        gamma = float(m_cfg.get("gamma", 0.0))

        def _make_grad(g_val: float):
            def _pl_softmax_grad(preds, dataset):
                sizes = dataset._race_sizes
                orders = dataset._race_orders
                grad = np.empty_like(preds)
                hess = np.empty_like(preds)
                o = 0
                for sz, ord3 in zip(sizes, orders):
                    sl = preds[o : o + sz]
                    m1 = np.max(sl)
                    e1 = np.exp(sl - m1)
                    p1 = e1 / np.sum(e1)
                    g = p1.copy()
                    g[ord3[0]] -= 1.0
                    h = np.maximum(p1 * (1.0 - p1), 1e-6)

                    if g_val > 0.0 and len(ord3) >= 3:
                        s2 = sl.copy()
                        s2[ord3[0]] = -np.inf
                        m2 = np.max(s2)
                        e2 = np.where(np.isfinite(s2), np.exp(s2 - m2), 0.0)
                        p2 = e2 / np.sum(e2)
                        g += g_val * p2
                        g[ord3[1]] -= g_val
                        h += g_val * np.maximum(p2 * (1.0 - p2), 1e-6)

                        s3 = s2.copy()
                        s3[ord3[1]] = -np.inf
                        m3 = np.max(s3)
                        e3 = np.where(np.isfinite(s3), np.exp(s3 - m3), 0.0)
                        p3 = e3 / np.sum(e3)
                        g += g_val * p3
                        g[ord3[2]] -= g_val
                        h += g_val * np.maximum(p3 * (1.0 - p3), 1e-6)

                    grad[o : o + sz] = g
                    hess[o : o + sz] = h
                    o += sz
                return grad, hess
            return _pl_softmax_grad

        lgb_params = {
            "objective": _make_grad(gamma),
            "boosting_type": "gbdt",
            "max_depth": m_cfg.get("max_depth", 3),
            "num_leaves": m_cfg.get("num_leaves", 7),
            "learning_rate": m_cfg.get("lr", 0.035),
            "min_child_samples": m_cfg.get("min_child", 130),
            "subsample": 0.8,
            "subsample_freq": 1,
            "colsample_bytree": m_cfg.get("colsample", 0.68),
            "reg_alpha": m_cfg.get("reg_alpha", 1.5),
            "reg_lambda": m_cfg.get("reg_lambda", 25.0),
            "verbose": -1,
            "n_jobs": 4,
            "seed": int(m_cfg.get("seed", 42 + m_idx * 59)),
        }
        bst = lgb.train(
            lgb_params,
            dtr,
            num_boost_round=m_cfg.get("max_rounds", 120),
            valid_sets=[des],
            feval=_race_softmax_eval,
            callbacks=[lgb.early_stopping(18, verbose=False)],
        )
        raw_t = _serialize_lgb_trees(bst, scale=1.0)
        if raw_t:
            boosters.append(bst)
            cal_res_sum += eval_trees_batch(raw_t, cal_X)

    if not boosters:
        del fit_X, es_X, cal_X, dtr, des
        return [], 0.0, 1.0
    k_mem = float(len(boosters))
    cal_res = cal_res_sum / k_mem

    def _cal_ll(a: float, t: float) -> float:
        o = 0
        tot = 0.0
        for sz, wy in zip(cal_sizes, cal_y):
            sl = t * (cal_init[o : o + sz] + a * cal_res[o : o + sz])
            m = np.max(sl)
            lse = m + math.log(float(np.sum(np.exp(sl - m))))
            tot += lse - float(sl[wy])
            o += sz
        return tot / len(cal_sizes)

    max_alpha = float(params.get("max_alpha", 1.15))
    best = None
    for a_cand in np.linspace(0.0, max_alpha, 24):
        res_t = minimize_scalar(lambda t: _cal_ll(float(a_cand), float(t)), bounds=(0.75, 1.25), method="bounded")
        if best is None or res_t.fun < best[0]:
            best = (float(res_t.fun), float(a_cand), float(res_t.x))
    _, alpha, temp = best
    if alpha < 0.05:
        res_t0 = minimize_scalar(lambda t: _cal_ll(0.0, float(t)), bounds=(0.75, 1.25), method="bounded")
        del fit_X, es_X, cal_X, dtr, des, boosters
        return [], 0.0, round(float(res_t0.x), 5)

    # Bake (temp * alpha / k_mem) directly into serialized leaves; caller scales w_lin by temp!
    leaf_scale = float(temp * alpha / k_mem)
    trees = []
    for bst in boosters:
        trees.extend(_serialize_lgb_trees(bst, scale=leaf_scale))
    del fit_X, es_X, cal_X, dtr, des, boosters
    gc.collect()
    return trees, round(float(alpha), 5), round(float(temp), 5)


# ---------- Evaluation Metrics ----------
def binary_auc(y: np.ndarray, p: np.ndarray) -> float:
    pos = y == 1
    n_pos = int(pos.sum())
    n_neg = len(y) - n_pos
    if n_pos == 0 or n_neg == 0:
        return 0.5
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p), dtype=np.float64)
    ranks[order] = np.arange(1, len(p) + 1)
    sp = p[order]
    i = 0
    while i < len(sp):
        j = i + 1
        while j < len(sp) and sp[j] == sp[i]:
            j += 1
        if j - i > 1:
            avg_r = 0.5 * (i + 1 + j)
            ranks[order[i:j]] = avg_r
        i = j
    return float((ranks[pos].sum() - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg))


def expected_cal_error(y: np.ndarray, p: np.ndarray, bins: int = 12) -> float:
    edges = np.linspace(0.0, 1.0, bins + 1)
    ece = 0.0
    n = len(y)
    for lo, hi in zip(edges, edges[1:]):
        m = (p >= lo) & (p < hi if hi < 1.0 else p <= hi)
        if m.any():
            ece += (m.sum() / n) * abs(float(p[m].mean()) - float(y[m].mean()))
    return float(ece)


def evaluate_win_predictions(races_meta: list[dict], probs_list: list[np.ndarray]) -> dict:
    race_lls = []
    top1_hits = []
    top3_hits = []
    all_p = []
    all_y = []
    roi_bet = 0.0
    roi_ret = 0.0

    for meta, probs in zip(races_meta, probs_list):
        wy = meta["winner_idx"]
        race_lls.append(-math.log(max(1e-12, float(probs[wy]))))
        order = np.argsort(-probs, kind="stable")
        top1_hits.append(1.0 if int(order[0]) == wy else 0.0)
        top3_hits.append(1.0 if wy in order[:3] else 0.0)

        y = np.zeros(len(probs), dtype=np.float64)
        y[wy] = 1.0
        all_p.append(probs)
        all_y.append(y)

        roi_bet += 100.0
        if int(order[0]) == wy and meta.get("win_pay"):
            roi_ret += float(meta["win_pay"])

    p_flat = np.concatenate(all_p)
    y_flat = np.concatenate(all_y)
    brier = float(np.mean((p_flat - y_flat) ** 2))
    bin_ll = float(np.mean(-(y_flat * np.log(np.clip(p_flat, 1e-12, 1.0)) + (1 - y_flat) * np.log(np.clip(1 - p_flat, 1e-12, 1.0)))))
    return {
        "n_races": len(races_meta),
        "race_ll": round(float(np.mean(race_lls)), 5),
        "log_loss": round(bin_ll, 5),
        "brier": round(brier, 5),
        "auc": round(binary_auc(y_flat, p_flat), 5),
        "ece": round(expected_cal_error(y_flat, p_flat), 5),
        "top1_hit": round(float(np.mean(top1_hits)), 5),
        "top3_contains_winner": round(float(np.mean(top3_hits)), 5),
        "top1_win_roi": round(roi_ret / max(1.0, roi_bet), 4),
    }


def predict_race_win(
    X: np.ndarray,
    w: np.ndarray,
    trees: list[list],
    feature_scale: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    logits = X @ w
    if trees:
        logits = logits + eval_trees_batch(trees, X, feature_scale=feature_scale)
    logits = logits - float(np.mean(logits))
    m = float(np.max(logits))
    e = np.exp(logits - m)
    return logits, e / float(np.sum(e))


def day_clustered_ci95(diffs: np.ndarray, race_dates: list[str], draws: int = 1000) -> list[float]:
    """Day-clustered bootstrap 95% confidence interval for paired per-race loss differences."""
    by_day: dict[str, list[float]] = defaultdict(list)
    for dt, val in zip(race_dates, diffs):
        by_day[dt].append(float(val))
    groups = [np.asarray(v, dtype=np.float64) for v in by_day.values()]
    if not groups:
        return [0.0, 0.0]
    rng = np.random.default_rng(0)
    boots = np.empty(draws, dtype=np.float64)
    n_g = len(groups)
    for b in range(draws):
        pick = rng.integers(0, n_g, n_g)
        boots[b] = sum(groups[i].sum() for i in pick) / sum(len(groups[i]) for i in pick)
    lo, hi = np.quantile(boots, [0.025, 0.975])
    return [round(float(lo), 6), round(float(hi), 6)]


def score_jra_model(model_params: dict, races: list[dict], mode: str) -> dict:
    """Evaluate a v3 JRA model on a fixed race slice for 'pre' or 'live' mode."""
    blk = model_params[mode]
    x_key = "X_live" if mode == "live" else "X_pre"
    w = np.asarray(blk["w"], dtype=np.float64)
    trees = blk.get("trees") or []
    feature_scale = blk.get("feature_scale")
    b2, w2 = float(blk["b2"]), np.asarray(blk["w2"], dtype=np.float64)
    b3, w3 = float(blk["b3"]), np.asarray(blk["w3"], dtype=np.float64)
    heads = blk["rank_heads"]

    X_list = [d[x_key] for d in races]
    X_all = np.vstack(X_list)
    lin_all = X_all @ w
    if trees:
        lin_all = lin_all + eval_trees_batch(trees, X_all, feature_scale=feature_scale)
    s2_all = b2 + X_all @ w2
    s3_all = b3 + X_all @ w3

    probs_list = []
    win_losses = []
    rank_items = []
    off = 0
    for d, X in zip(races, X_list):
        k = len(X)
        wl = lin_all[off : off + k]
        wl = wl - float(np.mean(wl))
        m = float(np.max(wl))
        e = np.exp(wl - m)
        wp = e / float(np.sum(e))
        probs_list.append(wp)
        win_losses.append(-math.log(max(1e-12, float(wp[d["winner_idx"]]))))

        s2 = s2_all[off : off + k]
        s2 = s2 - float(np.mean(s2))
        s3 = s3_all[off : off + k]
        s3 = s3 - float(np.mean(s3))
        off += k
        rank_items.append({
            "win_logits": wl,
            "s2": s2,
            "s3": s3,
            "win": wp,
            "gate_pct": X[:, 0],
            "run_style": np.array([sn["h"][10] for sn in d["snaps"]], dtype=np.float64),
            "order": d["order"],
        })

    win_ev = evaluate_win_predictions(races, probs_list)
    rank_ev, tri_losses = evaluate_rank_heads(rank_items, heads, return_losses=True)
    return {
        "win": win_ev,
        "rank": rank_ev,
        "win_losses": np.asarray(win_losses, dtype=np.float64),
        "tri_losses": tri_losses,
    }


def evaluate_jra_promotion(
    champion_model: dict,
    champion_eval: dict,
    candidate_model: dict,
    dataset: list[dict],
    test_cutoff: str,
    *,
    min_races: int = 150,
) -> tuple[bool, str, dict]:
    """Compare incumbent Champion vs Challenger on strictly mutually-untouched same-race window."""
    if champion_model["as_of"] > candidate_model["as_of"]:
        return False, "hold_history_older_than_champion", {}
    if champion_model.get("features") != candidate_model.get("features"):
        raise ValueError("Champion feature schema differs from candidate")

    champ_used = champion_model.get("data_used_until")
    if not champ_used:
        old_cal = champion_eval.get("cal") if isinstance(champion_eval, dict) else None
        if isinstance(old_cal, list) and len(old_cal) >= 2 and old_cal[1]:
            champ_used = str(old_cal[1])
        else:
            champ_used = (date.fromisoformat(champion_model["as_of"]) - timedelta(days=75)).isoformat()
    cand_used = candidate_model["data_used_until"]
    barrier = max(champ_used, cand_used, champion_model.get("promotion_used_until") or champ_used)

    promo_pool = [d for d in dataset if barrier < d["race_date"] < test_cutoff]
    details = {
        "champion_used_until": champ_used,
        "candidate_used_until": cand_used,
        "barrier": barrier,
        "test_cutoff": test_cutoff,
        "n_races": len(promo_pool),
        "min_races": min_races,
        "input_source": "observed_before_deadline",
        "modes": {},
    }
    if len(promo_pool) < min_races:
        return (
            False,
            f"hold_insufficient_independent_window ({len(promo_pool)}R < {min_races}R; barrier={barrier})",
            details,
        )

    live_pool = [d for d in promo_pool if all(e[8] is not None and 340 <= e[8] <= 640 for e in d["entries"])]
    details["n_live"] = len(live_pool)
    if len(live_pool) < min_races:
        return False, f"hold_insufficient_live_inputs ({len(live_pool)}R < {min_races}R)", details
    details["window"] = [promo_pool[0]["race_date"], promo_pool[-1]["race_date"]]
    failures = []
    for mode, pool in (("pre", promo_pool), ("live", live_pool)):
        dates_p = [d["race_date"] for d in pool]
        ch = score_jra_model(champion_model, pool, mode)
        ca = score_jra_model(candidate_model, pool, mode)
        win_ci = day_clustered_ci95(ca["win_losses"] - ch["win_losses"], dates_p)
        tri_ci = day_clustered_ci95(ca["tri_losses"] - ch["tri_losses"], dates_p)

        ch_w, ca_w = ch["win"], ca["win"]
        ch_r, ca_r = ch["rank"], ca["rank"]
        details["modes"][mode] = {
            "champ_race_ll": ch_w["race_ll"], "cand_race_ll": ca_w["race_ll"], "win_diff_ci95": win_ci,
            "champ_win_ece": ch_w["ece"], "cand_win_ece": ca_w["ece"],
            "champ_top2_ece": ch_r["top2_ece"], "cand_top2_ece": ca_r["top2_ece"],
            "champ_top3_ece": ch_r["top3_ece"], "cand_top3_ece": ca_r["top3_ece"],
            "champ_top2_brier": ch_r["top2_brier"], "cand_top2_brier": ca_r["top2_brier"],
            "champ_top3_brier": ch_r["top3_brier"], "cand_top3_brier": ca_r["top3_brier"],
            "champ_3t_ll": ch_r["trifecta_ll"], "cand_3t_ll": ca_r["trifecta_ll"], "tri_diff_ci95": tri_ci,
        }

        if ca_w["race_ll"] - ch_w["race_ll"] > 0.0050 or win_ci[0] > 0:
            failures.append(f"{mode}.race_ll({ca_w['race_ll']:.5f}>{ch_w['race_ll']:.5f},ci={win_ci})")
        if ca_w["ece"] > 0.012 or ca_w["ece"] - ch_w["ece"] > 0.004:
            failures.append(f"{mode}.win_ece({ca_w['ece']:.4f} vs {ch_w['ece']:.4f})")
        if (
            ca_r["top2_ece"] > 0.018 or ca_r["top3_ece"] > 0.018
            or ca_r["top2_brier"] - ch_r["top2_brier"] > 0.003
            or ca_r["top3_brier"] - ch_r["top3_brier"] > 0.003
        ):
            failures.append(
                f"{mode}.place_cal(t2_ece={ca_r['top2_ece']:.4f},t3_ece={ca_r['top3_ece']:.4f},"
                f"t2_br={ca_r['top2_brier']:.4f}vs{ch_r['top2_brier']:.4f},t3_br={ca_r['top3_brier']:.4f}vs{ch_r['top3_brier']:.4f})"
            )
        if ca_r["trifecta_ll"] - ch_r["trifecta_ll"] > 0.015 or tri_ci[0] > 0:
            failures.append(f"{mode}.3t_ll({ca_r['trifecta_ll']:.5f}>{ch_r['trifecta_ll']:.5f},ci={tri_ci})")

    if failures:
        return False, "kept_champion_guard: " + "; ".join(failures), details
    lv = details["modes"]["live"]
    return True, f"promoted_v{MODEL_VERSION}_independent ({len(promo_pool)}R live_ll={lv['cand_race_ll']:.5f} vs {lv['champ_race_ll']:.5f})", details


def observed_race_features(day, race, entries, history, data):
    """Rebuild this race from the observed racecard's published fields only."""
    if not data or data.get("rid") != race["race_id"]:
        return None
    observed = data.get("entries") or []
    identities = [(e["umaban"], e["horse_id"]) for e in entries]
    if [(r[0], r[2]) for r in observed] != identities or any(not horse for _, horse in identities):
        return None
    surface, dist, grade_name, direction, prize, weight_rule = data["context"]
    if not dist or data.get("cond") not in COND_MAP:
        return None
    surf = SURF_MAP.get(surface, 0)
    grade = GRADE_MAP.get(grade_name, 2)
    gate, style = history.get_course_biases(race["jyo"], surf, dist_band(dist))
    context = [surf, dist, COND_MAP[data["cond"]], grade, *gate, *style,
               round(log_prize_val(prize, grade), 5), float("ハンデ" in (weight_rule or ""))]
    rows, features = [], []
    for seen in observed:
        u, g, horse, jockey, trainer, sex, age, weight, allowance, blinker, stable, hw, diff, sire, damsire = seen
        row = {"horse_id": horse, "jockey_id": jockey, "trainer_id": trainer, "stable": stable,
               "sire_name": sire, "damsire_name": damsire}
        features.append(history.snapshot_horse(row, day, race["jyo"], surf, dist, grade, direction=direction))
        rows.append([u, g or 0, SEX_MAP.get(sex, 0), age or 4, weight if weight is not None else 56.,
                     allowance or 0, blinker or 0, int(stable == "栗東"), hw, diff])
    return rows, features, context


def run_training(db_path: Path, work_dir: Path, test_days: int, cal_days: int, champion_eval: Path | None, promo_days: int = 35):
    work_dir.mkdir(parents=True, exist_ok=True)
    races = load_races_from_db(db_path, include_nonfinish=True)
    if len(races) < 300:
        raise RuntimeError(f"Need at least 300 races to train, found {len(races)}")

    all_dates = sorted({r["race_date"] for r, _ in races})
    max_date = date.fromisoformat(all_dates[-1])
    min_date = date.fromisoformat(all_dates[0])
    test_cutoff = (max_date - timedelta(days=test_days)).isoformat()
    promo_cutoff = (max_date - timedelta(days=test_days + promo_days)).isoformat()
    cal_cutoff = (max_date - timedelta(days=test_days + promo_days + cal_days)).isoformat()
    warmup_cutoff = (min_date + timedelta(days=min(75, max(20, (max_date - min_date).days // 6)))).isoformat()

    print(
        f"Walk-forward replay v{MODEL_VERSION} ({N_FEATURES} features): {len(races):,} races ({all_dates[0]}..{all_dates[-1]}) | "
        f"warmup<{warmup_cutoff} | cal>={cal_cutoff} | promo>={promo_cutoff} | test>={test_cutoff}",
        flush=True,
    )

    with sqlite3.connect(db_path) as connection:
        captured = observations(connection, "jra_denma", promo_cutoff, test_cutoff)
    wf = WalkForwardState()
    dataset = []
    verified = []
    rng = np.random.default_rng(20261205)

    for race, ents in causal_races(races, wf, test_cutoff):
        rdate = race["race_date"]
        rday = date.fromisoformat(rdate).toordinal()
        surf = SURF_MAP.get(race["surface"], 0)
        dist = race["distance"] or 1600
        db = dist_band(dist)
        cond_code = COND_MAP.get(race["track_cond"], 0)
        grade_ord = GRADE_MAP.get(race["grade"], 2)

        if rdate >= warmup_cutoff:
            gb, sb = wf.get_course_biases(race["jyo"], surf, db)
            cur_lprize = round(log_prize_val(race.get("prize1"), grade_ord), 5)
            is_hcap = 1.0 if "ハンデ" in (race.get("weight_cond") or "") else 0.0
            race_ctx = [surf, dist, cond_code, grade_ord, gb[0], gb[1], gb[2], sb[0], sb[1], cur_lprize, is_hcap]
            raw_entries = []
            snaps = []
            winner_idx = None
            fin_list = []

            for idx, e in enumerate(ents):
                sn = wf.snapshot_horse(e, rday, race["jyo"], surf, dist, grade_ord, direction=race.get("direction") or "")
                snaps.append(sn)
                raw_entries.append([
                    int(e["umaban"]),
                    int(e["waku"] or 0),
                    SEX_MAP.get(e["sex"], 0),
                    int(e["age"] or 4),
                    float(e["weight_carried"]) if e["weight_carried"] is not None else 56.0,
                    int(e["allowance"] or 0),
                    int(e["blinker"] or 0),
                    1 if e.get("stable") == "栗東" else 0,
                    e["horse_weight"],
                    e["weight_diff"],
                ])
                fin_list.append((e["finish"] if e["finish"] is not None else 99, idx))
                if e["finish"] == 1 and winner_idx is None:
                    winner_idx = idx

            fin_list.sort(key=lambda x: (x[0], x[1]))
            order = [idx for _, idx in fin_list[:3]]
            if [fin for fin, _ in fin_list if fin <= 3] == [1, 2, 3]:
                X_pre = build_race_features(race_ctx, raw_entries, snaps, live_weight=False)
                mask_hw = (rdate < cal_cutoff) and (rng.random() < 0.15)
                X_live = build_race_features(race_ctx, raw_entries, snaps, live_weight=(not mask_hw))

                win_pay = None
                try:
                    p_json = json.loads(race["payload"])
                    for wp in (p_json.get("payouts") or {}).get("単勝") or []:
                        if wp["c"].isdigit() and int(wp["c"]) == ents[winner_idx]["umaban"]:
                            win_pay = wp["p"]
                            break
                except Exception:
                    pass

                pops = [e["pop"] if e["pop"] is not None else 99 for e in ents]
                fav_idx = int(np.argmin(pops))

                rec = {
                    "race_id": race["race_id"],
                    "race_date": rdate,
                    "jyo": race["jyo"],
                    "n": len(ents),
                    "run_style": np.array([sn["h"][10] for sn in snaps], dtype=np.float64),
                    "X_pre": X_pre,
                    "X_live": X_live,
                    "winner_idx": winner_idx,
                    "order": order,
                    "win_pay": win_pay,
                    "fav_hit": 1 if fav_idx == winner_idx else 0,
                }
                if rdate >= test_cutoff:
                    rec["race_ctx"] = race_ctx
                    rec["entries"] = raw_entries
                    rec["snaps"] = snaps
                dataset.append(rec)

        if dataset and dataset[-1]["race_id"] == race["race_id"] and promo_cutoff <= rdate < test_cutoff:
            observations_for_race = captured.get((rdate, race["jyo"], race["rno"]), ())
            deadline = min((t for _, t, _ in observations_for_race if t), default=None)
            card = observed_before(observations_for_race, deadline)
            inputs = observed_race_features(rday, race, ents, wf, card)
            if inputs:
                raw_rows, raw_snapshots, raw_context = inputs
                verified.append({
                    **dataset[-1],
                    "race_ctx": raw_context,
                    "entries": raw_rows,
                    "snaps": raw_snapshots,
                    "run_style": np.array([sn["h"][10] for sn in raw_snapshots], dtype=np.float64),
                    "X_pre": build_race_features(raw_context, raw_rows, raw_snapshots, live_weight=False),
                    "X_live": build_race_features(raw_context, raw_rows, raw_snapshots, live_weight=True),
                })

    tr_races = [d for d in dataset if d["race_date"] < cal_cutoff]
    cal_races = [d for d in dataset if cal_cutoff <= d["race_date"] < promo_cutoff]
    promo_races = [d for d in dataset if promo_cutoff <= d["race_date"] < test_cutoff]
    te_races = [d for d in dataset if d["race_date"] >= test_cutoff]
    del races, wf, captured, dataset
    gc.collect()
    print(f"Split: train={len(tr_races):,}R | cal={len(cal_races):,}R | promo={len(promo_races):,}R | frozen_test={len(te_races):,}R", flush=True)

    tr_Xp, tr_m, tr_y = _pack_variable_races([d["X_pre"] for d in tr_races], [d["winner_idx"] for d in tr_races])
    ca_Xp, ca_m, ca_y = _pack_variable_races([d["X_pre"] for d in cal_races], [d["winner_idx"] for d in cal_races])
    tr_Xl, _, _ = _pack_variable_races([d["X_live"] for d in tr_races], [d["winner_idx"] for d in tr_races])
    ca_Xl, _, _ = _pack_variable_races([d["X_live"] for d in cal_races], [d["winner_idx"] for d in cal_races])
    tr_orders = np.array([d["order"] for d in tr_races], dtype=np.int64)

    # ---------- Zero-Leakage Ablation Ladder (v1 -> v2 -> v3 PL3) ----------
    pre_v3_idx = list(range(0, 59)) + list(range(63, 99))  # masks live weight [59..62] and burden_ratio [99]
    ablation_specs = [
        ("baseline_gate", list(range(0, 9)), False, (0.0,)),
        ("jockey_trainer_sire", list(range(0, 9)) + list(range(34, 59)), False, (0.0,)),
        ("horse_form_speed", list(range(0, 59)) + [72], False, (0.0,)),
        ("v1_linear", list(range(0, 73)), True, (0.0,)),
        ("v2_linear", list(range(0, 92)), True, (0.35,)),
        ("pre_linear", pre_v3_idx, False, (0.0, 0.35, 0.65)),
        ("live_linear", list(range(0, N_FEATURES)), True, (0.0, 0.35, 0.65)),
    ]
    ablation_eval = {}
    weights_by_key = {}
    for name, idxs, use_live, g_grid in ablation_specs:
        w, g_best = fit_cond_logit(
            tr_Xl if use_live else tr_Xp, tr_m, tr_y,
            ca_Xl if use_live else ca_Xp, ca_m, ca_y,
            feat_idx=idxs, tr_orders=tr_orders, gamma_grid=g_grid,
        )
        weights_by_key[name] = w
        te_probs = [predict_race_win(d["X_live"] if use_live else d["X_pre"], w, [])[1] for d in te_races]
        ablation_eval[name] = evaluate_win_predictions(te_races, te_probs)
        print(
            f"  ablation [{name:20s}] (g={g_best:.2f}): race_LL={ablation_eval[name]['race_ll']:.5f} "
            f"AUC={ablation_eval[name]['auc']:.5f} ECE={ablation_eval[name]['ece']*100:.2f}% "
            f"Top1={ablation_eval[name]['top1_hit']*100:.2f}% Top3={ablation_eval[name]['top3_contains_winner']*100:.2f}%",
            flush=True,
        )
    del tr_Xp, tr_m, tr_y, ca_Xp, ca_m, ca_y, tr_Xl, ca_Xl, tr_orders
    gc.collect()

    # ---------- Challenger Evaluation: Linear vs Single & 3-Seed Diverse PL3+Softmax Residual GBDT ----------
    w_pre_base = weights_by_key["pre_linear"]
    w_live_base = weights_by_key["live_linear"]

    challenger_specs = [
        ("linear", None),
        ("hybrid_pl_d3", {"gamma": 0.35, "max_depth": 3, "num_leaves": 7, "lr": 0.035, "min_child": 130, "reg_lambda": 25.0, "max_rounds": 120, "max_alpha": 1.15}),
        ("hybrid_d3", {"gamma": 0.0, "max_depth": 3, "num_leaves": 7, "lr": 0.035, "min_child": 130, "reg_lambda": 25.0, "max_rounds": 120, "max_alpha": 1.15}),
        ("hybrid_ens3", {
            "max_alpha": 1.20,
            "members": [
                {"gamma": 0.35, "seed": 42, "max_depth": 3, "num_leaves": 7, "lr": 0.035, "min_child": 120, "reg_lambda": 22.0, "max_rounds": 115},
                {"gamma": 0.30, "seed": 101, "max_depth": 3, "num_leaves": 6, "lr": 0.032, "min_child": 160, "reg_lambda": 32.0, "max_rounds": 120},
                {"gamma": 0.0, "seed": 202, "max_depth": 3, "num_leaves": 7, "lr": 0.035, "min_child": 130, "reg_lambda": 26.0, "max_rounds": 115},
            ],
        }),
    ]

    def pick_best_engine(mode_name: str, w_lin: np.ndarray, use_live: bool):
        from scipy.optimize import minimize_scalar

        tr_X_list = [d["X_live"] if use_live else d["X_pre"] for d in tr_races]
        ca_X_list = [d["X_live"] if use_live else d["X_pre"] for d in cal_races]
        te_X_list = [d["X_live"] if use_live else d["X_pre"] for d in te_races]
        tr_init = [x @ w_lin for x in tr_X_list]
        ca_init = [x @ w_lin for x in ca_X_list]
        ca_y_list = [d["winner_idx"] for d in cal_races]
        tr_ord_list = [d["order"] for d in tr_races]

        cands = {}
        best_eng = ("linear", w_lin.copy(), [], 0.0, 1.0, None)
        for eng_name, spec in challenger_specs:
            if spec is None:
                def _lin_cal_ll(t: float) -> float:
                    tot = 0.0
                    for z, wy in zip(ca_init, ca_y_list):
                        sl = t * z
                        m = float(np.max(sl))
                        tot += m + math.log(float(np.sum(np.exp(sl - m)))) - float(sl[wy])
                    return tot / len(ca_y_list)
                temp = round(float(minimize_scalar(_lin_cal_ll, bounds=(0.75, 1.25), method="bounded").x), 5)
                trees, alpha = [], 0.0
            else:
                trees, alpha, temp = fit_residual_softmax_gbdt(
                    tr_X_list, tr_ord_list, tr_init,
                    ca_X_list, ca_y_list, ca_init,
                    spec,
                )
            w_scaled = np.round(temp * w_lin, 8)
            ca_probs = [predict_race_win(x, w_scaled, trees, feature_scale=GBDT_FEATURE_SCALE)[1] for x in ca_X_list]
            te_probs = [predict_race_win(x, w_scaled, trees, feature_scale=GBDT_FEATURE_SCALE)[1] for x in te_X_list]
            ca_m_ev = evaluate_win_predictions(cal_races, ca_probs)
            te_m_ev = evaluate_win_predictions(te_races, te_probs)
            cands[eng_name] = {
                "cal_race_ll": ca_m_ev["race_ll"],
                "test_race_ll": te_m_ev["race_ll"],
                "test_auc": te_m_ev["auc"],
                "test_ece": te_m_ev["ece"],
                "test_top1": te_m_ev["top1_hit"],
                "n_trees": len(trees),
                "alpha": alpha,
                "temp": temp,
            }
            print(
                f"  challenger [{mode_name}/{eng_name:16s}]: cal_LL={ca_m_ev['race_ll']:.5f} "
                f"test_LL={te_m_ev['race_ll']:.5f} AUC={te_m_ev['auc']:.5f} ECE={te_m_ev['ece']*100:.2f}% "
                f"Top1={te_m_ev['top1_hit']*100:.2f}% trees={len(trees)} a={alpha:.2f} t={temp:.3f}",
                flush=True,
            )
            # Slight parsimony preference for multi-seed ensemble over single noisy GBDT
            penalty = 0.0004 if (trees and eng_name != "hybrid_ens3") else (0.0002 if trees else 0.0)
            eff_ll = ca_m_ev["race_ll"] + penalty
            if best_eng[5] is None or eff_ll < best_eng[5]:
                best_eng = (eng_name, w_scaled, trees, alpha, temp, eff_ll)
        return best_eng[0], best_eng[1], best_eng[2], best_eng[3], cands

    pre_engine, w_pre, pre_trees, pre_alpha, pre_cands = pick_best_engine("pre", w_pre_base, use_live=False)
    live_engine, w_live, live_trees, live_alpha, live_cands = pick_best_engine("live", w_live_base, use_live=True)

    # ---------- Auxiliary Top-2 / Top-3 Binary Heads for Sequential Rank Model ----------
    def fit_aux_heads(use_live: bool):
        tr_Xf = np.vstack([d["X_live"] if use_live else d["X_pre"] for d in tr_races])
        ca_Xf = np.vstack([d["X_live"] if use_live else d["X_pre"] for d in cal_races])
        y2_tr = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:2]).astype(np.float64) for d in tr_races
        ])
        y3_tr = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:3]).astype(np.float64) for d in tr_races
        ])
        y2_ca = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:2]).astype(np.float64) for d in cal_races
        ])
        y3_ca = np.concatenate([
            np.isin(np.arange(d["n"]), d["order"][:3]).astype(np.float64) for d in cal_races
        ])
        b2, w2 = fit_binary_logit(tr_Xf, y2_tr, ca_Xf, y2_ca)
        b3, w3 = fit_binary_logit(tr_Xf, y3_tr, ca_Xf, y3_ca)
        return (b2, w2), (b3, w3)

    (b2_pre, w2_pre), (b3_pre, w3_pre) = fit_aux_heads(False)
    (b2_live, w2_live), (b3_live, w3_live) = fit_aux_heads(True)

    # ---------- Sequential Pace/Draw Rank Heads (Direct vs Power-Harville on out-of-sample CAL) ----------
    def build_rank_items(race_list, w_win, trees, b2, w2, b3, w3, use_live: bool):
        X_list = [d["X_live"] if use_live else d["X_pre"] for d in race_list]
        X_all = np.vstack(X_list)
        lin_all = X_all @ w_win
        if trees:
            lin_all = lin_all + eval_trees_batch(trees, X_all, feature_scale=GBDT_FEATURE_SCALE)
        s2_all = b2 + X_all @ w2
        s3_all = b3 + X_all @ w3
        items = []
        off = 0
        for d, X in zip(race_list, X_list):
            k = len(X)
            wl = lin_all[off : off + k]
            wl = wl - float(np.mean(wl))
            m = float(np.max(wl))
            e = np.exp(wl - m)
            wp = e / float(np.sum(e))
            s2 = s2_all[off : off + k]
            s2 = s2 - float(np.mean(s2))
            s3 = s3_all[off : off + k]
            s3 = s3 - float(np.mean(s3))
            off += k
            items.append({
                "win_logits": wl,
                "s2": s2,
                "s3": s3,
                "win": wp,
                "gate_pct": X[:, 0],
                "run_style": d["run_style"] if "run_style" in d else np.array([sn["h"][10] for sn in d["snaps"]], dtype=np.float64),
                "order": d["order"],
            })
        return items

    trca_races = tr_races + cal_races
    cal_mask = np.array([False] * len(tr_races) + [True] * len(cal_races))

    pre_trca_items = build_rank_items(trca_races, w_pre, pre_trees, b2_pre, w2_pre, b3_pre, w3_pre, False)
    live_trca_items = build_rank_items(trca_races, w_live, live_trees, b2_live, w2_live, b3_live, w3_live, True)
    pre_te_items = build_rank_items(te_races, w_pre, pre_trees, b2_pre, w2_pre, b3_pre, w3_pre, False)
    live_te_items = build_rank_items(te_races, w_live, live_trees, b2_live, w2_live, b3_live, w3_live, True)

    pre_dir_h, pre_pow_h = fit_rank_heads(pre_trca_items, cal_mask)
    live_dir_h, live_pow_h = fit_rank_heads(live_trca_items, cal_mask)

    cal_slice = slice(len(tr_races), len(trca_races))
    cal_dir_ev = evaluate_rank_heads(live_trca_items[cal_slice], live_dir_h)
    cal_pow_ev = evaluate_rank_heads(live_trca_items[cal_slice], live_pow_h)
    del trca_races, pre_trca_items, live_trca_items
    gc.collect()
    # Require direct rank head to genuinely beat Power-Harville on out-of-sample CAL (guards against in-sample tr residual skew)
    rank_active = "direct" if cal_dir_ev["trifecta_ll"] < cal_pow_ev["trifecta_ll"] - 0.002 else "power"
    pre_heads = pre_dir_h if rank_active == "direct" else pre_pow_h
    live_heads = live_dir_h if rank_active == "direct" else live_pow_h

    pre_rank_ev = evaluate_rank_heads(pre_te_items, pre_heads)
    live_rank_ev = evaluate_rank_heads(live_te_items, live_heads)
    print(
        f"  rank [{rank_active}]: pre 3T_LL={pre_rank_ev['trifecta_ll']:.4f} TOP15={pre_rank_ev['top15_hit']*100:.2f}% | "
        f"live 3T_LL={live_rank_ev['trifecta_ll']:.4f} TOP15={live_rank_ev['top15_hit']*100:.2f}% TOP30={live_rank_ev['top30_hit']*100:.2f}%",
        flush=True,
    )

    pre_te_probs = [predict_race_win(d["X_pre"], w_pre, pre_trees, feature_scale=GBDT_FEATURE_SCALE)[1] for d in te_races]
    live_te_probs = [predict_race_win(d["X_live"], w_live, live_trees, feature_scale=GBDT_FEATURE_SCALE)[1] for d in te_races]
    ablation_eval["pre_deployed"] = evaluate_win_predictions(te_races, pre_te_probs)
    ablation_eval["live_deployed"] = evaluate_win_predictions(te_races, live_te_probs)
    fav_acc = round(float(np.mean([d["fav_hit"] for d in te_races])), 5)

    # Daily test breakdown for Phase 3 Auto-Loop Monitor
    by_day = defaultdict(list)
    for idx, d in enumerate(te_races):
        by_day[d["race_date"]].append(idx)
    daily_test = []
    for dt in sorted(by_day.keys()):
        idxs = by_day[dt]
        sub_r = [te_races[i] for i in idxs]
        sub_pre = [pre_te_probs[i] for i in idxs]
        sub_live = [live_te_probs[i] for i in idxs]
        sub_live_rank = [live_te_items[i] for i in idxs]
        ev_p = evaluate_win_predictions(sub_r, sub_pre)
        ev_l = evaluate_win_predictions(sub_r, sub_live)
        rk_l = evaluate_rank_heads(sub_live_rank, live_heads)
        daily_test.append({
            "date": dt,
            "races": len(sub_r),
            "pre_top1": ev_p["top1_hit"],
            "live_top1": ev_l["top1_hit"],
            "live_top3": ev_l["top3_contains_winner"],
            "live_t15": rk_l["top15_hit"],
            "live_auc": ev_l["auc"],
            "live_race_ll": ev_l["race_ll"],
            "live_3t_ll": rk_l["trifecta_ll"],
        })

    as_of = all_dates[-1]
    model_params = {
        "version": MODEL_VERSION,
        "as_of": as_of,
        "data_used_until": cal_races[-1]["race_date"],
        "features": FEATURE_NAMES,
        "pre": {
            "engine": pre_engine,
            "w": [round(float(x), 8) for x in w_pre],
            "b2": b2_pre,
            "w2": [round(float(x), 8) for x in w2_pre],
            "b3": b3_pre,
            "w3": [round(float(x), 8) for x in w3_pre],
            "trees": pre_trees,
            "feature_scale": GBDT_FEATURE_SCALE,
            "rank_heads": pre_heads,
        },
        "live": {
            "engine": live_engine,
            "w": [round(float(x), 8) for x in w_live],
            "b2": b2_live,
            "w2": [round(float(x), 8) for x in w2_live],
            "b3": b3_live,
            "w3": [round(float(x), 8) for x in w3_live],
            "trees": live_trees,
            "feature_scale": GBDT_FEATURE_SCALE,
            "rank_heads": live_heads,
        },
        "rank_active": rank_active,
    }

    # Independent Champion/Challenger multi-metric promotion gate (mutually untouched window)
    promoted = True
    promo_reason = f"initial_champion_v{MODEL_VERSION}"
    promo_details = None
    if champion_eval:
        try:
            old = json.loads(champion_eval.read_text(encoding="utf-8"))
            old_ver = old.get("model_version", 1)
            champion = json.loads(champion_eval.with_name("model_params.json").read_text(encoding="utf-8"))
            if old_ver == MODEL_VERSION and champion.get("version") == MODEL_VERSION and (
                champion.get("features") == FEATURE_NAMES
            ):
                promoted, promo_reason, promo_details = evaluate_jra_promotion(
                    champion, old, model_params, verified, test_cutoff
                )
            else:
                promoted, promo_reason = False, "hold_incompatible_champion"
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("Cannot verify the JRA promotion baseline") from exc

    if promoted and promo_details:
        model_params["promotion_used_until"] = promo_details["window"][1]
    model_params["model_id"] = hashlib.sha256(json.dumps(model_params, sort_keys=True).encode()).hexdigest()
    job_summary("JRA promotion", promo_reason)

    # Build Parity Test Fixtures from the exact serialized model_params payload
    parity_fixtures = []
    pick_idxs = np.linspace(0, len(te_races) - 1, min(10, len(te_races)), dtype=int).tolist()
    for pi in pick_idxs:
        d = te_races[pi]
        for live_flag in (False, True):
            eff_live = live_flag and len(d["entries"]) > 0 and all(
                e[8] is not None and 340 <= e[8] <= 640 for e in d["entries"]
            )
            X = build_race_features(d["race_ctx"], d["entries"], d["snaps"], live_weight=eff_live)
            blk = model_params["live" if eff_live else "pre"]
            w_u = np.asarray(blk["w"], dtype=np.float64)
            t_u = blk["trees"]
            fs_u = blk.get("feature_scale")
            b2_u, w2_u = float(blk["b2"]), np.asarray(blk["w2"], dtype=np.float64)
            b3_u, w3_u = float(blk["b3"]), np.asarray(blk["w3"], dtype=np.float64)
            h_u = blk["rank_heads"]

            wl, wp = predict_race_win(X, w_u, t_u, feature_scale=fs_u)
            s2 = b2_u + X @ w2_u
            s2 = s2 - float(np.mean(s2))
            s3 = b3_u + X @ w3_u
            s3 = s3 - float(np.mean(s3))
            rdist = race_rank_distribution(
                wl, s2, s3, wp, X[:, 0],
                np.array([sn["h"][10] for sn in d["snaps"]], dtype=np.float64),
                h_u,
            )
            parity_fixtures.append({
                "race_id": d["race_id"],
                "live": live_flag,
                "expected_mode": "live" if eff_live else "pre",
                "race_ctx": d["race_ctx"],
                "entries": d["entries"],
                "snaps": d["snaps"],
                "expected": {
                    "win": [round(float(x), 12) for x in rdist["win"]],
                    "top2": [round(float(x), 12) for x in rdist["top2"]],
                    "top3": [round(float(x), 12) for x in rdist["top3"]],
                    "trifecta": rdist["trifecta"],
                },
            })

    con = sqlite3.connect(db_path)
    n_tot_races = con.execute("SELECT COUNT(*) FROM races").fetchone()[0]
    n_tot_entries = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
    n_pedigrees = con.execute("SELECT COUNT(*) FROM horses WHERE sire_name != ''").fetchone()[0]
    n_jockeys = con.execute("SELECT COUNT(DISTINCT jockey_id) FROM entries WHERE jockey_id != ''").fetchone()[0]
    con.close()

    model_eval = {
        "model_version": MODEL_VERSION,
        "model_id": model_params["model_id"],
        "history_frozen": True,
        "history": [all_dates[0], all_dates[-1]],
        "train": [tr_races[0]["race_date"], tr_races[-1]["race_date"]],
        "cal": [cal_races[0]["race_date"], cal_races[-1]["race_date"]],
        "promo": [promo_races[0]["race_date"], promo_races[-1]["race_date"]] if promo_races else None,
        "test": [te_races[0]["race_date"], te_races[-1]["race_date"]],
        "train_races": len(tr_races) + len(cal_races),
        "promo_races": len(promo_races),
        "test_races": len(te_races),
        "market_fav_top1": fav_acc,
        "models": ablation_eval,
        "ranking": {
            "active": rank_active,
            "pre": pre_rank_ev,
            "live": live_rank_ev,
        },
        "challenger": {
            "pre": pre_cands,
            "live": live_cands,
        },
        "promotion": {
            "promoted": promoted,
            "reason": promo_reason,
            "pre_engine": pre_engine,
            "live_engine": live_engine,
            "independent": promo_details,
        },
        "assets": {
            "races": n_tot_races,
            "entries": n_tot_entries,
            "pedigrees": n_pedigrees,
            "jockeys": n_jockeys,
        },
        "daily_test": daily_test,
    }

    mp_path = work_dir / "model_params.json"
    ev_path = work_dir / "model_eval.json"
    pf_path = work_dir / "parity.json"
    mp_path.write_text(json.dumps(model_params, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    ev_path.write_text(json.dumps(model_eval, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    pf_path.write_text(json.dumps(parity_fixtures, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    gz_mp = len(gzip.compress(mp_path.read_bytes(), mtime=0))
    print(f"Saved {mp_path} (gzip {gz_mp:,} bytes), {ev_path}, {pf_path} ({len(parity_fixtures)} fixtures)", flush=True)


def run_verify_model(model_path: Path, work_dir: Path):
    """Generate synthetic edge-case parity fixtures for ANY deployed model_params.json (works without SQLite in CI!)."""
    work_dir.mkdir(parents=True, exist_ok=True)
    mp = json.loads(model_path.read_text(encoding="utf-8"))
    rng = np.random.default_rng(777)
    fixtures = []
    for n_h in (8, 12, 16, 18):
        for mode_case in ("pre", "live_full", "live_partial"):
            live_flag = mode_case != "pre"
            race_ctx = [
                int(rng.integers(0, 2)),
                int(rng.choice([1200, 1600, 1800, 2000, 2400])),
                int(rng.integers(0, 4)),
                int(rng.integers(0, 9)),
                round(float(rng.normal(0, 0.15)), 4),
                round(float(rng.normal(0, 0.1)), 4),
                round(float(rng.normal(0, 0.15)), 4),
                round(float(rng.normal(0, 0.12)), 4),
                round(float(rng.normal(0, 0.12)), 4),
                round(float(rng.uniform(6.3, 9.6)), 5),
                float(rng.choice([0.0, 0.0, 1.0])),
            ]
            entries = []
            snaps = []
            for u in range(1, n_h + 1):
                waku = min(8, 1 + (u - 1) * 8 // n_h)
                has_w = (mode_case == "live_full") or (mode_case == "live_partial" and (u % 5 != 0))
                entries.append([
                    u, waku, int(rng.integers(0, 3)), int(rng.integers(2, 8)),
                    float(rng.choice([53.0, 55.0, 56.0, 57.0, 58.0])),
                    int(rng.choice([0, 0, 0, 1, 2, 3])),
                    int(rng.choice([0, 0, 1])),
                    int(rng.integers(0, 2)),
                    int(rng.integers(430, 530)) if has_w else None,
                    int(rng.integers(-14, 15)) if has_w else None,
                ])
                starts = int(rng.choice([0, 2, 6, 14, 25]))
                snaps.append({
                    "h": [
                        starts,
                        *[round(float(rng.normal(0, 0.4)), 4) for _ in range(9)],
                        round(float(rng.uniform(0.1, 0.9)), 4),
                        round(float(rng.uniform(0.05, 0.7)), 4),
                        *[round(float(rng.normal(0, 0.35)), 4) for _ in range(4)],
                        *[round(float(rng.normal(0, 0.45)), 4) for _ in range(11)],
                    ],
                    "tr": [
                        None if starts == 0 else int(rng.integers(7, 160)),
                        int(rng.integers(0, 8)),
                        int(rng.choice([1200, 1600, 1800, 2000])),
                        int(rng.integers(0, 2)),
                        int(rng.integers(0, 2)),
                        round(float(rng.normal(0, 0.3)), 4),
                        int(rng.integers(0, 2)),
                        round(float(rng.normal(0, 0.6)), 4),
                        round(float(rng.normal(0, 0.6)), 4),
                        round(float(rng.normal(0, 0.3)), 4),
                        None if starts == 0 else round(float(rng.uniform(6.3, 9.6)), 5),
                        None if starts == 0 else (round(float(rng.uniform(6.3, 9.6)), 5) if u % 3 != 0 else None),
                        round(float(rng.normal(0, 0.3)), 4),
                    ],
                    "j": [round(float(rng.normal(0, 0.35)), 4) for _ in range(7)],
                    "t": [round(float(rng.normal(0, 0.3)), 4) for _ in range(5)],
                    "s": [round(float(rng.normal(0, 0.3)), 4) for _ in range(7)],
                })
            eff_live = live_flag and len(entries) > 0 and all(
                e[8] is not None and 340 <= e[8] <= 640 for e in entries
            )
            X = build_race_features(race_ctx, entries, snaps, live_weight=eff_live)
            blk = mp["live"] if eff_live else mp["pre"]
            w_u = np.asarray(blk["w"], dtype=np.float64)
            wl, wp = predict_race_win(X, w_u, blk["trees"], feature_scale=blk.get("feature_scale"))
            s2 = float(blk["b2"]) + X @ np.asarray(blk["w2"], dtype=np.float64)
            s2 = s2 - float(np.mean(s2))
            s3 = float(blk["b3"]) + X @ np.asarray(blk["w3"], dtype=np.float64)
            s3 = s3 - float(np.mean(s3))
            rdist = race_rank_distribution(
                wl, s2, s3, wp, X[:, 0],
                np.array([sn["h"][10] for sn in snaps], dtype=np.float64),
                blk["rank_heads"],
            )
            fixtures.append({
                "race_id": f"synth_{n_h}_{mode_case}",
                "live": live_flag,
                "expected_mode": "live" if eff_live else "pre",
                "race_ctx": race_ctx,
                "entries": entries,
                "snaps": snaps,
                "expected": {
                    "win": [round(float(x), 12) for x in rdist["win"]],
                    "top2": [round(float(x), 12) for x in rdist["top2"]],
                    "top3": [round(float(x), 12) for x in rdist["top3"]],
                    "trifecta": rdist["trifecta"],
                },
            })
    pf = work_dir / "parity.json"
    pf.write_text(json.dumps(fixtures, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Wrote {len(fixtures)} synthetic parity fixtures to {pf}", flush=True)


def main():
    cli = argparse.ArgumentParser(description="Train JRA zero-leakage PL3 CondLogit + Residual GBDT + Rank models (v3)")
    cli.add_argument("--db", default=".work/jra_history.sqlite", type=Path)
    cli.add_argument("--work", default=".work/jra", type=Path)
    cli.add_argument("--test-days", default=60, type=int)
    cli.add_argument("--promo-days", default=35, type=int)
    cli.add_argument("--cal-days", default=45, type=int)
    cli.add_argument("--champion-eval", default=None, type=Path)
    cli.add_argument("--verify-model", default=None, type=Path)
    args = cli.parse_args()
    if args.verify_model:
        run_verify_model(args.verify_model, args.work)
    else:
        run_training(args.db, args.work, args.test_days, args.cal_days, args.champion_eval, promo_days=args.promo_days)


if __name__ == "__main__":
    main()
